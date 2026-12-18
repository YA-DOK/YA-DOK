"""Read-only integration test for evaluation case verification."""

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.ai.evaluation_agent.case_verification import (
    load_verified_evaluation_case,
)
from app.core.database import engine
from app.models.case import CaseVersion, ClinicalCase
from app.models.simulation_session import SimulationSessionModel
from app.services.case_review import blueprint_hash


def main():
    print("=" * 65)
    print("YA-DOK CASE VERIFICATION - DATABASE INTEGRATION")
    print("=" * 65)

    with Session(engine, autoflush=False) as db:
        try:
            db.execute(text("SET TRANSACTION READ ONLY"))

            result = db.execute(
                select(
                    SimulationSessionModel,
                    CaseVersion,
                    ClinicalCase,
                )
                .join(
                    CaseVersion,
                    SimulationSessionModel.case_version_id
                    == CaseVersion.id,
                )
                .join(
                    ClinicalCase,
                    CaseVersion.case_id == ClinicalCase.id,
                )
                .where(
                    SimulationSessionModel.is_completed.is_(True),
                    ClinicalCase.case_code == "SYN-PED-RESP-001",
                    CaseVersion.published_at.is_not(None),
                )
                .order_by(
                    SimulationSessionModel.created_at.desc()
                )
                .limit(1)
            ).first()

            if result is None:
                raise RuntimeError(
                    "No completed synthetic published session found."
                )

            session, version, case = result

            print("\n--- ORIGINAL SESSION ---")
            print("Case ID:", case.case_code)
            print("Completed:", session.is_completed)
            print("Session version ID:", session.case_version_id)
            print("Original version:", version.version_number)
            print("Current published version:",
                  case.published_version_number)
            print("Case archived:", case.archived_at is not None)

            verified = load_verified_evaluation_case(
                db,
                case_version_id=session.case_version_id,
                expected_case_id=case.case_code,
            )

            assert verified.clinical_approval_verified
            assert verified.case_id == case.case_code
            assert verified.case_version_id == str(
                session.case_version_id
            )
            assert verified.version_number == version.version_number
            assert verified.blueprint_sha256 == blueprint_hash(
                version.blueprint
            )
            assert verified.blueprint == version.blueprint
            assert verified.blueprint is not version.blueprint

            print("\n--- VERIFICATION RESULTS ---")
            print("Exact version loading: PASSED")
            print("Case identity verification: PASSED")
            print("Blueprint structural validation: PASSED")
            print("Publication requirements: PASSED")
            print("Public metadata requirements: PASSED")
            print("Independent approval verification: PASSED")
            print("SHA-256 integrity verification: PASSED")
            print("Blueprint copy isolation: PASSED")

            print("\nClinical approval:",
                  verified.clinical_approval_verified)
            print("Database transaction: READ ONLY")
            print("Database writes: 0")
            print("AI calls: 0")

        finally:
            db.rollback()

    print("=" * 65)
    print("CASE VERIFICATION INTEGRATION TEST PASSED")
    print("=" * 65)


if __name__ == "__main__":
    main()
