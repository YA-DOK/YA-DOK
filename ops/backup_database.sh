#!/usr/bin/env bash
# Manual logical backup of a YA-DOK PostgreSQL (Supabase) database.
#
# The Supabase Free plan has no automatic backups, so run this before any
# migration and regularly until production moves to a paid plan.
#
# Usage:  BACKUP_DATABASE_URL='postgresql://...' ops/backup_database.sh [out-dir]
# Needs pg_dump from PostgreSQL 17 or newer (the server runs 17).
# The dump contains user and session data: keep it private, never commit it.
set -euo pipefail

: "${BACKUP_DATABASE_URL:?Set BACKUP_DATABASE_URL to the database connection string}"
out_dir="${1:-backups}"
mkdir -p "$out_dir"
chmod 700 "$out_dir"

major="$(pg_dump --version | sed -E 's/[^0-9]*([0-9]+).*/\1/')"
if [ "$major" -lt 17 ]; then
  echo "pg_dump $major is older than the server (17); install PostgreSQL 17 client tools" >&2
  exit 1
fi

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
file="$out_dir/yadok-$stamp.dump"
# Custom format: compressed, restorable table by table with pg_restore.
pg_dump "$BACKUP_DATABASE_URL" --format=custom --no-owner --no-privileges \
  --schema=public --file="$file"
chmod 600 "$file"
pg_restore --list "$file" >/dev/null   # fails if the file is unreadable
echo "Backup written: $file ($(du -h "$file" | cut -f1))"
