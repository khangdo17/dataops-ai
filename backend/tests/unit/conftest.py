import pytest

_ENV = (
    "APP_ENV",
    "DATABASE_URL",
    "JWT_SECRET",
    "ACCESS_TOKEN_TTL_SECONDS",
    "REFRESH_TOKEN_TTL_DAYS",
    "COOKIE_SECURE",
    "CORS_ALLOWED_ORIGINS",
    "BOOTSTRAP_ADMIN_EMAIL",
    "BOOTSTRAP_ADMIN_PASSWORD",
)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Unit tests must not depend on the developer's/CI's environment."""
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
