#!/usr/bin/env bash
# Prepare a new EC2 server once. For Amazon Linux 2023 (x86_64 or arm64), which already has the
# AWS command line and the Systems Manager agent. Run as root, in a Session Manager session:
#   sudo bash bootstrap-server.sh
# Safe to run again.
set -euo pipefail
COMPOSE_VERSION=v5.8.1

[ "$(id -u)" = 0 ] || { echo "Run this with sudo"; exit 1; }
. /etc/os-release
[ "$ID:$VERSION_ID" = "amzn:2023" ] || { echo "This script is for Amazon Linux 2023, not $PRETTY_NAME"; exit 1; }

echo "== Docker"
dnf install -y docker jq
systemctl enable --now docker

echo "== Docker Compose $COMPOSE_VERSION"
if [ "$(docker compose version --short 2>/dev/null || true)" != "${COMPOSE_VERSION#v}" ]; then
  file="docker-compose-linux-$(uname -m)"
  url="https://github.com/docker/compose/releases/download/$COMPOSE_VERSION/$file"
  dir="$(mktemp -d)"
  trap 'rm -rf "$dir"' EXIT
  curl -fsSL -o "$dir/$file" "$url"
  curl -fsSL -o "$dir/$file.sha256" "$url.sha256"
  (cd "$dir" && sha256sum --check --status "$file.sha256") || { echo "The download is damaged"; exit 1; }
  install -D -m 755 "$dir/$file" /usr/local/lib/docker/cli-plugins/docker-compose
fi

echo "== Folder for the releases (root only: it holds the settings of the app)"
install -d -m 700 /opt/field-service

echo "== Check"
docker version --format 'Docker {{.Server.Version}}'
docker compose version
aws --version
systemctl is-active amazon-ssm-agent
aws sts get-caller-identity --query Arn --output text \
  || { echo "This server has no IAM role. Attach the instance profile, then run this again."; exit 1; }
echo "The server is ready."
