#!/bin/sh
set -eu

cd /app/api
alembic upgrade head

exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port 8102 \
  --workers 1 \
  --proxy-headers \
  --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-127.0.0.1}"
