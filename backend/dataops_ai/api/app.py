"""FastAPI application factory."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from dataops_ai import __version__
from dataops_ai.api import health
from dataops_ai.api.auth.router import router as auth_router
from dataops_ai.api.auth.throttle import MAX_FAILURES_PER_IP, LoginThrottle
from dataops_ai.api.config import Settings, get_settings
from dataops_ai.api.errors import register_exception_handlers
from dataops_ai.api.middleware import CatchAllMiddleware, RequestIdMiddleware
from dataops_ai.api.ratelimit import RateLimitMiddleware
from dataops_ai.api.routers import incidents as incidents_router
from dataops_ai.api.routers import investigations as investigations_router
from dataops_ai.api.routers import metrics as metrics_router
from dataops_ai.api.routers import pipelines as pipelines_router
from dataops_ai.api.routers import recovery as recovery_router
from dataops_ai.api.routers import simulation as simulation_router
from dataops_ai.api.scheduler import maybe_start_scheduler
from dataops_ai.data_plane.db import make_engine, make_session_factory


def _start_intelligence_runtime(settings: Settings, session_factory):
    """Start the worker pool only when INTELLIGENCE_ENABLED; never otherwise.

    The runtime module ships with the AI plane's execution layer; until it exists the API
    still serves reads and reports the plane as unable to run.
    """
    if not settings.intelligence_enabled:
        return None
    try:
        from dataops_ai.intelligence_plane.investigation.runtime import IntelligenceRuntime
    except ImportError:
        return None
    runtime = IntelligenceRuntime(session_factory, settings)
    runtime.reconcile()  # startup orphan reconciliation
    runtime.start()
    return runtime


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Only SCHEDULER_MODE=local starts an in-process scheduler (single owner, ADR 0007).
        app.state.scheduler = maybe_start_scheduler(
            settings,
            make_engine(settings.database_url_direct or settings.database_url),
            app.state.session_factory,
        )
        app.state.intel_runtime = _start_intelligence_runtime(settings, app.state.session_factory)
        try:
            yield
        finally:
            if app.state.intel_runtime is not None:
                app.state.intel_runtime.stop()
            if app.state.scheduler is not None:
                app.state.scheduler.shutdown(wait=False)

    app = FastAPI(
        lifespan=lifespan,
        title="DataOps AI",
        version=__version__,
        docs_url=None if settings.app_env == "prod" else "/docs",
        openapi_url=None if settings.app_env == "prod" else "/openapi.json",
        redoc_url=None,
    )
    engine = make_engine(settings.database_url)  # lazy: does not connect yet
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = make_session_factory(engine)
    app.state.throttle = LoginThrottle()
    app.state.ip_throttle = LoginThrottle(max_failures=MAX_FAILURES_PER_IP)

    # Added innermost -> outermost.
    app.add_middleware(CatchAllMiddleware)
    app.add_middleware(  # inside CORS, so a 429 is readable by the browser
        RateLimitMiddleware,
        per_minute=settings.rate_limit_per_minute,
        auth_per_minute=settings.auth_rate_limit_per_minute,
        trusted_header=settings.client_ip_header,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-DataOps-CSRF"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )
    app.add_middleware(RequestIdMiddleware)

    register_exception_handlers(app)
    app.include_router(health.router)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(pipelines_router.router, prefix="/api/v1")
    app.include_router(metrics_router.router, prefix="/api/v1")
    app.include_router(incidents_router.router, prefix="/api/v1")
    app.include_router(investigations_router.router, prefix="/api/v1")
    app.include_router(recovery_router.router, prefix="/api/v1")
    app.include_router(simulation_router.router, prefix="/api/v1")
    return app
