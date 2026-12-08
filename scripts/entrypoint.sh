#!/bin/sh
# Helm pre-upgrade migration Job sets RunMigrations=true. Tables and AGE are created on first app start (docs/HOSTING.md).
if [ "${RunMigrations:-}" = "true" ]; then
  exit 0
fi
exec python -m uvicorn app.main:app --host 0.0.0.0 --port 8080 --proxy-headers  # trusted proxies: FORWARDED_ALLOW_IPS (Dockerfile)