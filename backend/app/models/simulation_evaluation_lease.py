"""Database-backed execution leases for clinical evaluations."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class SimulationEvaluationLeaseModel(Base):
    __tablename__ = "simulation_evaluation_leases"

    __table_args__ = (
        CheckConstraint(
            "expires_at > acquired_at",
            name="ck_evaluation_lease_expiration",
        ),
    )

    session_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(
            "simulation_sessions.id",
            ondelete="CASCADE",
        ),
        primary_key=True,
    )

    evaluator_version: Mapped[str] = mapped_column(
        String(32),
        primary_key=True,
    )

    owner_token: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        nullable=False,
    )

    acquired_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
