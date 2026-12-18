"""Synthetic clinical reasoning output for evaluator tests."""


def undocumented_reasoning():
    return {
        dimension: {
            "status": "not_assessable",
            "explanation": "The student's reasoning was not documented.",
        }
        for dimension in (
            "evidence_integration",
            "differential_diagnosis",
            "diagnostic_justification",
            "clinical_consistency",
        )
    }
