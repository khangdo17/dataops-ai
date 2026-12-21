from dataops_ai.data_plane.sanitize import sanitize_json, sanitize_text


def test_redaction_patterns():
    for raw in (
        "failed Authorization: Bearer abc.def.ghi",
        "api_key=abc123 failed",
        "postgresql://svc:notasecret@db.invalid/x",
        "token: " + "eyJhbGciOi" + ".eyJzdWIiOiIx" + ".c2lnbmF0dXJl",  # synthetic, built at runtime
        "AKIA" + "ABCDEFGHIJKLMNOP",  # synthetic, built at runtime
    ):
        out = sanitize_text(raw)
        assert "[REDACTED]" in out
        assert not any(s in out for s in ("abc123", "notasecret", "c2lnbmF0dXJl", "AKIAABC"))


def test_truncation_none_and_stack_reduction():
    assert sanitize_text(None) is None
    assert len(sanitize_text("y" * 10_000)) == 2000
    assert len(sanitize_text("z" * 500, 200)) == 200
    trace = (
        'Traceback (most recent call last):\n  File "/home/u/a.py", line 1\n'
        '  File "/b.py", line 2\nValueError: boom'
    )
    out = sanitize_text(trace)
    assert "/home/u" not in out and "ValueError: boom" in out


def test_sanitize_json_walks_nested_strings():
    out = sanitize_json([{"error": "password=hunter2", "n": 3}])
    assert out == [{"error": "password=[REDACTED]", "n": 3}]
