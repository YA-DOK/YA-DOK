"""Run evaluator migrations against the isolated local database."""

import argparse

from alembic.config import Config
from sqlalchemy import create_engine, text

from alembic import command
from app.core.config import settings
from scripts.bootstrap_evaluation_test_db import validate_local_url


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "action",
        choices=["upgrade", "downgrade", "current"],
    )

    args = parser.parse_args()

    runtime_url = validate_local_url(settings.database_url)
    migration_url = validate_local_url(
        settings.migration_database_url
    )

    if runtime_url != migration_url:
        raise RuntimeError("Database URLs do not match.")

    engine = create_engine(
        migration_url,
        connect_args={"sslmode": "disable"},
    )

    try:
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT current_database(), "
                "inet_server_addr(), inet_server_port()"
            )).one()

            if (
                row[0] != "yadok_evaluator_test"
                or str(row[1]) != "127.0.0.1"
                or row[2] != 5433
            ):
                raise RuntimeError("Unsafe database target.")

            print("Local database safety check: PASSED")
    finally:
        engine.dispose()

    config = Config("alembic.ini")

    if args.action == "upgrade":
        command.upgrade(config, "f07_0002")

    elif args.action == "downgrade":
        command.downgrade(config, "f07_0001")

    else:
        command.current(config)

    print(f"Migration {args.action}: PASSED")


if __name__ == "__main__":
    main()
