#!/usr/bin/env bash
# Rehearse a deployment with the real deploy.sh, on any machine with Docker. CI runs it on every
# pull request, so a mistake in the image, the migrations or the deploy files is found there.
#   rehearsal.sh <local image name>
#
# It uses a throwaway database, a throwaway registry and invented secrets. AWS is replaced by a
# small stand-in for the two "aws" commands that deploy.sh uses. Nothing outside is contacted.
#
# Checks: 1. a first deployment works, also from outside through Caddy, and its first administrator can sign in
#         2. a broken version is refused and the running one comes back
#         3. a rollback works when the database is ahead of the image
#         4. the restore command of README.md brings lost data back
set -euo pipefail
BUILT_IMAGE="${1:?usage: rehearsal.sh <local image>}"
HERE="$(cd "$(dirname "$0")" && pwd)"
WORK="$(mktemp -d)"
export FS_HOME="$WORK/server" WAIT_SECONDS=90 HTTP_PORT=18080 HTTPS_PORT=18443
export ENVIRONMENT=staging AWS_REGION=local API_DOMAIN=http://localhost
# Not newer client tools than needed: the database below is version 16.
export POSTGRES_CLIENT_IMAGE=postgres:16.16-alpine3.24
REGISTRY=localhost:15000
# How containers reach a port that is published on this machine.
if [ "$(docker info --format '{{.OperatingSystem}}')" = "Docker Desktop" ]; then
  HOST_ADDRESS=host.docker.internal
else
  HOST_ADDRESS="$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')"
fi

cleanup() {
  status=$?
  [ "$status" = 0 ] || docker logs --tail 40 field-service-api 2>&1 || true
  docker rm -f field-service-api field-service-worker field-service-caddy fs-rehearsal-db fs-rehearsal-registry > /dev/null 2>&1 || true
  docker network rm field-service_app > /dev/null 2>&1 || true
  docker volume rm field-service_caddy_data field-service_caddy_config > /dev/null 2>&1 || true
  docker logout "$REGISTRY" > /dev/null 2>&1 || true
  rm -rf "$WORK" 2> /dev/null || true
}
if docker ps -a --format '{{.Names}}' | grep -qxE 'field-service-(api|worker|caddy)'; then
  echo "Containers named field-service-* exist on this machine. Stop that stack first." >&2
  exit 1
fi
trap cleanup EXIT

step() { printf '\n=== %s\n' "$*"; }
expect() { [ "$2" = "$3" ] || { echo "FAIL $1: expected '$3', got '$2'"; exit 1; }; echo "ok    $1"; }
state() { sed 's/^[^-]*-//' "$FS_HOME/state/$1"; }
revision() { docker exec fs-rehearsal-db psql -U postgres -d app -tAc 'select version_num from alembic_version'; }

step "Throwaway database, registry and stand-in for AWS"
DB_PASSWORD="$(openssl rand -hex 12)"
docker run -d --name fs-rehearsal-db -e POSTGRES_PASSWORD="$DB_PASSWORD" -e POSTGRES_DB=app \
  -p 15432:5432 postgres:16.16-alpine3.24 > /dev/null
docker run -d --name fs-rehearsal-registry -p 15000:5000 registry:2 > /dev/null
mkdir "$WORK/bin"
export REHEARSAL_PARAMETERS="$WORK/parameters.json"
jq -n --arg db "postgresql+asyncpg://postgres:$DB_PASSWORD@$HOST_ADDRESS:15432/app" --arg jwt "$(openssl rand -hex 32)" \
  '[["DATABASE_URL", $db], ["JWT_SECRET_KEY", $jwt], ["CORS_ORIGINS", "https://app.example.com"],
    ["PUBLIC_APP_URL", "https://app.example.com"], ["SMTP_PASSWORD", "a$b #c"]]
   | map(["/field-service/staging/" + .[0], .[1]])' > "$REHEARSAL_PARAMETERS"
cat > "$WORK/bin/aws" <<'EOF'
#!/bin/sh
case "$1 $2" in
  "ssm get-parameters-by-path") cat "$REHEARSAL_PARAMETERS" ;;
  "ecr get-login-password") echo rehearsal ;;
  *) echo "unexpected: aws $*" >&2; exit 1 ;;
esac
EOF
chmod +x "$WORK/bin/aws"
export PATH="$WORK/bin:$PATH"

step "Three versions: good, broken (the API cannot start), and older (does not know the last migration)"
printf 'FROM %s\nUSER root\nRUN rm /app/app/api/v1/router.py\nUSER app\n' "$BUILT_IMAGE" \
  | docker build -q -t "$REGISTRY/api:broken" - > /dev/null
printf 'FROM %s\nUSER root\nRUN cd /app/alembic/versions && rm "$(ls 0*.py | sort | tail -1)"\nUSER app\n' "$BUILT_IMAGE" \
  | docker build -q -t "$REGISTRY/api:older" - > /dev/null
docker tag "$BUILT_IMAGE" "$REGISTRY/api:good"
for tag in good broken older; do
  docker push -q "$REGISTRY/api:$tag" > /dev/null
  docker image rm "$REGISTRY/api:$tag" > /dev/null      # so that deploy.sh must download it
done
until docker exec fs-rehearsal-db pg_isready -q -h 127.0.0.1 -U postgres -d app; do sleep 1; done

step "1. First deployment"
IMAGE="$REGISTRY/api:good" MODE=deploy bash "$HERE/deploy.sh"
expect "the new version is recorded" "$(state current)" good
expect "a backup was made" "$(ls "$FS_HOME/backups")" good.dump
expect "the API does not run as root" "$(docker exec field-service-api id -u)" 10001
expect "a password with special characters arrives unchanged" \
  "$(docker exec field-service-api printenv SMTP_PASSWORD)" 'a$b #c'
bash "$HERE/verify.sh" "http://localhost:$HTTP_PORT" staging
newest="$(revision)"
# The first administrator of a new environment: created once, able to sign in.
password="Aa1!$(openssl rand -hex 8)"
create_admin() {
  printf '%s\n' "First Admin" admin@example.com 9000000000 "$password" \
    | docker exec -i field-service-api python -m scripts.create_admin > /dev/null 2>&1
}
create_admin && result=created || result=refused
expect "the first administrator can be created" "$result" created
expect "the first administrator can sign in" "$(curl -s -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' \
  -d "{\"email\":\"admin@example.com\",\"password\":\"$password\"}" "http://localhost:$HTTP_PORT/api/v1/auth/login")" 200
create_admin && result=created || result=refused
expect "a second one is refused" "$result" refused

step "2. A broken version must be refused"
if IMAGE="$REGISTRY/api:broken" MODE=deploy bash "$HERE/deploy.sh"; then
  echo "FAIL  the broken version was accepted"
  exit 1
fi
expect "it was refused for the right reason" \
  "$(tail -n 1 "$FS_HOME/state/history.log" | cut -d' ' -f2- | sed 's/ [^ ]*-good$//')" \
  "deploy broken failed: not healthy, returned to"
expect "the good version is still recorded" "$(state current)" good
expect "the good version runs again" "$(docker inspect --format '{{.Config.Image}}' field-service-api)" "$REGISTRY/api:good"
bash "$HERE/verify.sh" "http://localhost:$HTTP_PORT" staging rollback

step "A version that does not exist changes nothing"
if IMAGE="$REGISTRY/api:missing" MODE=deploy bash "$HERE/deploy.sh"; then
  echo "FAIL  a missing version was accepted"
  exit 1
fi
expect "the reason is recorded" "$(tail -n 1 "$FS_HOME/state/history.log" | cut -d' ' -f2-)" "deploy missing failed: download"
expect "the good version still runs" "$(docker inspect --format '{{.State.Running}} {{.Config.Image}}' field-service-api)" "true $REGISTRY/api:good"

step "3. Rollback to a version that is older than the database"
IMAGE="$REGISTRY/api:older" MODE=rollback bash "$HERE/deploy.sh"
expect "the older version is recorded" "$(state current)" older
expect "the database was not changed" "$(revision)" "$newest"
bash "$HERE/verify.sh" "http://localhost:$HTTP_PORT" staging rollback

step "4. Lost data comes back from the backup, with the command of README.md"
people() { docker exec fs-rehearsal-db psql -U postgres -d app -tAc 'select count(*) from users'; }
docker stop field-service-api field-service-worker > /dev/null
docker exec fs-rehearsal-db psql -q -U postgres -d app -c 'truncate users cascade'
expect "the data is lost" "$(people)" 0
command="$(sed -n '/^docker compose .*--entrypoint sh backup/,/pg_restore/p' "$HERE/README.md")"
(cd "$FS_HOME/releases/$(cat "$FS_HOME/state/current")" && eval "${command/<file>/broken}")   # made in step 2
expect "the data is back" "$(people)" 1

step "The rehearsal passed"
cat "$FS_HOME/state/history.log"
