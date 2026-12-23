#!/usr/bin/env sh
# Restore a backup made by backup_db.sh. DESTRUCTIVE: replaces the current database contents.
#   sh infrastructure/scripts/restore_db.sh backups/field_service_db_20261222T020000Z.dump
# Stops api/worker first so nothing writes during the restore, then starts them again.
set -eu
cd "$(dirname "$0")/../.."
FILE="${1:?usage: restore_db.sh <backup.dump>}"
[ -f "$FILE" ] || { echo "No such file: $FILE" >&2; exit 1; }
DB_NAME=$(docker compose --env-file ../.env exec -T db sh -c 'printf %s "$POSTGRES_DB"' < /dev/null)
printf 'This REPLACES all data in database "%s" with %s.\nType the database name to continue: ' "$DB_NAME" "$FILE"
read -r CONFIRM || CONFIRM=""
[ "$CONFIRM" = "$DB_NAME" ] || { echo "Aborted."; exit 1; }
docker compose --env-file ../.env stop api worker
docker compose --env-file ../.env exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner --single-transaction' < "$FILE"
docker compose --env-file ../.env up -d api worker
echo "Restored $FILE into $DB_NAME. Check: docker compose --env-file ../.env ps"
