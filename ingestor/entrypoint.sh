#!/bin/sh
set -eu

echo "[ingestor] Running PostgreSQL migrations..."
python -m ingestor.migrate

echo "[ingestor] Starting isolated ingestor API (NO LLM access, PAPER ONLY)..."
exec gunicorn --bind "${INGESTOR_HOST:-0.0.0.0}:${INGESTOR_PORT:-8001}" --workers 2 --threads 4 "ingestor.app:create_app()"
