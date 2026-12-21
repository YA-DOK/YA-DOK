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

What is sent: error type, stack trace (code lines only), route without query
string, release, environment, and the message of our own exceptions.

What is never sent: request or response bodies (patient chat, diagnoses,
plans), user identity, IP addresses, cookies, headers outside a short
allowlist, query strings (OAuth and recovery codes), local variables in stack
frames, log message arguments, breadcrumbs, LLM prompts or answers, database
query parameters, the text of database/driver errors (they can quote stored
values), Session Replay. Performance tracing is off (`SENTRY_TRACES_SAMPLE_RATE=0`);
if it is ever turned on, spans are reduced to route-level metadata.

Two tests send a real event through each SDK and fail if chat text, an email,
a cookie or a code in a URL appears in what would be sent:
`backend/tests/test_observability.py` and
`frontend/scripts/test-sentry-privacy.mjs`. See
`backend/app/core/observability.py` and
`frontend/lib/observability/sentry-options.ts`.

SQLAlchemy engines are created with `hide_parameters=True`, so database errors
in logs never contain bound values either.

## Branch protection (GitHub settings, done by a repository admin)

For `develop` and `main`:

- Require a pull request with 1 approval (already on for `develop`); dismiss stale approvals on new
  commits; require approval of the most recent push (the person who pushed last cannot be the approver).
- **Require status checks to pass**, branch up to date: `test`, `database` (Backend CI), `check`
  (Frontend CI). These workflows run on every pull request (no path filter) so the checks always report.
- Require conversation resolution; block force pushes and deletions.
- **Do not allow bypassing the above settings** (include administrators).
