"""Orchestrate the post-simulation clinical evaluation pipeline."""

from __future__ import annotations

import time
from typing import Any

from langchain_core.messages import (
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from app.ai.llm.openrouter import OpenRouterProvider
from app.ai.rag_v2.verification import ClinicalEvidenceVerifier

from .assessment import (
    build_structured_assessment_prompt,
    parse_structured_assessment,
)
from .config import EvaluationAgentSettings
from .context import build_evaluation_context
from .evidence_tool import build_medical_evidence_tool
from .graph import (
    REQUIRED_CLINICAL_TOOLS,
    build_evaluation_graph,
    completed_tools,
)
from .medical_grounding import build_medical_evidence_registry
from .prompts import EVALUATION_SYSTEM_PROMPT
from .provider import create_evaluation_model
from .repair import validate_or_repair_assessment
from .report_builder import build_final_evaluation_report
from .report_contracts import (
    FinalEvaluationReport,
    ReportExecutionMetadata,
)
from .rubric import build_assessment_rubric
from .safety_policy import apply_safety_policy
from .scoring import calculate_clinical_score
from .tools import build_clinical_tools


class EvaluationServiceError(RuntimeError):
    """The evaluation pipeline could not produce a valid report."""


def _patient_age_years(
    blueprint: dict[str, Any],
) -> float | None:
    """Convert documented V3.2 patient age to years."""

    patient = blueprint.get("patient")

    if not isinstance(patient, dict):
        return None

    age_months = patient.get("age_months")

    if (
        isinstance(age_months, int)
        and not isinstance(age_months, bool)
        and age_months >= 0
    ):
        return age_months / 12.0

    return None


class ClinicalEvaluationService:
    """Run the evaluation pipeline without database side effects."""

    MAX_MODEL_CALLS = 5
    MAX_EVIDENCE_CALLS = 4

    def __init__(
        self,
        config: EvaluationAgentSettings | None = None,
    ) -> None:
        self.config = config or EvaluationAgentSettings()

    async def evaluate(
        self,
        session: Any,
        *,
        full_blueprint: dict[str, Any],
        clinical_approval_verified: bool = False,
    ) -> FinalEvaluationReport:
        started = time.perf_counter()

        if not session.is_completed:
            raise EvaluationServiceError(
                "Simulation must be completed before evaluation."
            )

        if not full_blueprint:
            raise EvaluationServiceError(
                "The original case blueprint is required."
            )

        if full_blueprint.get("schema_version") != "3.2":
            raise EvaluationServiceError(
                "This blueprint version is not enabled "
                "for live evaluation."
            )

        # 1. Build the recorded clinical context.
        context = build_evaluation_context(
            session,
            full_blueprint,
        )

        # 2. Build the version-specific assessment rubric.
        rubric = build_assessment_rubric(
            full_blueprint,
            case_version_id=context.case_version_id,
            clinical_approval_verified=clinical_approval_verified,
        )

        if rubric.case_id != context.case_id:
            raise EvaluationServiceError(
                "Case identity mismatch."
            )

        if not rubric.criteria:
            raise EvaluationServiceError(
                "No assessment criteria are available."
            )

        # 3. Create isolated tools for this evaluation.
        clinical_tools = build_clinical_tools(context)

        verifier = ClinicalEvidenceVerifier(
            OpenRouterProvider()
        )

        evidence_tool = build_medical_evidence_tool(
            verifier,
            patient_age_years=_patient_age_years(
                full_blueprint
            ),
            max_calls=self.MAX_EVIDENCE_CALLS,
        )

        tools = [
            *clinical_tools,
            evidence_tool,
        ]

        # 4. Create the bounded agent.
        model = create_evaluation_model(self.config)

        graph = build_evaluation_graph(
            model=model,
            tools=tools,
            required_tools=REQUIRED_CLINICAL_TOOLS,
            max_model_calls=self.MAX_MODEL_CALLS,
        )

        structured_prompt = build_structured_assessment_prompt(
            rubric,
            simulation_id=context.simulation_id,
        )

        # 5. Execute the graph with fresh state.
        result = await graph.ainvoke(
            {
                "messages": [
                    SystemMessage(
                        content=EVALUATION_SYSTEM_PROMPT
                    ),
                    HumanMessage(
                        content=structured_prompt
                    ),
                ],
                "simulation_id": context.simulation_id,
                "case_id": context.case_id,
                "model_calls": 0,
            },
            config={
                "recursion_limit": self.config.recursion_limit
            },
        )

        if not REQUIRED_CLINICAL_TOOLS.issubset(
            completed_tools(result)
        ):
            raise EvaluationServiceError(
                "Required clinical tools did not complete."
            )

        messages = result["messages"]

        if not messages:
            raise EvaluationServiceError(
                "The agent returned no assessment."
            )

        agent_model_calls = result["model_calls"]

        if not 1 <= agent_model_calls <= self.MAX_MODEL_CALLS:
            raise EvaluationServiceError(
                "Agent model call budget exceeded."
            )

        # 6. Parse the structured assessment.
        assessment = parse_structured_assessment(
            messages[-1].content,
            rubric=rubric,
            simulation_id=context.simulation_id,
        )

        # 7. Register medical evidence from this run only.
        registry = build_medical_evidence_registry(
            messages,
            simulation_id=context.simulation_id,
        )

        # 8. Validate grounding and repair if permitted.
        repair_result = await validate_or_repair_assessment(
            assessment,
            context=context,
            rubric=rubric,
            registry=registry,
            model=model,
            remaining_model_calls=(
                self.MAX_MODEL_CALLS - agent_model_calls
            ),
        )

        assessment = apply_safety_policy(
            repair_result.assessment,
            rubric=rubric,
        )

        # 9. Calculate scores deterministically.
        scoring = calculate_clinical_score(
            assessment,
            rubric=rubric,
        )

        evidence_invocations = sum(
            1
            for message in messages
            if isinstance(message, ToolMessage)
            and message.name == "search_medical_evidence"
        )

        execution = ReportExecutionMetadata(
            model_name=model.model_name,
            agent_model_calls=agent_model_calls,
            repair_attempts=repair_result.repair_attempts,
            evidence_tool_invocations=evidence_invocations,
            execution_seconds=time.perf_counter() - started,
        )

        # 10. Assemble the final validated report.
        return build_final_evaluation_report(
            context=context,
            rubric=rubric,
            assessment=assessment,
            scoring=scoring,
            registry=registry,
            execution=execution,
        )
