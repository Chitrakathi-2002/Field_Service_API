#!/usr/bin/env sh
# Back up the stack's PostgreSQL database to ./backups/<db>_<UTC timestamp>.dump
# (custom format: compressed, restorable with restore_db.sh). Safe to run any time.
#   sh infrastructure/scripts/backup_db.sh
set -eu
cd "$(dirname "$0")/../.."
mkdir -p backups
DB_NAME=$(docker compose --env-file ../.env exec -T db sh -c 'printf %s "$POSTGRES_DB"' < /dev/null)
OUT="backups/${DB_NAME}_$(date -u +%Y%m%dT%H%M%SZ).dump"
docker compose --env-file ../.env exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner' > "$OUT"
# Verify the archive is readable before reporting success.
docker compose --env-file ../.env exec -T db pg_restore --list < "$OUT" > /dev/null
echo "Backup written: $OUT ($(wc -c < "$OUT") bytes)"
