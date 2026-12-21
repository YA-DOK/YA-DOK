
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings

# Database connection
engine = None
SessionLocal = None

if settings.database_url:
    engine = create_engine(
        settings.database_url,
        pool_pre_ping=True,
        # Error messages (and so error reports/logs) never quote bound values
        # such as chat text, diagnoses, plans or user ids.
        hide_parameters=True,
        connect_args={
            "sslmode": ("disable" if make_url(settings.database_url).host in ("localhost", "127.0.0.1", "::1") else "require"),
            # Fail fast on a network/DNS blip instead of hanging a request for minutes.
            "connect_timeout": 10,
        },
    )

    # Database sessions
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
    )


# Base class for database models
class Base(DeclarativeBase):
    pass


# Dependency for FastAPI endpoints
def get_db() -> Generator[Session, None, None]:
    if SessionLocal is None:
        raise RuntimeError(
            "Database is not configured. "
            "Set DATABASE_URL in the project's .env file."
        )

    with SessionLocal() as db:
        yield db
