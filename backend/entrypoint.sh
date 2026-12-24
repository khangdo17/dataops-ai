#!/bin/sh
# Container entrypoint: migrate -> bootstrap -> single-process uvicorn.
# --workers 1 is a hard MVP constraint (docs/SYSTEM_DESIGN.md section 14).
set -eu
# Migrations use the unpooled URL when one is given (session-level features need it).
DATABASE_URL="${DATABASE_URL_DIRECT:-$DATABASE_URL}" alembic upgrade head
python -m dataops_ai.cli bootstrap-admin
python -m dataops_ai.cli registry seed
# Opt-in: indexing with the offline embedder would replace any paid vectors already stored.
if [ "${KB_INDEX_ON_START:-false}" = "true" ]; then
  python -m dataops_ai.cli kb index --offline
fi
exec uvicorn dataops_ai.api.app:create_app --factory --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
