#!/bin/sh
# Copy the database and your settings to backups/<time>/. The copy holds personal data and secrets.
set -eu
cd "$(dirname "$0")/.."
umask 077
dir="backups/$(date -u +%Y%m%d-%H%M%S)"
mkdir -p "$dir"
cp .env campaigns.yaml "$dir/"
git rev-parse HEAD > "$dir/commit"
# SQLite's backup API gives a consistent copy while the bot is running.
docker compose run --rm --no-deps -T bot python -c "
import os, sqlite3, sys
if not os.path.exists('data/bot.db'):
    sys.exit(0)
src, dst = sqlite3.connect('data/bot.db'), sqlite3.connect('/tmp/copy.db')
src.backup(dst); dst.close()
sys.stdout.buffer.write(open('/tmp/copy.db', 'rb').read())
" > "$dir/bot.db"
echo "$dir"
