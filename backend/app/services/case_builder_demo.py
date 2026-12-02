"""Explicit, bounded live demo of the existing builder on a shipped fictional workbook."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from app.case_builder import (
    automated_pipeline,
    deterministic_mapping,
    extraction,
    pipeline,
)
from app.case_builder.extraction_benchmark import request_json
from app.core import database
from app.services.builder_database import shared_url_allowed
from app.services.case_builder_diagnostics import summarize_demo
from app.services.case_builder_preflight import MAPPING, _check_workbook
from app.services.v4_builder_bridge import import_bundle, load_bundle, local_test_url

DEMO = MAPPING.parent / "synthetic_demo.xlsx"
COMPLETE_DEMO = MAPPING.parent / "synthetic_complete_demo.xlsx"
# Pinned bytes: replacing a shipped file cannot authorize arbitrary clinical uploads.
DEMO_SHA256 = "aa9045a5bbb336baf7eb89470d9ddc14958b43042d085825f26748de96109798"
COMPLETE_SHA256 = "594fdff541b43412f547e751e895e2a0b1aac4281347a42e978099291ef56094"
RUN_LOCK = Lock()


class DemoBusy(RuntimeError):
    """Only one live run in this local single-process demo."""


def validate_demo(raw: bytes) -> None:
    demo_budget(raw)


def demo_budget(raw: bytes) -> tuple[int, int]:
    digest = sha256(raw).hexdigest()
    if digest == DEMO_SHA256 and raw == DEMO.read_bytes():
        return 1, 1
    if digest == COMPLETE_SHA256 and raw == COMPLETE_DEMO.read_bytes():
        return 2, 4
    raise ValueError("Only unchanged shipped fictional workbooks are enabled")


def build_demo(raw: bytes, root: Path, key: str, send) -> tuple[dict, list]:
    extraction_cap, verification_cap = demo_budget(raw)
    _check_workbook(raw)
    source = root / "raw"
    source.mkdir()
    (source / "upload.xlsx").write_bytes(raw)
    prepared = root / "prepared"
    pipeline.prepare_local(
        source, MAPPING, None, False, prepared, root / "prepare_audit"
    )
    # Only the byte-for-byte known fictional fixture may use synthetic source labels.
    reconciled = prepared / "reconciled_cases.json"
    cases = pipeline.read(reconciled)["cases"]
    if len(cases) != 1:
        raise ValueError("Expected one fictional case")
    drafts = [
        deterministic_mapping.build(
            cases[0],
            pipeline.read(deterministic_mapping.TEMPLATE),
            source_kind="synthetic_fixture",
        )
    ]
    draft = pipeline.write(
        root / "synthetic_drafts.json",
        {
            "stage": "deterministic_mapping",
            "contains_clinical_data": True,
            "input_sha256": pipeline.sha(reconciled.read_bytes()),
            "cases": drafts,
        },
    )
    requests = pipeline.write(
        root / "synthetic_requests.json",
        {
            "stage": "extraction_preparation",
            "contains_clinical_data": True,
            "input_sha256": pipeline.sha(draft.read_bytes()),
            "cases": [extraction.prepare(drafts[0])],
        },
    )
    local, reports = root / "result", root / "audit"
    result = automated_pipeline.fresh(
        draft,
        requests,
        local,
        reports,
        live=True,
        confirm=True,
        send=send,
        key=key,
        extraction_cap=extraction_cap,
        verification_cap=verification_cap,
    )
    if result["status"] != "blocked_for_publication":
        return result, []
    directory = local / "case_0001"
    return result, load_bundle(
        directory / "clinical_blueprints.json",
        directory / "sandbox_enrichment.json",
        reports / "case_0001" / "quality_gate.json",
    )


def verify_database(engine, *, shared: bool = False) -> None:
    if shared and not shared_url_allowed(engine.url):
        raise ValueError("Shared builder database not enabled")
    with engine.connect() as conn:
        expected = "postgres" if shared else "yadok_f03_test"
        if conn.scalar(text("SELECT current_database()")) != expected:
            raise ValueError("Wrong database")
        required = {"cases", "case_versions", "case_builder_imports"}
        if not required.issubset(inspect(conn).get_table_names(schema="public")):
            raise ValueError("Missing migration")
        if shared and not conn.scalar(
            text(
                "SELECT has_table_privilege(current_user, "
                "'public.case_builder_imports', 'SELECT') AND "
                "has_table_privilege(current_user, "
                "'public.case_builder_imports', 'INSERT')"
            )
        ):
            raise ValueError("Builder audit privileges missing")


def persist(engine, drafts: list, *, shared: bool = False) -> list:
    with Session(engine) as db, db.begin():
        return import_bundle(db, drafts, shared=True) if shared else import_bundle(db, drafts)


def run_demo(raw: bytes, key: str, url: str = "", *, shared: bool = False) -> dict:
    validate_demo(raw)
    if not key.strip():
        raise ValueError("Missing provider credentials")
    if shared:
        if url or database.engine is None or not shared_url_allowed(database.engine.url):
            raise ValueError("Shared demo requires configured runtime engine")
    else:
        url = local_test_url(url)
    if not RUN_LOCK.acquire(blocking=False):
        raise DemoBusy("A demo is already running")
    try:
        engine = database.engine if shared else create_engine(
            url, connect_args={"connect_timeout": 5, "sslmode": "disable"}
        )
        try:
            if shared:
                verify_database(engine, shared=True)
            else:
                verify_database(engine)
            with TemporaryDirectory(prefix="yadok_synthetic_demo_") as tmp:
                outcome, drafts = build_demo(raw, Path(tmp), key, request_json)
                saved = (
                    (persist(engine, drafts, shared=True) if shared else persist(engine, drafts))
                    if drafts else []
                )
                return {
                    "status": outcome["status"],
                    "case_count": outcome["case_count"],
                    "extraction_calls": outcome["extraction_calls"],
                    "verification_calls": outcome["verification_calls"],
                    "stored": bool(saved),
                    "diagnostics": summarize_demo(outcome, Path(tmp), drafts),
                    "cases": [
                        {"case_id": d.blueprint.case_id, **row}
                        for d, row in zip(drafts, saved, strict=True)
                    ],
                    "publication_allowed": False,
                    "clinical_approval": False,
                    "student_scoring_allowed": False,
                }
        finally:
            if not shared:
                engine.dispose()
    finally:
        RUN_LOCK.release()
