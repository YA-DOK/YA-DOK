# Environments, backups and monitoring

## Environments

| Environment | Database | Used for | Who may write |
| --- | --- | --- | --- |
| Local | Local PostgreSQL (`yadok_f03_test`) | Development and integration tests | Anyone |
| Staging | Separate Supabase project (Free plan) | Trying changes with real flows before they reach users; migrations run here first | Team |
| Production | Current Supabase project | Real users | Only through migrations and the app |

Rules:

1. A migration runs on staging first, then production, never the other way.
2. Take a backup of production before every migration (below).
3. Test sessions, experiments and demo data belong on staging, never production.

### Creating staging (one time)

1. In Supabase, create a second project in the same organization (the Free plan allows two active projects).
2. Copy its database connection string and API keys into a separate `.env.staging` (never committed).
3. Apply the migrations: `MIGRATION_DATABASE_URL=<staging url> alembic upgrade head` from `backend/`.
4. Note: Free projects pause after one week without activity; open the dashboard to resume.

## Backups

The Supabase Free plan has **no automatic backups**
([pricing](https://supabase.com/pricing)). Until production moves to the Pro plan
(daily backups kept 7 days), run a manual backup:

```bash
BACKUP_DATABASE_URL='<production connection string>' ops/backup_database.sh backups/
```

- Needs PostgreSQL 17 client tools (`pg_dump`, `pg_restore`); on Windows, install them with the PostgreSQL 17 installer ("Command Line Tools" only).
- The dump holds user and session data: store it privately; `backups/` is git-ignored.
- Restore into staging to check a backup: `pg_restore --no-owner --dbname '<staging url>' backups/<file>.dump`.

Moving production to Pro also allows turning on **leaked-password protection**
in Supabase Auth (it is not available on the Free plan).

## Error monitoring (Sentry)

Disabled unless a DSN is configured. Set `SENTRY_DSN` (backend) and
`NEXT_PUBLIC_SENTRY_DSN` (frontend), and optionally `SENTRY_ENVIRONMENT` /
`NEXT_PUBLIC_SENTRY_ENVIRONMENT` (`staging`, `production`).

How it works: nothing is removed from a report; every report is **rebuilt from an
allowlist** of safe fields, so anything not on the list (including fields a future
SDK adds) is never sent.

What is sent: error type, stack trace (file, function, line, code lines), the route
**template** (`/api/v1/simulation/sessions/{session_id}`, `/simulation/[id]`), HTTP
method, `content-type`/`content-length`/`accept`, the log message template,
runtime/OS versions, release, environment, trace ids. Error **messages are always
replaced** with `[redacted]` (libraries such as Pydantic, FastAPI and database
drivers quote input values in them); an exception class may opt in to a fixed public
message with a class-level `public_code` (Python) / `static publicCode` (TypeScript).

What is never sent: request or response bodies (patient chat, diagnoses, plans),
user identity, IP addresses, cookies, Referer, forwarding or custom headers,
concrete URLs and query strings (OAuth and recovery codes), local variables, log
message arguments (ruff rule G keeps log templates constant), breadcrumbs, LLM
prompts or answers, database query parameters, release-health sessions, Session
Replay. Performance tracing is off: our own sampler decides (0 by default), so a
request carrying a "sampled" trace header cannot switch it on; if it is ever turned
on, spans keep only the route template and timing.

Real-SDK tests run hostile requests (markers in exception messages, chained causes,
Referer/custom headers, URL paths, query strings, incoming sampled traces) through
the actual SDKs with an in-memory transport and fail if a marker reaches the wire:
`backend/tests/test_observability_transport.py` and
`frontend/scripts/test-sentry-privacy.mjs`. See
`backend/app/core/observability.py` and
`frontend/lib/observability/sentry-options.ts`.

SQLAlchemy engines are created with `hide_parameters=True`, so database errors
in logs never contain bound values either.

## Clinical approvals (database rules, migration `f11_0001`)

- A version is **certified** when it has an approval whose `snapshot_sha256` (computed by
  the database at insert) equals the SHA-256 of its stored blueprint text. Catalogue,
  session start, patient chat, voice, publish and restore all use this one rule
  (`backend/app/services/case_playability.py`).
- Approvals are **permanent records**: no update, delete or truncate. A mistaken approval
  is corrected by approving and publishing a NEW version; the old one stays as history.
- An approved version never changes. A live case must point at a certified version
  (checked at commit, also on restore). Violations return HTTP 409.
- Upgrading an existing database verifies every existing approval against the
  application's hash; if a live case would be uncertified, the upgrade stops and names
  it (archive it or approve a new version, then upgrade again). Run `alembic upgrade heads`
  only after a fresh backup.

## Branch protection (GitHub settings, done by a repository admin)

For `develop` and `main`:

- Require a pull request with 1 approval (already on for `develop`); dismiss stale approvals on new
  commits; require approval of the most recent push (the person who pushed last cannot be the approver).
- **Require status checks to pass**, branch up to date: `test`, `database` (Backend CI), `check`
  (Frontend CI). These workflows run on every pull request (no path filter) so the checks always report.
- Require conversation resolution; block force pushes and deletions.
- **Do not allow bypassing the above settings** (include administrators).
