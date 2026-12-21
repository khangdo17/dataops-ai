#!/bin/sh
# Container entrypoint: migrate -> optional bootstrap admin -> single-process uvicorn.
# --workers 1 is a hard MVP constraint (docs/SYSTEM_DESIGN.md section 14).
set -eu
alembic upgrade head
python -m dataops_ai.cli bootstrap-admin
python -m dataops_ai.cli registry seed
exec uvicorn dataops_ai.api.app:create_app --factory --host 0.0.0.0 --port 8000 --workers 1
