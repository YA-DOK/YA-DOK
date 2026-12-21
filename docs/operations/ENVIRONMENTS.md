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

How it works: nothing is removed from a report. Every report is **rebuilt from an
allowlist**, each field is checked against the only shape it may have, and **no free
text is sent at all**. A second layer, the last stop before the network, sends only
reports built that way, in an envelope with our own headers.

What is sent: error type; stack trace (backend: file, function, line and code;
frontend: built file and position, plus the built code on its server, which Sentry maps
back to our source when source maps are uploaded); the
route **template** (`/api/v1/simulation/sessions/{session_id}`, `/simulation/[id]`);
HTTP method; for a logged error, where it was logged (logger, function, line);
runtime/OS versions, release, environment. Error **messages are always replaced** with
`[redacted]`; an exception class may opt in to a fixed public message with a
class-level `public_code` (Python) / `static publicCode` (TypeScript), one lowercase
word such as `judge_timeout`.

What is never sent: bodies (patient chat, diagnoses, plans), user identity, cookies,
any request header, concrete URLs and query strings (OAuth and recovery codes), local
variables, log texts, breadcrumbs, LLM prompts or answers, database parameters,
attachments, sessions, traces, metrics, Session Replay. The browser connects to Sentry
directly, so Sentry sees its IP address like any website does; reports tell Sentry not
to store it. Also turn on **Prevent Storing of IP Addresses** in the Sentry project
(Settings > Security & Privacy).

The tests run the real SDK of every runtime (Python, Next.js server, edge, browser)
against a local HTTP server that plays Sentry, put markers in every place a leak could
come from, and search every byte received: `backend/tests/test_observability_transport.py`
and `frontend/scripts/test-sentry-privacy.mjs`. The code is in
`backend/app/core/observability.py` and `frontend/lib/observability/sentry-options.ts`.

SQLAlchemy engines are created with `hide_parameters=True`, so database errors
in logs never contain bound values either.

## Clinical approvals (database rules, migration `f11_0001`)

- A version is **certified** when it has an approval whose `snapshot_sha256` (computed by
  the database at insert) equals the SHA-256 of its stored blueprint text. Catalogue,
  session start, every step of a running session, patient chat, voice, new evaluations,
  publish and restore all use this one rule (`backend/app/services/case_playability.py`).
- The database accepts an approval only if its receipt (the hash of what the reviewer
  approved) matches the blueprint stored at that moment.
- Approvals are **permanent records**: no update, delete or truncate. A mistaken approval
  is corrected by approving and publishing a NEW version; the old one stays as history.
- An approved version never changes. A live case must point at a certified version
  (checked at commit, also on restore). Violations return HTTP 409.
- A session on a version without a valid approval stays in the student's history; if it is
  finished it can be read, if not it cannot continue (409 `CASE_NOT_APPROVED`).
- The Supabase API roles (`anon`, `authenticated`, `service_role`) have no access to
  `cases`, `case_versions` and `case_review_approvals`; only the backend's own database
  role does. That role owns the tables and could switch the rules off, so its password is
  the trust boundary.

### Running the upgrade

1. Take a fresh backup, and pick a quiet moment: the three tables are locked while it runs
   (well under a second for our data; requests that need them wait).
2. **Migrate first, deploy the new backend after.** The new code needs the new column; on
   the old database its case pages fail, including the one used to archive a case in step 4.
3. `alembic upgrade heads`. If it stops with `lock timeout` (something else held the tables
   for 10 seconds) or `deadlock detected`, nothing was changed: run it again.
4. If it stops and names live cases, their approval does not match what is stored. Archive
   them, run it again, deploy the new backend and frontend, then bring them back as
   described below.
5. If it warns about unfinished sessions, they are on versions without a valid approval.
   Nothing needs to be done: students start again on a valid case.

### Bringing back an archived case without a valid approval

On the admin cases page: **Return to draft**, **Restore**, submit the clinical review
(it becomes a new version), **Publish**. Nothing old is deleted.

## Branch protection (GitHub settings, done by a repository admin)

For `develop` and `main`:

- Require a pull request with 1 approval (already on for `develop`); dismiss stale approvals on new
  commits; require approval of the most recent push (the person who pushed last cannot be the approver).
- **Require status checks to pass**, branch up to date: `test`, `database` (Backend CI), `check`
  (Frontend CI). These workflows run on every pull request (no path filter) so the checks always report.
- Require conversation resolution; block force pushes and deletions.
- **Do not allow bypassing the above settings** (include administrators).
