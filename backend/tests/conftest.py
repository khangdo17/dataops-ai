import os

import pytest

TEST_JWT_SECRET = "t3st-only-Zk9qLw2VxR7mPb4Nc8Ye1HdGf6UsA0Tj"  # not a real credential
STRONG_PASSWORD = "correct-horse-battery-staple-42"  # test-only


@pytest.fixture
def jwt_secret() -> str:
    return TEST_JWT_SECRET


@pytest.fixture(scope="session", autouse=True)
def _refuse_evidence_database():
    """Fail the whole session if DATABASE_URL points at a database with live-evaluation evidence."""
    url = os.environ.get("DATABASE_URL")
    if not url:
        return
    from sqlalchemy import create_engine
    from sqlalchemy.exc import SQLAlchemyError

    from tests._dbguard import evidence_present

    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            reason = evidence_present(conn)
    except SQLAlchemyError:
        reason = None  # unreachable database: the DB tests report that themselves
    finally:
        engine.dispose()
    if reason:
        pytest.exit(
            f"REFUSING to run tests: DATABASE_URL points at a database with evaluation evidence "
            f"({reason}). Use a separate database, e.g. dataops_test "
            f"(docs/LOCAL_DEVELOPMENT.md).",
            returncode=4,
        )
