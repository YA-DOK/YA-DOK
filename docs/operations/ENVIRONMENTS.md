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

What is sent: stack traces, route, release, environment. What is never sent:
request or response bodies (patient chat, diagnoses, plans), user identity,
cookies, auth headers, LLM prompts or answers, database query parameters,
Session Replay. See `backend/app/core/observability.py` and
`frontend/lib/observability/sentry-options.ts`.

## Branch protection (GitHub settings, done by a repository admin)

For `develop` and `main`:

- Require a pull request with 1 approval (already on for `develop`).
- **Require status checks to pass**: `Backend CI / test`, `Backend CI / database`, `Frontend CI / check`.
- **Do not allow bypassing the above settings** (include administrators).
