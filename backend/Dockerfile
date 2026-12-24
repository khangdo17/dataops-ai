FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app

RUN useradd --system --uid 10001 --no-create-home app

# Build context is the repository root: the knowledge base lives outside backend/.
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY backend/alembic.ini backend/entrypoint.sh ./
COPY backend/dataops_ai ./dataops_ai
COPY knowledge ./knowledge
COPY docs/REPOSITORY_ANALYSIS.md ./docs/
COPY docs/adr/0002-metadata-integration.md ./docs/adr/
# Byte-compile now: the filesystem is ephemeral, so a wake-up would otherwise recompile.
RUN uv sync --frozen --no-dev && python -m compileall -q dataops_ai && chmod +x entrypoint.sh && chown -R app /app

USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
  CMD python -c "import os,sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT', '8000'), timeout=2).status == 200 else 1)"
ENTRYPOINT ["./entrypoint.sh"]
