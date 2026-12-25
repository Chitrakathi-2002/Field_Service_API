#!/usr/bin/env bash
# Install one release on this server. Runs on the EC2 server as root; the deploy workflow starts
# it through AWS Systems Manager (send_to_server.sh). It never prints a secret.
#
# Settings (environment variables):
#   ENVIRONMENT   staging | production
#   IMAGE         full image name with an immutable tag, for example <registry>/field-service-api:sha-1a2b...
#   API_DOMAIN    the API's public host name, for example api.example.com
#   AWS_REGION    region of the registry and of Parameter Store
#   MODE          deploy (default) | rollback   (rollback: no backup, no migration)
#
# What it does:
#   1. reads the settings and secrets from Parameter Store (/field-service/<ENVIRONMENT>/)
#   2. downloads the image; the running version is not touched yet
#   3. deploy only: backs up the database, then runs the migrations
#   4. replaces the containers and waits until they are healthy
#   5. if they do not become healthy, starts the previous release again and exits with an error
#
# A migration is never reversed here: that can destroy data. See README.md in this folder.
set -euo pipefail
umask 077

: "${ENVIRONMENT:?}" "${IMAGE:?}" "${API_DOMAIN:?}" "${AWS_REGION:?}"
MODE="${MODE:-deploy}"
FS_HOME="${FS_HOME:-/opt/field-service}"
WAIT_SECONDS="${WAIT_SECONDS:-180}"
KEEP_RELEASES="${KEEP_RELEASES:-5}"
KEEP_BACKUPS="${KEEP_BACKUPS:-7}"
SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

log() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*"; }
fail() { log "ERROR: $*" >&2; exit 1; }

[[ "$ENVIRONMENT" =~ ^(staging|production)$ ]] || fail "ENVIRONMENT must be staging or production"
[[ "$MODE" =~ ^(deploy|rollback)$ ]] || fail "MODE must be deploy or rollback"
[[ "$IMAGE" =~ ^[A-Za-z0-9./:_-]+:[A-Za-z0-9._-]+$ ]] || fail "IMAGE is not a valid image name"
[[ "$IMAGE" != *:latest ]] || fail "Use an immutable tag, not latest"

mkdir -p "$FS_HOME"/{releases,state,backups}
exec 9> "$FS_HOME/state/deploy.lock"
flock -w 300 9 || fail "Another deployment is still running on this server"

TAG="${IMAGE##*:}"
RELEASE="$(date -u +%Y%m%dT%H%M%SZ)-${TAG}"
RELEASE_DIR="$FS_HOME/releases/$RELEASE"
PREVIOUS="$(cat "$FS_HOME/state/current" 2>/dev/null || true)"

# Compose prefers environment variables over compose.env. Without this line, a return to the
# previous release would start the new image again, because IMAGE is set for this script.
export -n IMAGE API_DOMAIN HTTP_PORT HTTPS_PORT POSTGRES_CLIENT_IMAGE

# compose <release dir> <arguments...>
compose() {
  local dir="$1"
  shift
  docker compose --env-file "$dir/compose.env" -f "$dir/docker-compose.server.yml" "$@"
}

record() { printf '%s %s %s %s\n' "$(date -u +%FT%TZ)" "$MODE" "$TAG" "$1" >> "$FS_HOME/state/history.log"; }

# After a rollback the database can be ahead of the image, and "ready" is then 503 although the
# API works. The answer still says whether the database can be reached, so check that part.
database_ok() {
  docker exec field-service-api python -c '
import json, sys, urllib.error, urllib.request
try:
    body = urllib.request.urlopen("http://127.0.0.1:8000/api/v1/health/ready", timeout=8).read()
except urllib.error.HTTPError as error:
    body = error.read()
sys.exit(json.loads(body)["checks"]["database"] != "ok")'
}

# start <release dir>
start() {
  compose "$1" up -d --no-build --remove-orphans --wait --wait-timeout "$WAIT_SECONDS" api worker caddy \
    && database_ok
}

write_settings() {
  aws ssm get-parameters-by-path --region "$AWS_REGION" --path "/field-service/$ENVIRONMENT/" \
    --with-decryption --query 'Parameters[].[Name,Value]' --output json \
    | python3 -c '
import json, pathlib, sys

folder = pathlib.Path(sys.argv[1])
values = {name.rsplit("/", 1)[1]: value.strip() for name, value in json.load(sys.stdin)}
firebase = values.pop("FIREBASE_SERVICE_ACCOUNT_JSON", None)

needed = ["DATABASE_URL", "JWT_SECRET_KEY", "CORS_ORIGINS", "PUBLIC_APP_URL"]
missing = [name for name in needed if not values.get(name)]
if missing:
    sys.exit("Missing in Parameter Store: " + ", ".join(missing))
several_lines = [name for name, value in values.items() if "\n" in value]
if several_lines:
    sys.exit("These parameters must be one line: " + ", ".join(several_lines))

secrets = folder / "secrets"
secrets.mkdir()
if firebase:
    (secrets / "firebase.json").write_text(firebase)
    values["PUSH_PROVIDER"] = "fcm"
    values["FIREBASE_CREDENTIALS_PATH"] = "/run/app-secrets/firebase.json"

(folder / "app.env").write_text("".join(f"{k}={v}\n" for k, v in sorted(values.items())))

# The app talks to PostgreSQL with asyncpg; pg_dump needs the same address in its own form.
url = values["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://", 1)
url = url.replace("?ssl=", "?sslmode=").replace("&ssl=", "&sslmode=")
(folder / "backup.env").write_text(f"BACKUP_DATABASE_URL={url}\n")
print(f"{len(values)} settings read:", ", ".join(sorted(values)))
' "$RELEASE_DIR"
  # The app runs as user 10001 and must be able to read the Firebase file, and nobody else.
  chmod 700 "$RELEASE_DIR/secrets"
  chown -R 10001:10001 "$RELEASE_DIR/secrets" 2>/dev/null || true
}

log "$MODE $TAG on $ENVIRONMENT (running now: ${PREVIOUS:-nothing})"
mkdir "$RELEASE_DIR"
cp "$SOURCE_DIR/docker-compose.server.yml" "$RELEASE_DIR/"
write_settings
cat > "$RELEASE_DIR/compose.env" <<EOF
IMAGE=$IMAGE
RELEASE=$TAG
APP_ENV=$ENVIRONMENT
API_DOMAIN=$API_DOMAIN
BACKUP_DIR=$FS_HOME/backups
HEALTH_PATH=$([ "$MODE" = rollback ] && echo live || echo ready)
HTTP_PORT=${HTTP_PORT:-80}
HTTPS_PORT=${HTTPS_PORT:-443}
EOF
[ -z "${POSTGRES_CLIENT_IMAGE:-}" ] || echo "POSTGRES_CLIENT_IMAGE=$POSTGRES_CLIENT_IMAGE" >> "$RELEASE_DIR/compose.env"

log "Downloading the image"
download() {
  aws ecr get-login-password --region "$AWS_REGION" \
    | docker login --username AWS --password-stdin "${IMAGE%%/*}" > /dev/null \
    && compose "$RELEASE_DIR" pull --quiet api worker
}
download || { record "failed: download"; fail "The image could not be downloaded. Nothing was changed."; }
# Caddy comes from Docker Hub. A newer version is welcome, but must not stop a deployment.
compose "$RELEASE_DIR" pull --quiet caddy || log "Docker Hub does not answer. The Caddy on this server stays."

if [ "$MODE" = deploy ]; then
  log "Backing up the database"
  compose "$RELEASE_DIR" run --rm --no-deps backup || { record "failed: backup"; fail "The backup failed. Nothing was changed."; }
  log "Backup: $FS_HOME/backups/$TAG.dump ($(stat -c %s "$FS_HOME/backups/$TAG.dump") bytes)"

  log "Running the migrations"
  compose "$RELEASE_DIR" run --rm --no-deps migrate || { record "failed: migration"; fail "The migration failed and was not applied. The previous version is still running."; }
fi

log "Starting the new containers"
if ! start "$RELEASE_DIR"; then
  log "The new version did not become healthy. Its last log lines:"
  compose "$RELEASE_DIR" logs --no-log-prefix --tail 40 api worker || true
  if [ -z "$PREVIOUS" ] || [ ! -d "$FS_HOME/releases/$PREVIOUS" ]; then
    record "failed: not healthy, no previous release"
    fail "There is no previous release to return to."
  fi
  log "Returning to $PREVIOUS"
  sed -i 's/^HEALTH_PATH=.*/HEALTH_PATH=live/' "$FS_HOME/releases/$PREVIOUS/compose.env"
  if start "$FS_HOME/releases/$PREVIOUS"; then
    record "failed: not healthy, returned to $PREVIOUS"
    fail "$TAG was not installed. The previous version is running again."
  fi
  record "failed: not healthy, previous release did not start either"
  fail "The previous version was not healthy after $WAIT_SECONDS seconds either. The API is probably DOWN: see README.md, 'The API is down'."
fi

running="$(docker inspect --format '{{.Config.Image}}' field-service-api)"
[ "$running" = "$IMAGE" ] || fail "The API runs $running, not $IMAGE"

echo "$RELEASE" > "$FS_HOME/state/current"
[ -z "$PREVIOUS" ] || echo "$PREVIOUS" > "$FS_HOME/state/previous"
record "ok"

# Keep the newest releases, and always the running and the previous one.
ls -1 "$FS_HOME/releases" | sort -r | tail -n +$((KEEP_RELEASES + 1)) | while read -r old; do
  [ "$old" = "$RELEASE" ] || [ "$old" = "$PREVIOUS" ] && continue
  old_image="$(sed -n 's/^IMAGE=//p' "$FS_HOME/releases/$old/compose.env" 2>/dev/null || true)"
  rm -rf "${FS_HOME:?}/releases/${old:?}"
  # Fails, harmlessly, when a release that is kept uses the same image.
  if [ -n "$old_image" ] && ! grep -qsxF "IMAGE=$old_image" "$FS_HOME"/releases/*/compose.env; then
    docker image rm "$old_image" > /dev/null 2>&1 || true
  fi
done
ls -1t "$FS_HOME/backups" | tail -n +$((KEEP_BACKUPS + 1)) | while read -r old; do
  rm -f "${FS_HOME:?}/backups/${old:?}"
done

log "OK: $TAG is running"
