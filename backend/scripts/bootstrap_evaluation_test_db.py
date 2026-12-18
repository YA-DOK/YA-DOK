"""Bootstrap the isolated YA-DOK evaluator test database."""

from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from alembic import command
from app.core.config import settings


def validate_local_url(raw_url):
    url = make_url(raw_url)

    if (
        url.drivername != "postgresql+psycopg"
        or url.host != "127.0.0.1"
        or url.port != 5433
        or url.database != "yadok_evaluator_test"
        or url.query
    ):
        raise RuntimeError(
            "UNSAFE DATABASE TARGET. Operation aborted."
        )

    return url


def main():
    runtime_url = validate_local_url(settings.database_url)
    migration_url = validate_local_url(
        settings.migration_database_url
    )

    if runtime_url != migration_url:
        raise RuntimeError(
            "Runtime and migration connections must match."
        )

    engine = create_engine(
        migration_url,
        connect_args={"sslmode": "disable"},
    )

    try:
        with engine.begin() as conn:
            row = conn.execute(text(
                "SELECT current_database(), "
                "inet_server_addr(), inet_server_port()"
            )).one()

            if (
                row[0] != "yadok_evaluator_test"
                or str(row[1]) != "127.0.0.1"
                or row[2] != 5433
            ):
                raise RuntimeError(
                    "Database identity verification failed."
                )

            print("Database safety verification: PASSED")

            conn.execute(text("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_roles
                        WHERE rolname = 'anon'
                    ) THEN
                        CREATE ROLE anon NOLOGIN;
                    END IF;

                    IF NOT EXISTS (
                        SELECT 1 FROM pg_roles
                        WHERE rolname = 'authenticated'
                    ) THEN
                        CREATE ROLE authenticated NOLOGIN;
                    END IF;
                END
                $$;
            """))

            conn.execute(text(
                "CREATE SCHEMA IF NOT EXISTS auth"
            ))

            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS auth.users (
                    id UUID PRIMARY KEY
                        DEFAULT gen_random_uuid(),
                    raw_user_meta_data JSONB NOT NULL
                        DEFAULT '{}'::jsonb
                )
            """))

            print("Local Supabase-compatible roles: READY")
            print("Local auth schema: READY")
            print("Local auth.users table: READY")

    finally:
        engine.dispose()

    print("Applying existing YA-DOK migrations...")

    config = Config("alembic.ini")
    command.upgrade(config, "f07_0001")

    print("BASELINE DATABASE BOOTSTRAP PASSED")


if __name__ == "__main__":
    main()
