import pytest
from pydantic import ValidationError

from dataops_ai.api.config import Settings

GOOD = "t3st-only-Zk9qLw2VxR7mPb4Nc8Ye1HdGf6UsA0Tj"
DB = "postgresql+psycopg://u:p@localhost/db"


@pytest.mark.parametrize("env", ["test", "prod"])
@pytest.mark.parametrize(
    "secret",
    [
        None,
        "",
        "short",
        "a" * 40,
        "please-change-me-please-change-me-0000",
        "x" * 10 + "placeholder" * 3,
    ],
)
def test_weak_or_placeholder_secret_refused_outside_dev(env, secret):
    with pytest.raises(ValidationError) as exc:
        Settings(app_env=env, database_url=DB, jwt_secret=secret)
    if secret:
        assert secret not in str(exc.value)


def test_strong_secret_accepted_outside_dev():
    s = Settings(
        app_env="prod",
        database_url=DB,
        jwt_secret=GOOD,
        cookie_secure=True,
        cors_allowed_origins="https://app.example.test",
    )
    assert s.jwt_secret == GOOD


def test_dev_generates_ephemeral_secret_and_default_db():
    s1, s2 = Settings(app_env="dev"), Settings(app_env="dev")
    assert s1.jwt_secret and s1.jwt_secret != s2.jwt_secret
    assert s1.database_url


def test_database_url_required_outside_dev():
    with pytest.raises(ValidationError):
        Settings(app_env="prod", jwt_secret=GOOD)


def test_cors_wildcard_refused_and_list_parsed():
    with pytest.raises(ValidationError):
        Settings(app_env="dev", cors_allowed_origins="*")
    s = Settings(app_env="dev", cors_allowed_origins="http://a.test, http://b.test")
    assert s.cors_origins == ["http://a.test", "http://b.test"]


def test_defaults_match_contract():
    s = Settings(app_env="dev")
    assert s.access_token_ttl_seconds == 900 and s.refresh_token_ttl_days == 7
    assert s.cookie_secure is False


def test_prod_requires_secure_cookie_and_https_origins():
    import pytest

    base = dict(
        app_env="prod",
        database_url="postgresql+psycopg://u:p@h/d",
        jwt_secret="Zk9qLw2VxR7mPb4Nc8Ye1HdGf6UsA0TjQ3",
    )
    with pytest.raises(ValueError, match="COOKIE_SECURE"):
        Settings(**base, cookie_secure=False, cors_allowed_origins="https://a.test")
    with pytest.raises(ValueError, match="https"):
        Settings(**base, cookie_secure=True, cors_allowed_origins="http://a.test")
    ok = Settings(**base, cookie_secure=True, cors_allowed_origins="https://a.test")
    assert ok.cors_origins == ["https://a.test"]


def test_http_connector_requires_explicit_upstream_allowance():
    with pytest.raises(ValueError, match="ALLOW_UPSTREAM_ACCESS"):
        Settings(app_env="dev", connector_mode="http")
    ok = Settings(app_env="dev", connector_mode="http", allow_upstream_access=True)
    assert ok.connector_mode == "http"


def test_collection_guards_default_to_safe_values():
    s = Settings(app_env="dev")
    assert (s.collection_enabled, s.connector_mode, s.allow_upstream_access) == (
        False,
        "fixture",
        False,
    )
