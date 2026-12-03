"""Offline simulation persona and process-learning proposals; never publish or alter clinical facts."""

from __future__ import annotations

import argparse
import hashlib
from datetime import UTC, datetime
from pathlib import Path

from .deterministic_mapping import CaseBlueprintV40, publication_preflight
from .extraction import strict_json, write_new

VERSION = "sandbox_templates_v1"


def propose(row):
    if (
        row.get("status") != "quarantined_partial_blueprint"
        or row.get("clinical_approval") is not False
        or row.get("publication_allowed") is not False
    ):
        raise ValueError("Expected a quarantined, unapproved assembly")
    b = CaseBlueprintV40.model_validate(row["blueprint"])
    if (
        b.case_id != row["case_id"]
        or b.meta.review_status != "draft"
        or b.meta.reviewed_by is not None
    ):
        raise ValueError("Unexpected case identity or approval")
    age = b.patient.age
    # Conservative infant-only policy. This selects a fictional role, not a clinical fact.
    thresholds = {"hours": 8760, "days": 365, "weeks": 52, "months": 12, "years": 1}
    infant = (
        age is not None
        and age.value < thresholds[age.unit]
        and age.precision != "unknown"
    )
    persona = {
        "origin": "simulation_template",
        "respondent_role": "caregiver" if infant else None,
        "speech_language": "ar-EG",
        "speech_style": "plain",
        "verbosity": "short",
        "emotional_state": None,
        "opening_lines": {
            "ar-EG": "ممكن أجاوب على أسئلة حضرتك حسب اللي أعرفه.",
            "en": "I can answer your questions based on what I know.",
        }
        if infant
        else {},
        "role_basis": "recorded_age_under_one_year"
        if infant
        else "respondent_role_unresolved",
        "fictional": True,
        "allowed_history_fact_ids": sorted(
            h.id
            for h in b.clinical_history
            if h.status in ("present", "absent", "uncertain")
        ),
        "unknown_answer": {
            "ar-EG": "المعلومة دي مش متاحة عندي.",
            "en": "I do not have that information.",
        },
    }
    objectives = (
        [
            {
                "id": "process_history",
                "text": "Practice eliciting documented history while distinguishing absent, uncertain and undocumented information.",
                "fact_ids": persona["allowed_history_fact_ids"],
            }
        ]
        if persona["allowed_history_fact_ids"]
        else []
    )
    exams = sorted(x.id for x in b.physical_examination if x.status == "documented")
    if exams:
        objectives.append(
            {
                "id": "process_exam",
                "text": "Practice reviewing documented examination findings without inventing missing findings.",
                "fact_ids": exams,
            }
        )
    results = sorted(
        r.id
        for g in (
            b.investigations.laboratory,
            b.investigations.imaging,
            b.investigations.other,
        )
        for i in g.items
        for r in i.results
        if r.status == "available"
    )
    if results:
        objectives.append(
            {
                "id": "process_results",
                "text": "Practice reading recorded results and recognizing missing units or reference ranges without guessing.",
                "fact_ids": results,
            }
        )
    mapped = {x["candidate_id"] for x in row["mapped_candidates"]}
    excluded = {x["candidate_id"] for x in row["unassembled_candidates"]}
    if (
        mapped & excluded
        or len(mapped) != len(row["mapped_candidates"])
        or len(excluded) != len(row["unassembled_candidates"])
    ):
        raise ValueError("Invalid candidate disposition")
    return {
        "case_id": b.case_id,
        "status": "sandbox_proposals_only",
        "clinical_approval": False,
        "publication_allowed": False,
        "student_scoring_allowed": False,
        "generator": VERSION,
        "persona_proposal": persona,
        "learning_objective_proposals": objectives,
        "clinical_content_deferred": [
            "differential_candidates",
            "expected_management",
            "clinical_hints",
            "clinical_debrief",
            "relevance_ratings",
            "scoring_rubrics",
        ],
        "assembly_status": row["status"],
        "unassembled_count": len(excluded),
        "publication_preflight": publication_preflight(b),
    }


def build(document, source_hash):
    if (
        document.get("stage") != "clinical_assembly"
        or document.get("clinical_approval") is not False
        or document.get("publication_allowed") is not False
    ):
        raise ValueError("Invalid assembly document")
    cases = document["cases"]
    if not cases or len({r["case_id"] for r in cases}) != len(cases):
        raise ValueError("Invalid case list")
    return {
        "stage": "sandbox_enrichment",
        "generator": VERSION,
        "assembly_sha256": source_hash,
        "clinical_approval": False,
        "publication_allowed": False,
        "student_scoring_allowed": False,
        "cases": [propose(r) for r in cases],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", type=Path, required=True)
    a = p.parse_args()
    try:
        raw = a.input.read_bytes()
        output = build(strict_json(raw), hashlib.sha256(raw).hexdigest())
    except (ValueError, KeyError, TypeError, OSError) as e:
        p.error("Enrichment blocked: " + type(e).__name__)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    out = Path("data/processed") / f"sandbox_enrichment_{stamp}.json"
    audit = Path("reports") / f"sandbox_enrichment_{stamp}.json"
    write_new(out, output)
    rows = []
    for r in output["cases"]:
        x = {
            "case_id": r["case_id"],
            "status": r["status"],
            "persona_role": r["persona_proposal"]["respondent_role"],
            "objectives": len(r["learning_objective_proposals"]),
            "unassembled": r["unassembled_count"],
            "publication_allowed": False,
            "student_scoring_allowed": False,
        }
        rows.append(x)
        print(
            f"{x['case_id']}: {x['status']}, persona={x['persona_role'] or 'unresolved'}, objectives={x['objectives']}, unassembled={x['unassembled']}"
        )
    write_new(
        audit,
        {
            "stage": "sandbox_enrichment",
            "assembly_sha256": output["assembly_sha256"],
            "clinical_approval": False,
            "publication_allowed": False,
            "student_scoring_allowed": False,
            "cases": rows,
        },
    )
    print("Local proposal output:", out)
    print("Audit:", audit)
    print(
        "No API calls; no blueprint modified; no publication or student scoring allowed."
    )


if __name__ == "__main__":
    main()
