"""Run backend tests without developer credentials, provider calls or workspace SQLite writes.

With --postgres-bin, create a disposable loopback cluster for the real PostgreSQL tests.
Pass any other arguments to pytest. Run from backend using the project's interpreter.
"""
import argparse
import os
import secrets
import socket
import subprocess
import sys
from contextlib import contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
from pydantic_settings.sources import DotEnvSettingsSource

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@contextmanager
def postgres(bin_dir, root):
    import psycopg
    from sqlalchemy import URL, create_engine, text

    from app.ai.f04.postgres_repository import PostgresChatRepository  # noqa: F401
    from app.core.database import Base
    from app.models.profile import auth_users
    from app.models.simulation_event import SimulationEventModel  # noqa: F401

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    data = root / "pg"
    password = secrets.token_urlsafe(32)
    pwfile = root / "initial-password"
    pwfile.write_text(password, encoding="ascii")
    def pg(tool, *args):
        subprocess.run([str(bin_dir / tool), *map(str, args)], check=True, stdout=subprocess.DEVNULL)
    pg("initdb", "-D", data, "-U", "fixture", "-A", "scram-sha-256", "--pwfile", pwfile, "-E", "UTF8", "--no-locale")
    pwfile.unlink()
    pg("pg_ctl", "-D", data, "-l", root / "postgres.log", "-o", f"-h 127.0.0.1 -p {port}", "-w", "start")
    try:
        with psycopg.connect(host="127.0.0.1", port=port, user="fixture", password=password,
                             dbname="postgres", autocommit=True) as conn:
            conn.execute("CREATE DATABASE yadok_f03_test")
        url = URL.create("postgresql+psycopg", username="fixture", password=password,
                         host="127.0.0.1", port=port, database="yadok_f03_test")
        engine = create_engine(url)
        with engine.begin() as db:
            db.execute(text("CREATE SCHEMA auth"))
            auth_users.create(db)
            Base.metadata.create_all(db)
            # The existing PG fixtures insert synthetic profile IDs. Supply their
            # corresponding synthetic auth identities while retaining the real FK.
            db.execute(text("""CREATE FUNCTION fixture_identity() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN INSERT INTO auth.users VALUES (NEW.id) ON CONFLICT DO NOTHING; RETURN NEW; END $$"""))
            db.execute(text("""CREATE TRIGGER fixture_identity BEFORE INSERT ON profiles
                FOR EACH ROW EXECUTE FUNCTION fixture_identity()"""))
        engine.dispose()
        with patch.dict(os.environ, F03_TEST_DATABASE_URL=url.render_as_string(hide_password=False)):
            yield
    finally:
        pg("pg_ctl", "-D", data, "-m", "fast", "-w", "stop")


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--postgres-bin", type=Path)
    args, pytest_args = parser.parse_known_args()
    from app.simulation.local_store import LocalSimulationStore

    for key in ("DATABASE_URL", "MIGRATION_DATABASE_URL", "SUPABASE_URL", "SUPABASE_KEY",
                "OPENROUTER_API_KEY", "ELEVENLABS_API_KEY", "F03_TEST_DATABASE_URL",
                "YA_DOK_F03_STORAGE", "YA_DOK_F03_RUNTIME", "VOICE_ENABLED", "APP_ENV"):
        os.environ.pop(key, None)
    with TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        root = Path(directory)
        with patch.object(DotEnvSettingsSource, "_read_env_files", return_value={}), \
             patch.object(LocalSimulationStore.__init__, "__defaults__", (root / "simulation.db",)), \
             (postgres(args.postgres_bin, root) if args.postgres_bin else nullcontext()):
            return pytest.main(pytest_args or ["-q"])


if __name__ == "__main__":
    sys.exit(main())
