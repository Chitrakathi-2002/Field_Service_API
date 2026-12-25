#!/usr/bin/env bash
# Run deploy.sh on the EC2 server through AWS Systems Manager, and wait for the result.
# Used by .github/workflows/deploy.yml. The server needs no open SSH port and no SSH key.
#
# Settings: ENVIRONMENT, IMAGE, MODE, API_DOMAIN, AWS_REGION, EC2_INSTANCE_ID
set -euo pipefail
: "${ENVIRONMENT:?}" "${IMAGE:?}" "${MODE:?}" "${API_DOMAIN:?}" "${AWS_REGION:?}" "${EC2_INSTANCE_ID:?}"
[[ "$API_DOMAIN" =~ ^[A-Za-z0-9.-]+$ ]] || { echo "API_DOMAIN must be a host name, without https://" >&2; exit 1; }
cd "$(dirname "$0")"

RUN_SECONDS=1200    # the longest a deployment may take on the server

# The two files travel inside the command, so the server needs no access to the repository.
bundle="$(tar -cz deploy.sh docker-compose.server.yml | base64 -w0)"
parameters="$(jq -n --arg bundle "$bundle" --arg seconds "$RUN_SECONDS" \
  --arg settings "ENVIRONMENT='$ENVIRONMENT' IMAGE='$IMAGE' MODE='$MODE' API_DOMAIN='$API_DOMAIN' AWS_REGION='$AWS_REGION'" '
  {
    executionTimeout: [$seconds],
    commands: [
      "set -eu",
      "dir=$(mktemp -d)",
      "trap \"rm -rf $dir\" EXIT",
      "echo \($bundle) | base64 -d | tar -xz -C $dir",
      "\($settings) bash $dir/deploy.sh 2>&1"
    ]
  }')"

command_id="$(aws ssm send-command --region "$AWS_REGION" --instance-ids "$EC2_INSTANCE_ID" \
  --document-name AWS-RunShellScript --comment "$MODE ${IMAGE##*:} on $ENVIRONMENT" \
  --timeout-seconds 120 --parameters "$parameters" --query Command.CommandId --output text)"
echo "Sent to the server. Systems Manager command: $command_id"

status=Pending
for ((waited = 0; waited < RUN_SECONDS + 180; waited += 10)); do
  sleep 10
  status="$(aws ssm get-command-invocation --region "$AWS_REGION" --command-id "$command_id" \
    --instance-id "$EC2_INSTANCE_ID" --query Status --output text 2>/dev/null || echo Pending)"
  case "$status" in
    Pending | InProgress | Delayed) ;;
    *) break ;;
  esac
done

echo "----- output of the server"
aws ssm get-command-invocation --region "$AWS_REGION" --command-id "$command_id" \
  --instance-id "$EC2_INSTANCE_ID" --query StandardOutputContent --output text || true
echo "-----"
if [ "$status" != Success ]; then
  echo "::error::The $MODE on $ENVIRONMENT ended with status $status. The server's output is above."
  exit 1
fi
