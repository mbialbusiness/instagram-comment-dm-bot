#!/bin/sh
# First installation: creates your settings files and folders. Safe to run again.
set -eu
cd "$(dirname "$0")/.."
umask 077
[ -f .env ] || cp .env.example .env
[ -f campaigns.yaml ] || cp campaigns.example.yaml campaigns.yaml
mkdir -p data logs backups
# The bot runs as user 10001 inside the container and must be able to read its settings.
if [ "$(id -u)" = 0 ]; then SUDO=""; else SUDO=sudo; fi
$SUDO chown -R 10001 data logs
$SUDO chgrp 10001 .env campaigns.yaml
chmod 640 .env campaigns.yaml
echo "Now edit .env and campaigns.yaml, then run: docker compose up -d --build"
