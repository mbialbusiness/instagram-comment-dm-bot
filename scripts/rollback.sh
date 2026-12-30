#!/bin/sh
# Go back to the version and database saved in a backup folder.
# Messages handled after that backup are forgotten, including STOP requests, so use it soon after an update.
set -eu
cd "$(dirname "$0")/.."
[ $# -eq 1 ] && [ -f "$1/commit" ] || { echo "Usage: $0 backups/<time>"; exit 1; }
docker compose stop bot
git checkout --quiet "$(cat "$1/commit")"
if [ -s "$1/bot.db" ]; then
    # Keep STOP requests received since the backup.
    docker compose run --rm --no-deps -T -v "$(pwd)/$1:/restore:ro" --user root --cap-add DAC_OVERRIDE --cap-add CHOWN --cap-add FOWNER bot python -c "
import os, shutil, sqlite3
stops = []
if os.path.exists('data/bot.db'):
    cur = sqlite3.connect('data/bot.db')
    stops = cur.execute('SELECT user_id, opted_out_at, updated_at FROM users WHERE opted_out_at IS NOT NULL').fetchall()
    cur.close()
for name in ('data/bot.db-wal', 'data/bot.db-shm'):
    if os.path.exists(name):
        os.remove(name)
shutil.copy('/restore/bot.db', 'data/bot.db')
os.chown('data/bot.db', 10001, 10001)
db = sqlite3.connect('data/bot.db')
db.executemany('INSERT INTO users (user_id, opted_out_at, updated_at) VALUES (?, ?, ?) '
               'ON CONFLICT (user_id) DO UPDATE SET opted_out_at = excluded.opted_out_at', stops)
db.commit(); db.close()
"
fi
docker compose up -d --build
echo "Rolled back to $(git describe --tags --always)."
