
"""Structured contracts for clinical evidence verification."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EvidenceVerdict(str, Enum):
    SUPPORTED = "supported"
    INSUFFICIENT = "insufficient"
    CONTRADICTED = "contradicted"


class ClaimCoverage(str, Enum):
    FULL = "full"
    PARTIAL = "partial"
    NONE = "none"
    UNCERTAIN = "uncertain"


class PatientApplicability(str, Enum):
    APPLICABLE = "applicable"
    NOT_APPLICABLE = "not_applicable"
    UNCERTAIN = "uncertain"


class SourceIntegrity(str, Enum):
    READABLE = "readable"
    DEGRADED = "degraded"
    UNUSABLE = "unusable"


class ClinicalEvidenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim: str = Field(min_length=5, max_length=1500)
    search_query: str = Field(min_length=3, max_length=500)

    patient_age_years: float | None = Field(
        default=None,
        ge=0,
    )

    clinical_context: str = Field(
        default="",
        max_length=2000,
    )


class RawEvidenceAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str = Field(min_length=1)

    verdict: EvidenceVerdict

    claim_coverage: ClaimCoverage = ClaimCoverage.UNCERTAIN

    applicability: PatientApplicability

    source_integrity: SourceIntegrity

    supporting_quote: str = Field(
        default="",
        max_length=1500,
    )

    explanation: str = Field(
        min_length=1,
        max_length=2000,
    )

class EvidenceAssessment(RawEvidenceAssessment):
    """Evidence assessment after deterministic validation."""

    @model_validator(mode="after")
    def validate_supported_evidence(self):
        if self.verdict in {
            EvidenceVerdict.SUPPORTED,
            EvidenceVerdict.CONTRADICTED,
        }:
            if not self.supporting_quote.strip():
                raise ValueError(
                    "Decisive evidence requires a quote."
                )

            if (
                self.applicability
                != PatientApplicability.APPLICABLE
            ):
                raise ValueError(
                    "Decisive evidence must be applicable."
                )

            if (
                self.source_integrity
                != SourceIntegrity.READABLE
            ):
                raise ValueError(
                    "Decisive evidence must be readable."
                )

        if (
            self.verdict == EvidenceVerdict.SUPPORTED
            and self.claim_coverage != ClaimCoverage.FULL
        ):
            raise ValueError(
                "Supported evidence requires full claim coverage."
            )

        return self


class EvidenceVerificationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assessments: list[EvidenceAssessment] = Field(
        max_length=10,
    )

    @model_validator(mode="after")
    def validate_unique_chunks(self):
        chunk_ids = [
            item.chunk_id for item in self.assessments
        ]

        if len(chunk_ids) != len(set(chunk_ids)):
            raise ValueError("Duplicate chunk assessments.")

        return self

    @property
    def supported_evidence(self) -> list[EvidenceAssessment]:
        return [
            item
            for item in self.assessments
            if item.verdict == EvidenceVerdict.SUPPORTED
        ]

    @property
    def has_supported_evidence(self) -> bool:
        return bool(self.supported_evidence)



class RawEvidenceVerificationReport(BaseModel):
    """Untrusted model output before semantic validation."""

    model_config = ConfigDict(extra="forbid")

    assessments: list[RawEvidenceAssessment] = Field(
        max_length=10,
    )

    @model_validator(mode="after")
    def validate_unique_chunks(self):
        chunk_ids = [
            item.chunk_id for item in self.assessments
        ]

        if len(chunk_ids) != len(set(chunk_ids)):
            raise ValueError("Duplicate chunk assessments.")

        return self
