#!/bin/sh
# Railway start script (used by railway.json and Procfile).
# Prerequisites run sequentially; only thumbnail generation runs in background.
set -e

python scripts/sync_images_volume.py
python scripts/init_postgres.py
python scripts/generate_thumbnails.py &

# AI calls can take up to 300 s, so the worker timeout must stay above that.
exec gunicorn --bind "0.0.0.0:${PORT:-8000}" --workers 2 --threads 4 --timeout 600 wsgi:app