"""Local, admin-owned, ephemeral synthetic simulation. Never joins student storage."""

from __future__ import annotations

import logging
import os
from copy import deepcopy
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.ai.f04.provider import ModelSettings, OpenRouterTextModel
from app.api.routes.case_builder import require_local_builder
from app.api.routes.cases import require_admin
from app.core.config import settings
from app.core.database import get_db
from app.core.security import get_current_user
from app.feature05.clinical_review import build_clinical_review
from app.models.case import CaseBuilderImport, CaseVersion, ClinicalCase
from app.services.builder_database import (
    FIXTURE_HASHES,
    bind_url,
    builder_url_allowed,
    flag,
)
from app.services.v4_sandbox_patient import (
    synthetic_patient_messages,
    validate_synthetic_reply,
)
from app.services.v4_sandbox_runtime import project_synthetic_v4
from app.simulation.engine import (
    SimulationSession,
    ask_patient,
    complete_session,
    create_session,
    request_examination,
    request_investigation,
    submit_diagnosis_and_plan,
)

MAX_SESSIONS = 16
TTL_SECONDS = 3600
MAX_CHAT_CALLS = 12
MAX_ACTIONS = 60
DB = Annotated[Session, Depends(get_db)]
User = Annotated[dict, Depends(get_current_user)]


def require_sandbox(db: DB, response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"
    if (
        not flag("YA_DOK_CASE_BUILDER_SANDBOX")
        or not builder_url_allowed(bind_url(db))
    ):
        raise HTTPException(404, "Not found")


router = APIRouter(
    prefix="/admin/case-sandbox",
    tags=["Private synthetic sandbox"],
    dependencies=[
        Depends(require_local_builder),
        Depends(require_sandbox),
        Depends(require_admin),
    ],
)


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_-]+$")
    version: int = Field(ge=1)


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["chat", "examination", "investigation", "complete"]
    value: str = Field(min_length=1, max_length=1000)
    plan: str = Field(default="", max_length=2000)
    authorize_paid: bool = False


@dataclass
class Sandbox:
    owner: str
    blueprint: dict
    session: SimulationSession
    version: int
    created: float = field(default_factory=monotonic)
    lock: Lock = field(default_factory=Lock)
    calls: int = 0
    actions: int = 0


STORE: dict[str, Sandbox] = {}
STORE_LOCK = Lock()


def _owner(user: dict) -> str:
    try:
        return str(UUID(user["id"]))
    except (KeyError, ValueError, TypeError, AttributeError):
        raise HTTPException(401, "Invalid user") from None


def _prune() -> None:
    for sid, box in list(STORE.items()):
        if monotonic() - box.created >= TTL_SECONDS and not box.lock.locked():
            del STORE[sid]


def _lease(sid: UUID, user: dict) -> Sandbox:
    with STORE_LOCK:
        _prune()
        box = STORE.get(str(sid))
        if box is None or box.owner != _owner(user):
            raise HTTPException(404, "Sandbox session not found")
        if not box.lock.acquire(blocking=False):
            raise HTTPException(409, "Sandbox action already running")
        return box


def prepare_snapshot(canonical: dict, audit: dict) -> tuple[dict, dict]:
    """Validate fixture eligibility, copy persona, preserve canonical content."""
    refs = canonical["meta"]["source_refs"]
    if not refs or any(
        r.get("kind") != "synthetic_fixture" or r.get("import_id") not in FIXTURE_HASHES
        for r in refs
    ):
        raise ValueError("Unknown synthetic source")
    gate = audit["quality_gate"]
    enrichment = audit["enrichment"]
    if (
        gate.get("status") != "blocked_for_publication"
        or gate.get("schema") != "PASS"
        or enrichment.get("status") != "sandbox_proposals_only"
        or any(doc.get("case_id") != canonical["case_id"] for doc in (gate, enrichment))
        or any(
            doc.get(flag) is not False
            for doc in (gate, enrichment)
            for flag in (
                "clinical_approval",
                "publication_allowed",
                "student_scoring_allowed",
            )
        )
    ):
        raise ValueError("Missing quarantine evidence")
    copy = deepcopy(canonical)
    if copy["persona"]["respondent_role"] is None:
        proposal = enrichment["persona_proposal"]
        if (
            proposal.get("fictional") is not True
            or proposal.get("respondent_role") != "caregiver"
        ):
            raise ValueError("No supported fictional respondent")
        copy["persona"]["respondent_role"] = "caregiver"
    # Validate persona and prompt boundaries before creating a session.
    synthetic_patient_messages(copy, "History question")
    snapshot = project_synthetic_v4(copy)
    # V4 structured imaging results may exist without a free-text report.
    # Adapt documented results only; don't fabricate a report or asset.
    for item, image in zip(
        copy["investigations"]["imaging"]["items"], snapshot["imaging"], strict=True
    ):
        if (
            item["status"] == "performed"
            and item["result_status"]
            in (
                "available",
                "partial",
            )
            and not image["report_text"]
        ):
            lines = [
                f"{r['label']}: {r['value']}"
                + (f" {r['unit']}" if r.get("unit") else "")
                for r in item["results"]
                if r["status"] == "available" and r["value"] is not None
            ]
            image["report_text"] = "\n".join(lines) or None
    return copy, snapshot


def _catalog(session: SimulationSession) -> dict:
    def labels(key):
        return [
            {"id": item["id"], "label": item["label"]}
            for item in session.case_data[key]
        ]

    return {
        "examinations": labels("exam_items"),
        "laboratory": labels("case_investigation_items"),
        "imaging": labels("imaging"),
    }


@router.post("/start", status_code=201)
def start(payload: Start, db: DB, user: User):
    if db.scalar(text("SELECT current_database()")) != bind_url(db).database:
        raise HTTPException(404, "Not found")
    row = db.scalar(
        select(CaseVersion)
        .join(ClinicalCase, CaseVersion.case_id == ClinicalCase.id)
        .where(
            ClinicalCase.case_code == payload.case_id,
            ClinicalCase.archived_at.is_(None),
            ClinicalCase.published_version_number.is_(None),
            CaseVersion.version_number == payload.version,
            CaseVersion.published_at.is_(None),
        )
    )
    if row is None:
        raise HTTPException(404, "Eligible draft not found")
    audits = db.scalars(
        select(CaseBuilderImport)
        .where(
            CaseBuilderImport.case_version_id == row.id,
        )
        .limit(2)
    ).all()
    if len(audits) != 1:
        raise HTTPException(409, "Exactly one builder audit required")
    try:
        if row.blueprint["case_id"] != payload.case_id:
            raise ValueError("Case mismatch")
        canonical, snapshot = prepare_snapshot(row.blueprint, audits[0].audit_payload)
    except (ValueError, KeyError, TypeError):
        raise HTTPException(422, "Draft not eligible for synthetic sandbox") from None
    box = Sandbox(_owner(user), canonical, create_session(snapshot), payload.version)
    with STORE_LOCK:
        _prune()
        if len(STORE) >= MAX_SESSIONS:
            raise HTTPException(
                429, "Sandbox capacity reached; close an existing session"
            )
        STORE[box.session.session_id] = box
    return {
        "session_id": box.session.session_id,
        "case_id": payload.case_id,
        "version": payload.version,
        "catalog": _catalog(box.session),
        "respondent_role": canonical["persona"]["respondent_role"],
        "language": canonical["persona"]["speech_language"],
        "chat_limit": MAX_CHAT_CALLS,
        "chat_calls": 0,
        "student_scoring_allowed": False,
        "publication_allowed": False,
    }


@router.post("/{sid}/action")
async def action(sid: UUID, payload: Action, request: Request, user: User):
    box = _lease(sid, user)
    try:
        if box.session.is_completed or box.actions >= MAX_ACTIONS:
            raise HTTPException(409, "Sandbox completed or action limit reached")
        value = payload.value.strip()
        if not value:
            raise HTTPException(422, "Enter a value")
        # All engine changes are made on a disposable copy and committed only on success.
        session = deepcopy(box.session)
        if payload.kind == "chat":
            if not payload.authorize_paid:
                raise HTTPException(400, "Explicit paid chat authorization required")
            key = os.getenv("OPENROUTER_API_KEY", settings.openrouter_api_key)
            if not flag("YA_DOK_CASE_BUILDER_SANDBOX_LIVE") or not key.strip():
                raise HTTPException(503, "Live sandbox chat is disabled")
            if box.calls >= MAX_CHAT_CALLS:
                raise HTTPException(429, "Sandbox chat request limit reached")
            try:
                stage = "prompt_build"
                projection, messages = synthetic_patient_messages(box.blueprint, value)
                model = OpenRouterTextModel(
                    ModelSettings(api_key=key), request.app.state.f04_http_client
                )
                box.calls += 1  # Count attempts, including upstream failures. No retry.
                stage = "provider_request"
                prediction, _ = await model.generate(
                    messages=messages,
                    allowed_fact_ids=projection.ids,
                    session_key=str(sid),
                )
                stage = "response_validation"
                reply, _, status = validate_synthetic_reply(
                    box.blueprint, value, prediction.model_dump()
                )
                stage = "simulation_engine"
                ask_patient(session, value, responder=lambda **_: reply)
                result = {"reply": reply, "answerability": status}
            except Exception as exc:  # noqa: BLE001
                cause = exc.__cause__
                response = getattr(cause, "response", None)
                logging.getLogger(__name__).warning(
                    "SANDBOX_CHAT_FAILURE stage=%s error=%s cause=%s upstream_status=%s",
                    stage,
                    type(exc).__name__,
                    type(cause).__name__,
                    getattr(response, "status_code", None),
                )
                raise HTTPException(
                    502,
                    f"Sandbox chat failed; no automatic retry. Attempts used: {box.calls}/{MAX_CHAT_CALLS}",
                ) from None
        elif payload.kind == "examination":
            result = request_examination(session, value)
        elif payload.kind == "investigation":
            result = request_investigation(session, value)
        else:
            submit_diagnosis_and_plan(session, value, payload.plan)
            complete_session(session)
            result = build_clinical_review(session)
        box.session = session
        box.actions += 1
        # Existing F05 result contract; return no case snapshot or internal events.
        if payload.kind in ("examination", "investigation"):
            result = {k: result.get(k) for k in ("available", "status", "result")}
        return {
            "kind": payload.kind,
            "result": result,
            "chat_calls": box.calls,
            "completed": session.is_completed,
        }
    except ValueError:
        raise HTTPException(422, "Sandbox action could not be completed") from None
    finally:
        box.lock.release()


@router.delete("/{sid}")
def close(sid: UUID, user: User):
    box = _lease(sid, user)
    try:
        with STORE_LOCK:
            STORE.pop(str(sid), None)
    finally:
        box.lock.release()
    return {"closed": True}
