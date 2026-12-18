"""Persistence model for structured clinical evaluation agent reports."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class SimulationAgentEvaluationModel(Base):
    """Persist versioned clinical evaluation reports."""

    __tablename__ = "simulation_agent_evaluations"

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )

    session_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("simulation_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )

    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    case_version_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("case_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )

    case_id: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
    )

    evaluator_version: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
    )

    report_version: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
    )

    overall_score_percent: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
    )

    official_score_available: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
    )

    report_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "session_id",
            "evaluator_version",
            name="uq_agent_evaluation_session_version",
        ),
        CheckConstraint(
            "overall_score_percent IS NULL OR "
            "(overall_score_percent >= 0 AND "
            "overall_score_percent <= 100)",
            name="ck_agent_evaluation_score_range",
        ),
        CheckConstraint(
            "NOT official_score_available OR "
            "overall_score_percent IS NOT NULL",
            name="ck_agent_evaluation_official_score",
        ),
    )
