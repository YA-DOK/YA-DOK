
"""Read-only integration check for an existing simulation."""

import os
from uuid import UUID

from sqlalchemy import select, text

from app.ai.evaluation_agent.context import (
    build_evaluation_context,
)
from app.ai.evaluation_agent.tools import build_clinical_tools
from app.core.database import SessionLocal
from app.models.case import CaseVersion
from app.models.simulation_session import SimulationSessionModel
from app.services.simulation_pg_service import (
    PostgresSimulationService,
    _hydrate,
)


def main():
    print("=" * 60)
    print("YA-DOK DATABASE INTEGRATION TEST")
    print("=" * 60)

    if SessionLocal is None:
        raise RuntimeError("Database is not configured.")

    session_id = UUID(os.environ["EVAL_TEST_SESSION_ID"])
    user_id = UUID(os.environ["EVAL_TEST_USER_ID"])

    print("[1/5] Loading authorized completed session...")

    with SessionLocal() as db:
        db.execute(text("SET TRANSACTION READ ONLY"))

        row = db.scalar(
            select(SimulationSessionModel).where(
                SimulationSessionModel.id == session_id,
                SimulationSessionModel.user_id == user_id,
                SimulationSessionModel.is_completed.is_(True),
                SimulationSessionModel.case_version_id.is_not(None),
            )
        )

        if row is None:
            raise RuntimeError(
                "No matching completed session with a case version."
            )

        events = PostgresSimulationService._events(
            db,
            row.id,
        )

        print("[2/5] Loading original case version...")

        version = db.get(
            CaseVersion,
            row.case_version_id,
        )

        if version is None:
            raise RuntimeError("Case version not found.")

        session = _hydrate(row, events)

        hydrated_version_id = getattr(
            session, "case_version_id", None
        )

        if (
            hydrated_version_id is not None
            and str(hydrated_version_id) != str(version.id)
        ):
            raise RuntimeError("Case version mismatch.")

        session.case_version_id = str(version.id)

        blueprint = version.blueprint

        print("[3/5] Building evaluation context...")

        context = build_evaluation_context(
            session,
            blueprint,
        )

        print("[4/5] Building clinical tools...")

        tools = {
            item.name: item
            for item in build_clinical_tools(context)
        }

        summary = tools["get_session_summary"].invoke({})
        truth = tools["get_case_ground_truth"].invoke({})
        history = tools["get_conversation_history"].invoke({})
        findings = tools["get_clinical_findings"].invoke({})
        actions = tools["get_student_actions"].invoke({})

        print("[5/5] Validating tool outputs...")

        assert len(tools) == 5
        assert summary["simulation_id"] == str(session_id)
        assert summary["case_version_id"] == str(version.id)

        assert truth.get("ground_truth")
        assert history["message_count"] == len(
            context.conversation
        )

        assert len(findings["examinations"]) == len(
            context.examinations
        )

        assert len(findings["investigations"]) == len(
            context.investigations
        )

        assert actions["event_count"] == len(events)

        assert [
            event["event_id"]
            for event in actions["events"]
        ] == [str(event.id) for event in events]

        assert [
            event["sequence_number"]
            for event in actions["events"]
        ] == [event.sequence_number for event in events]

        print("\n--- SESSION SUMMARY ---")
        print("Case ID:", context.case_id)
        print("Case version:", version.version_number)
        print("Mode:", context.mode)
        print("Completed:", session.is_completed)
        print("Timed out:", context.timed_out)
        print("Diagnosis submitted:", bool(context.diagnosis))
        print("Management submitted:", bool(context.treatment_plan))

        print("\n--- DATA COVERAGE ---")
        print("Conversation messages:", len(context.conversation))
        print("Examinations:", len(context.examinations))
        print("Investigations:", len(context.investigations))
        print("Timeline events:", len(context.timeline))
        print("Successful tools:", len(tools))

        db.rollback()

    print("\nDatabase writes: 0")
    print("OpenRouter calls: 0")

    print("=" * 60)
    print("DATABASE INTEGRATION TEST PASSED")
    print("=" * 60)


if __name__ == "__main__":
    main()
