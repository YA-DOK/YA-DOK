"""Ground medical references in actual evidence tool results."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from langchain_core.messages import ToolMessage

from .contracts import StructuredClinicalAssessment
from .grounding import (
    EvidenceGroundingError,
    GroundingIssue,
)


@dataclass(frozen=True, slots=True)
class MedicalEvidenceRecord:
    evidence_id: str
    chunk_id: str
    claim: str
    quote: str
    source_title: str
    verdict: str
    tool_call_id: str

    source_type: str | None = None
    edition: str | None = None
    chapter: str | None = None
    chapter_confidence: str | float | None = None
    page_start: int | None = None
    page_end: int | None = None

    verification_explanation: str | None = None
    applicability: str | None = None
    source_integrity: str | None = None
    search_status: str | None = None


@dataclass(frozen=True, slots=True)
class MedicalEvidenceRegistry:
    simulation_id: str
    records: Mapping[str, MedicalEvidenceRecord]


def build_medical_evidence_registry(
    messages,
    *,
    simulation_id: str,
) -> MedicalEvidenceRegistry:
    """Collect references from this evaluation's tool results."""

    records = {}

    for message in messages:
        if not isinstance(message, ToolMessage):
            continue

        if (
            message.name != "search_medical_evidence"
            or message.status != "success"
        ):
            continue

        payload = json.loads(message.content)

        status = payload.get("status")

        allowed_groups = {
            "supported": {"supported_evidence"},
            "contradicted": {"contradictions"},
            "conflicting_evidence": {
                "supported_evidence",
                "contradictions",
            },
        }.get(status, set())

        for group, verdict in (
            ("supported_evidence", "supported"),
            ("contradictions", "contradicted"),
        ):
            items = payload.get(group, [])

            if items and group not in allowed_groups:
                raise ValueError(
                    "Inconsistent evidence tool result."
                )

            for item in items:
                fields = {
                    key: item.get(key)
                    for key in (
                        "evidence_id",
                        "chunk_id",
                        "claim",
                        "quote",
                        "source_title",
                    )
                }

                if any(
                    not isinstance(value, str)
                    or not value.strip()
                    for value in fields.values()
                ):
                    raise ValueError(
                        "Incomplete medical evidence record."
                    )

                if fields["claim"] != payload.get("claim"):
                    raise ValueError(
                        "Medical evidence claim mismatch."
                    )

                evidence_id = fields["evidence_id"]

                if evidence_id in records:
                    raise ValueError(
                        "Duplicate medical evidence ID."
                    )

                records[evidence_id] = MedicalEvidenceRecord(
                    **fields,
                    verdict=verdict,
                    tool_call_id=message.tool_call_id,
                    source_type=item.get("source_type"),
                    edition=item.get("edition"),
                    chapter=item.get("chapter"),
                    chapter_confidence=item.get("chapter_confidence"),
                    page_start=item.get("page_start"),
                    page_end=item.get("page_end"),
                    verification_explanation=item.get("explanation"),
                    applicability=item.get("applicability"),
                    source_integrity=item.get("source_integrity"),
                    search_status=status,
                )

    return MedicalEvidenceRegistry(
        simulation_id=simulation_id,
        records=MappingProxyType(records),
    )


def validate_medical_grounding(
    assessment: StructuredClinicalAssessment,
    *,
    registry: MedicalEvidenceRegistry,
) -> None:
    """Reject medical references absent from this execution."""

    issues = []

    if assessment.simulation_id != registry.simulation_id:
        issues.append(
            GroundingIssue(
                code="medical_registry_session_mismatch",
                location="assessment",
                message=(
                    "Evidence registry belongs "
                    "to a different simulation."
                ),
            )
        )

    def check_references(ids, location):
        if len(ids) != len(set(ids)):
            issues.append(
                GroundingIssue(
                    code="duplicate_medical_reference",
                    location=location,
                    message="Duplicate medical evidence references.",
                )
            )

        for evidence_id in ids:
            if evidence_id not in registry.records:
                issues.append(
                    GroundingIssue(
                        code="unknown_medical_reference",
                        location=location,
                        message=(
                            "Medical reference was not returned "
                            "by this evaluation's evidence tool."
                        ),
                    )
                )

    for dimension, item in assessment.clinical_reasoning:
        check_references(item.verified_evidence_ids, f"clinical_reasoning.{dimension}")

    for item in assessment.criterion_assessments:
        check_references(
            item.verified_evidence_ids,
            item.criterion_id,
        )

    for index, item in enumerate(
        assessment.additional_actions
    ):
        check_references(
            item.verified_evidence_ids,
            f"additional_actions[{index}]",
        )

    for index, item in enumerate(
        assessment.safety_concerns
    ):
        check_references(
            item.verified_evidence_ids,
            f"safety_concerns[{index}]",
        )

    if issues:
        raise EvidenceGroundingError(issues)
