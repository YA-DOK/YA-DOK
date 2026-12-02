"""Local-only, draft-only import of a bound Case Builder output bundle.

Hashes bind input files, not clinical authenticity. No HTTP endpoint or model call.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.models.case import CaseBuilderImport, CaseVersion, ClinicalCase
from app.schemas.case_blueprint_v4 import CaseBlueprintV40, publication_preflight
from app.services.blueprint_versions import require_v4_draft
from app.services.builder_database import FIXTURE_HASHES, require_shared_database
from app.services.case_import import import_case_draft


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "Duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(_):
    raise ValueError("Non-finite JSON constant")


def _read(path: Path):
    with path.open("rb") as stream:
        raw = stream.read(32 * 1024 * 1024 + 1)
    _require(len(raw) <= 32 * 1024 * 1024, "Artifact too large")
    return json.loads(raw, object_pairs_hook=_pairs, parse_constant=_invalid_constant), hashlib.sha256(raw).hexdigest()


def _blocked(doc: dict, *, scoring: bool = False) -> None:
    _require(doc.get("clinical_approval") is False and doc.get("publication_allowed") is False, "Not a quarantined document")
    if scoring:
        _require(doc.get("student_scoring_allowed") is False, "Scoring must be disabled")


def _index(doc: dict) -> dict:
    rows = doc["cases"]
    _require(isinstance(rows, list) and bool(rows), "Missing case rows")
    result = {r["case_id"]: r for r in rows}
    _require(len(result) == len(rows), "Duplicate case identifier")
    return result


@dataclass(frozen=True)
class BuilderDraft:
    blueprint: CaseBlueprintV40
    bundle_sha256: str
    audit: dict


def load_bundle(assembly_path: Path, enrichment_path: Path, gate_path: Path) -> list[BuilderDraft]:
    assembly, ah = _read(assembly_path)
    enrichment, eh = _read(enrichment_path)
    gate, gh = _read(gate_path)
    for doc, stage in ((assembly, "clinical_assembly"), (enrichment, "sandbox_enrichment"), (gate, "quality_gate")):
        _require(doc.get("stage") == stage, "Wrong artifact stage")
        _blocked(doc, scoring=stage != "clinical_assembly")
    _require(enrichment.get("assembly_sha256") == ah and gate.get("assembly_sha256") == ah, "Assembly hash mismatch")
    _require(gate.get("policy") == "quarantined_drafts_v1", "Unknown gate policy")
    if "enrichment_sha256" in gate:
        _require(gate["enrichment_sha256"] == eh, "Enrichment hash mismatch")
    upstream = {k: assembly.get(k) for k in ("candidate_file_sha256", "verification_file_sha256", "draft_file_sha256")}
    _require(all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in upstream.values()), "Missing upstream hashes")
    a, e, g = map(_index, (assembly, enrichment, gate))
    _require(a.keys() == e.keys() == g.keys(), "Case set mismatch")
    hashes = {"assembly": ah, "enrichment": eh, "gate": gh, **upstream}
    bundle = hashlib.sha256((ah + eh + gh).encode("ascii")).hexdigest()
    result = []
    for code, row in a.items():
        proposal, report = e[code], g[code]
        _blocked(row)
        _blocked(proposal, scoring=True)
        _blocked(report, scoring=True)
        _require(row["status"] == "quarantined_partial_blueprint" and proposal["status"] == "sandbox_proposals_only" and report["status"] == "blocked_for_publication", "Unexpected case status")
        bp = CaseBlueprintV40.model_validate(row["blueprint"])
        require_v4_draft(bp)
        _require(bp.case_id == code, "Blueprint identity mismatch")
        preflight = publication_preflight(bp)
        _require(row["publication_preflight"] == proposal["publication_preflight"] == preflight and report["preflight_issue_count"] == len(preflight), "Preflight mismatch")
        ledger = row["field_ledger"]
        _require(len(ledger) == 45 and all(type(x["question"]) is int for x in ledger) and {x["question"] for x in ledger} == set(range(1, 46)), "Invalid field ledger")
        _require(dict(Counter(x["status"] for x in ledger)) == report["field_statuses"], "Ledger mismatch")
        mapped, side = row["mapped_candidates"], row["unassembled_candidates"]
        ids = [x["candidate_id"] for x in mapped + side]
        _require(len(set(ids)) == len(ids) and set(ids) == {f"c{i:03d}" for i in range(1, len(ids) + 1)}, "Invalid candidate disposition")
        _require(report["mapped_candidates"] == len(mapped) and report["unassembled_candidates"] == proposal["unassembled_count"] == len(side), "Candidate count mismatch")
        facts = {x.id for x in bp.clinical_history + bp.physical_examination}
        facts.update(x.id for group in (bp.investigations.laboratory, bp.investigations.imaging, bp.investigations.other) for x in group.items)
        for name in ("recorded_differentials", "actual_management", "recommended_management_in_record"):
            facts.update(x.id for x in getattr(bp.ground_truth, name))
        _require(all(x["fact_id"] == "extracted_" + x["candidate_id"] and x["fact_id"] in facts for x in mapped), "Invalid mapped fact")
        _require(not any("extracted_" + x["candidate_id"] in facts for x in side), "Excluded fact mapped")
        _require({"upstream_case_quarantine", "clinical_approval_missing", "educational_content_deferred"}.issubset(report["blockers"]), "Required quarantine blockers missing")
        # Preserve source lineage, excluded candidates and proposals privately. No proposal merged into blueprint.
        result.append(BuilderDraft(bp, bundle, {"hashes": hashes, "assembly": {k: v for k, v in row.items() if k != "blueprint"}, "enrichment": proposal, "quality_gate": report}))
    return result


def local_test_url(raw: str) -> str:
    url = make_url(raw)
    _require(url.drivername == "postgresql+psycopg" and url.host == "127.0.0.1" and url.port == 25432 and url.database == "yadok_f03_test" and not url.query, "Only dedicated local migrated test DB permitted")
    return raw


def require_synthetic(drafts: list[BuilderDraft]) -> None:
    for draft in drafts:
        refs = draft.blueprint.meta.source_refs
        _require(bool(refs) and all(ref.kind == "synthetic_fixture" for ref in refs), "Writes currently restricted to synthetic fixtures")


def import_bundle(db: Session, drafts: list[BuilderDraft], *, shared: bool = False) -> list[dict]:
    """Caller owns one transaction; repeat bundle returns its original version."""
    require_synthetic(drafts)
    if shared:
        require_shared_database(db)
        _require(all(ref.import_id in FIXTURE_HASHES for draft in drafts for ref in draft.blueprint.meta.source_refs), "Only shipped synthetic workbook sources may use shared DB")
    else:
        _require(db.scalar(text("SELECT current_database()")) == "yadok_f03_test", "Wrong database")
    rows = []
    for draft in drafts:
        bp = draft.blueprint
        require_v4_draft(bp)
        existing = db.scalar(select(ClinicalCase).where(ClinicalCase.case_code == bp.case_id).with_for_update())
        if existing is not None:
            _require(existing.published_version_number is None and existing.archived_at is None, "Existing published or archived case")
        replay = db.execute(select(CaseVersion, CaseBuilderImport).join(CaseBuilderImport, CaseBuilderImport.case_version_id == CaseVersion.id).join(ClinicalCase, ClinicalCase.id == CaseVersion.case_id).where(ClinicalCase.case_code == bp.case_id, CaseBuilderImport.bundle_sha256 == draft.bundle_sha256)).first()
        if replay:
            version, audit = replay
            _require(version.blueprint == bp.model_dump(mode="json") and audit.audit_payload == draft.audit and version.published_at is None, "Stored bundle mismatch")
            rows.append({"version_number": version.version_number, "unchanged": True, "status": "quarantined"})
            continue
        imported = import_case_draft(db, bp)
        _require(imported.status == "draft", "Expected draft import")
        version = db.scalar(select(CaseVersion).join(ClinicalCase, ClinicalCase.id == CaseVersion.case_id).where(ClinicalCase.case_code == bp.case_id, CaseVersion.version_number == imported.version_number))
        _require(version is not None and version.published_at is None, "Expected unpublished version")
        db.add(CaseBuilderImport(case_version_id=version.id, bundle_sha256=draft.bundle_sha256, audit_payload=draft.audit))
        db.flush()
        rows.append({"version_number": imported.version_number, "unchanged": False, "status": "quarantined"})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assembly", type=Path, required=True)
    parser.add_argument("--enrichment", type=Path, required=True)
    parser.add_argument("--gate", type=Path, required=True)
    parser.add_argument("--write-local-test", action="store_true")
    parser.add_argument("--confirm-authorized-local-data", action="store_true")
    args = parser.parse_args()
    if args.write_local_test != args.confirm_authorized_local_data:
        parser.error("Explicit local-data authorization required for writes")
    try:
        drafts = load_bundle(args.assembly, args.enrichment, args.gate)
        print("Validated quarantined drafts:", len(drafts))
        if args.write_local_test:
            require_synthetic(drafts)
            engine = create_engine(local_test_url(os.environ["F03_TEST_DATABASE_URL"]), connect_args={"connect_timeout": 5, "sslmode": "disable"})
            try:
                with Session(engine) as db, db.begin():
                    rows = import_bundle(db, drafts)
                print(json.dumps(rows))
            finally:
                engine.dispose()
        else:
            print("Dry run: no database write")
    except Exception as exc:  # noqa: BLE001 - never print clinical values or connection details
        parser.error("Import blocked: " + type(exc).__name__)
    print("No publication, clinical approval, student scoring or model calls.")


if __name__ == "__main__":
    main()
