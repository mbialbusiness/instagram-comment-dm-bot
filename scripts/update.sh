#!/bin/sh
# Update to a released version: ./scripts/update.sh v0.9.1
# Backs up first. Keeps .env, campaigns.yaml and data. Nothing ever updates by itself.
set -eu
cd "$(dirname "$0")/.."
[ $# -eq 1 ] || { echo "Usage: $0 <version tag, for example v0.9.1>"; exit 1; }
git fetch --tags
git rev-parse --verify -q "$1^{commit}" >/dev/null || { echo "Unknown version: $1"; exit 1; }
backup=$(./scripts/backup.sh)
echo "Backup: $backup"
git checkout --quiet "$1"
if docker compose up -d --build --wait bot; then
    docker compose up -d
    echo "Updated to $1. To undo: ./scripts/rollback.sh $backup"
else
    echo "The new version did not start. Rolling back."
    exec ./scripts/rollback.sh "$backup"
fi
