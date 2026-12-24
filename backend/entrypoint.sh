#!/bin/sh
# Container entrypoint: migrate -> bootstrap -> single-process uvicorn.
# --workers 1 --no-proxy-headers is a hard MVP constraint (docs/SYSTEM_DESIGN.md section 14).
set -eu
python -m dataops_ai.prestart   # migrate, bootstrap, seed, optional KB index
exec uvicorn dataops_ai.api.app:create_app --factory --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
