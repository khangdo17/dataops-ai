import pytest

TEST_JWT_SECRET = "t3st-only-Zk9qLw2VxR7mPb4Nc8Ye1HdGf6UsA0Tj"  # not a real credential
STRONG_PASSWORD = "correct-horse-battery-staple-42"  # test-only


@pytest.fixture
def jwt_secret() -> str:
    return TEST_JWT_SECRET
