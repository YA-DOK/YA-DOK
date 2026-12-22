"""Synthetic builder artifact -> migrated DB -> sandbox session -> descriptive review.

No external provider calls or student endpoint. A session pinned to the draft is
refused until the version has a (test) approval. The enclosing DB transaction is always rolled back, including the user and session records.
"""
from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.feature05.clinical_review import build_clinical_review
from app.models.case import CaseBuilderImport, CaseVersion, ClinicalCase
from app.models.simulation_session import SimulationSessionModel
from app.services.case_review import blueprint_hash
from app.services.simulation_pg_service import (
    CaseVersionNotCertified,
    PostgresSimulationService,
)
from app.services.v4_builder_bridge import import_bundle, load_bundle, local_test_url
from app.services.v4_sandbox_patient import (
    synthetic_patient_messages,
    validate_synthetic_reply,
)
from app.services.v4_sandbox_runtime import project_synthetic_v4
from app.simulation.engine import (
    ask_patient,
    complete_session,
    request_examination,
    request_investigation,
    submit_diagnosis_and_plan,
)

FIX = Path(__file__).parent / "fixtures" / "builder_bundle"


def bundle():
    return load_bundle(*(FIX / name for name in (
        "clinical_blueprints.json", "sandbox_enrichment.json", "quality_gate.json",
    )))


def patient_demo_payload(canonical, audit):
    # The builder deliberately does not merge its fictional persona proposal.
    # For this synthetic test only, explicitly select that role in a disposable copy.
    proposal = audit["enrichment"]["persona_proposal"]
    assert proposal["fictional"] is True
    assert proposal["respondent_role"] == "caregiver"
    assert canonical["persona"]["respondent_role"] is None
    payload = deepcopy(canonical)
    payload["persona"]["respondent_role"] = "caregiver"
    return payload


def patient_turn(payload):
    question = "عندها كحة؟"
    reply = "أيوه يا دكتور، عندها كحة."
    ids = ["extracted_c001"]
    projection, messages = synthetic_patient_messages(payload, question)
    assert "9.0 days (as_recorded)" in projection.as_prompt_data()
    assert ids[0] in projection.ids
    prompt = json.dumps(messages, ensure_ascii=False)
    for private in ("ground_truth", "fictional diagnosis", "source_refs", "excerpt", "unassembled_candidates"):
        assert private not in prompt
    prediction = {
        "intent": "history_question", "answerability": "answered",
        "fact_ids": ids, "reply": reply,
        "parts": [{"span": question, "answerability": "answered", "fact_ids": ids, "reply": reply}],
    }
    assert validate_synthetic_reply(payload, question, prediction) == (reply, ids, "answered")
    return question, reply


def test_builder_to_patient_offline():
    (draft,) = bundle()
    original = draft.blueprint.model_dump(mode="json")
    with pytest.raises(ValueError, match="respondent role"):
        synthetic_patient_messages(original, "Any cough?")
    patient_turn(patient_demo_payload(original, draft.audit))
    assert draft.blueprint.model_dump(mode="json") == original
    assert draft.audit["quality_gate"]["publication_allowed"] is False


def test_pg_builder_to_sandbox_session_and_review():
    url = os.environ.get("F03_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated migrated local test DB required")
    engine = create_engine(local_test_url(url))
    try:
        with engine.connect() as conn:
            outer = conn.begin()
            try:
                drafts = bundle()
                with Session(bind=conn, join_transaction_mode="create_savepoint") as db:
                    imported = import_bundle(db, drafts)[0]
                    case = db.scalar(select(ClinicalCase).where(ClinicalCase.case_code == drafts[0].blueprint.case_id))
                    version = db.scalar(select(CaseVersion).where(
                        CaseVersion.case_id == case.id,
                        CaseVersion.version_number == imported["version_number"],
                    ))
                    audit = db.scalar(select(CaseBuilderImport).where(
                        CaseBuilderImport.case_version_id == version.id,
                        CaseBuilderImport.bundle_sha256 == drafts[0].bundle_sha256,
                    ))
                    assert case.published_version_number is None and version.published_at is None
                    assert audit.audit_payload == drafts[0].audit
                    canonical = deepcopy(version.blueprint)
                    version_id = version.id
                    case_id = case.id
                    owner = uuid4()
                    db.execute(text("INSERT INTO auth.users (id) VALUES (:id)"), {"id": owner})
                    db.commit()
                snapshot = project_synthetic_v4(canonical)
                question, reply = patient_turn(patient_demo_payload(canonical, drafts[0].audit))
                service = PostgresSimulationService(sessionmaker(
                    bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False,
                ))
                with pytest.raises(CaseVersionNotCertified):
                    service.create(str(owner), snapshot, case_version_id=str(version_id))
                conn.execute(text(
                    "INSERT INTO case_review_approvals (case_version_id, reviewer_user_id, reviewer_name, "
                    "evidence_reference, blueprint_sha256) VALUES (:v, :u, 'Test reviewer', 'test', :h)"
                ), {"v": version_id, "u": owner, "h": blueprint_hash(canonical)})
                session = service.create(str(owner), snapshot, case_version_id=str(version_id))
                sid = session.session_id

                def action(name, payload, handler):
                    return service.apply_action(str(owner), sid, str(uuid4()), name, payload, handler)

                action("patient_question", {"question": question}, lambda s: ask_patient(
                    s, question, responder=lambda **_: reply,
                ))
                result = action("examination", {"name": "temperature"}, lambda s: request_examination(s, "temperature"))
                assert result["result"]["value"] == 37
                result = action("investigation", {"name": "Hb"}, lambda s: request_investigation(s, "Hb"))
                assert result["result"][0]["value"] == "11"
                assert result["result"][0]["unit"] is None
                action("investigation", {"name": "unknown_test"}, lambda s: request_investigation(s, "unknown_test"))
                with pytest.raises(ValueError, match="after session completion"):
                    build_clinical_review(service.load(str(owner), sid))
                action("diagnosis", {}, lambda s: submit_diagnosis_and_plan(s, "Synthetic learner answer", ""))
                action("complete", {}, complete_session)
                restored = service.load(str(owner), sid)
                assert restored.is_completed and restored.case_data == snapshot
                assert any(m.content == reply for m in restored.messages)
                review = build_clinical_review(restored)
                assert review["request_counts"]["examination"] == 1
                assert review["request_counts"]["investigation_or_imaging"] == 2
                assert review["request_counts"]["unavailable"] == 1
                assert review["penalty_points"] is None
                assert review["status"] == "review_only_not_graded"
                for private in ("ground_truth", "fictional diagnosis", "unassembled_candidates", "audit_payload"):
                    assert private not in json.dumps(restored.to_dict(), ensure_ascii=False)
                    assert private not in json.dumps(review, ensure_ascii=False)
                with Session(bind=conn, join_transaction_mode="create_savepoint") as db:
                    assert db.get(CaseVersion, version_id).blueprint == canonical
                    assert db.get(ClinicalCase, case_id).published_version_number is None
                    assert db.scalar(select(SimulationSessionModel.case_version_id).where(
                        SimulationSessionModel.id == UUID(sid),
                    )) == version_id
            finally:
                outer.rollback()
    finally:
        engine.dispose()
