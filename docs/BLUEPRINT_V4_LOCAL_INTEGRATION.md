# YA-DOK — Blueprint v4 local integration

**Status:** local synthetic-data integration verified; clinical publication and production deployment are not approved.

**Baseline:** `41e97fa61f4716a881fdc32105f47d7f0fccc073` (`feature/blueprint-v4-integration`).
**Verification date:** 2026-11-29. Results below are from the developer's Windows PowerShell test runs, not a remote CI run.

## Scope and architecture

The existing v3.2 published-case runtime is retained. Version 4 is stored natively in the existing versioned JSONB catalogue, rather than converting it to v3.2 and losing information. The admin-only v4 draft import does not grant clinical approval or publication. A separate local-only builder bridge validates the three generated artifacts (clinical assembly, sandbox enrichment, quality gate), checks their identity, hashes and quarantine constraints, and preserves a version-linked private audit payload in `case_builder_imports`.

```text
Builder artifacts (synthetic fixtures)
  -> load_bundle / quarantine validation
  -> import_bundle / case_versions + case_builder_imports
  -> project_synthetic_v4 / private sandbox snapshot
  -> existing simulation engine + PostgreSQL session storage
  -> patient prompt and response contract (offline test)
  -> clinical tools -> completed-session descriptive review
```

| Component | Location |
|---|---|
| Native v4 contract | `backend/app/schemas/case_blueprint_v4.py` |
| Version dispatch | `backend/app/services/blueprint_versions.py` |
| Draft import | `backend/app/services/case_import.py`, `backend/app/api/routes/cases.py` |
| Admin catalogue | `backend/app/api/routes/admin_case_library.py` |
| Runtime projection | `backend/app/services/v4_sandbox_runtime.py` |
| Patient projection and validation | `backend/app/services/v4_sandbox_patient.py` |
| Builder bridge | `backend/app/services/v4_builder_bridge.py` |
| Private audit model | `backend/app/models/case.py` |
| Audit migration | `backend/alembic/versions/v4_0001_builder_imports.py` |
| Standalone simulation model registration fix | `backend/app/models/simulation_session.py` |

The bridge retains the original canonical draft. Fictional persona proposals remain separate; the end-to-end test explicitly selects a fictional respondent in a disposable copy for the offline patient turn. The F05 review is descriptive and does not assign clinical grades or penalties without an approved rubric.

## Verified results

| Check | Result |
|---|---|
| Full backend suite | 357 passed, 0 failed, 0 skipped (9.12 s in final run) |
| Ruff | All checks passed |
| Dedicated v4 PostgreSQL tests | 2 passed |
| F03 PostgreSQL tests, isolated execution | 6 passed |
| Sandbox runtime | 12 passed |
| Sandbox patient contract | 13 passed |
| Clinical review | 4 passed |
| Builder bridge | 11 passed |
| End-to-end tests | 2 passed |
| Alembic | Original nine revisions plus `v4_0001` applied locally |
| Public schema | 10 tables, including `alembic_version` |

Test counts for individual suites are included in the full backend suite, not additional tests. The final run reported three warnings: two existing dependency/API deprecations and the intentional duplicate-event rollback test's SQLAlchemy warning. pytest-asyncio also emitted a fixture-scope deprecation notice at startup.

The end-to-end tests exercise a synthetic builder artifact, actual local PostgreSQL storage, a private simulation snapshot, offline patient reply validation, clinical orders, persistent session reload and completed-session review. The database integration test rolls back its enclosing transaction. No external LLM calls occur in that test.

## Reproduce locally (Windows PowerShell)

Use a Python 3.12 environment with `backend/requirements-test.txt`. Run from the backend directory. Never use a shared or cloud database for the commands below.

For a new disposable environment only, create the test container (do not recreate an existing one):

```powershell
docker run -d --name yadok-v4-test-db `
  -e POSTGRES_USER=yadok_test `
  -e POSTGRES_PASSWORD=yadok_local_test `
  -e POSTGRES_DB=yadok_v4_test `
  -p 127.0.0.1:25432:5432 postgres:16-alpine
docker exec yadok-v4-test-db pg_isready -U yadok_test -d yadok_v4_test
docker exec yadok-v4-test-db createdb -U yadok_test yadok_f03_test
```

These are disposable test credentials, not project secrets. Bootstrap the minimal Supabase-style dependencies in the new F03 database before applying migrations:

```powershell
@'
CREATE SCHEMA IF NOT EXISTS auth;
CREATE TABLE IF NOT EXISTS auth.users (
    id UUID PRIMARY KEY,
    raw_user_meta_data JSONB DEFAULT '{}'::jsonb
);
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        CREATE ROLE anon NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        CREATE ROLE authenticated NOLOGIN;
    END IF;
END
$$;
'@ | docker exec -i yadok-v4-test-db psql -U yadok_test -d yadok_f03_test -v ON_ERROR_STOP=1
```

Apply migrations using a dedicated URL scoped to the child process:

```powershell
@'
import os
from pathlib import Path
from alembic import command
from alembic.config import Config
url = 'postgresql+psycopg://yadok_test:yadok_local_test@127.0.0.1:25432/yadok_f03_test'
os.environ['DATABASE_URL'] = url
os.environ['MIGRATION_DATABASE_URL'] = url
command.upgrade(Config(str(Path('alembic.ini').resolve())), 'head')
'@ | python -
```

Then run the verification suite:

```powershell
$env:F03_TEST_DATABASE_URL = 'postgresql+psycopg://yadok_test:yadok_local_test@127.0.0.1:25432/yadok_f03_test'
$env:YADOK_V4_TEST_DATABASE_URL = 'postgresql+psycopg://yadok_test:yadok_local_test@127.0.0.1:25432/yadok_v4_test'
python -m ruff check .
python -m pytest -q tests/test_f03_postgres_integration.py
python -m pytest -q tests/test_v4_end_to_end.py
python -m pytest -q -rs
```

The original F03 fixture now creates/deletes synthetic `auth.users` records, so the real profile foreign key and trigger are exercised. The v4 PostgreSQL tests create temporary schemas in `yadok_v4_test`. The migrated `yadok_f03_test` database is used by the F03, bridge and end-to-end tests.

## Builder bridge dry run

From `backend`, use the checked-in synthetic fixture:

```powershell
python -m app.services.v4_builder_bridge `
  --assembly tests/fixtures/builder_bundle/clinical_blueprints.json `
  --enrichment tests/fixtures/builder_bundle/sandbox_enrichment.json `
  --gate tests/fixtures/builder_bundle/quality_gate.json
```

The default mode performs no database writes. An explicit `--write-local-test --confirm-authorized-local-data` pair permits synthetic-only writes via the CLI to the dedicated migrated local database. Do not use these flags with real records. The bridge CLI checks the exact local host, port and database; the service function assumes a trusted caller and checks the database name. Neither source labels nor matching hashes establish consent, anonymization, provenance authenticity or medical correctness.

## Boundaries and outstanding work

- Local service-level integration is verified; student-facing v4 sessions, frontend integration, live provider responses and cloud deployment are not implemented or verified by this milestone.
- The end-to-end run begins with pre-generated synthetic builder artifacts, not a live spreadsheet-to-LLM pipeline run. The separately developed Case Builder is not incorporated into this branch by these changes.
- The existing clinical approval/publication route remains restricted to the supported v3.2 contract. A v4 draft is not a clinically approved case. No automatic clinical approval or scoring is enabled.
- Real-case import through the bridge, privacy/consent attestation, sufficient clinical data, independent clinical review and clinician-approved rubrics remain outstanding. The private audit table has RLS enabled and explicit revocations, but the full Supabase authentication and role-policy behavior was not verified in the local stub environment.
- Numeric and structural reply checks do not prove medical semantic correctness. A wider dataset evaluation is still needed.
- `v4_0001` has a deliberately blocked automatic downgrade; an archival and rollback review is required before removing audit data. Do not apply this migration to shared Supabase without a reviewed deployment plan.

## References

- [YA-DOK baseline](https://github.com/YA-DOK/YA-DOK/tree/41e97fa61f4716a881fdc32105f47d7f0fccc073)
- [PostgreSQL JSON types](https://www.postgresql.org/docs/current/datatype-json.html)
- [PostgreSQL row security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)
- [Alembic tutorial](https://alembic.sqlalchemy.org/en/latest/tutorial.html)
