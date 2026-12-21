from dataops_ai.api.auth.throttle import LoginThrottle


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_blocks_after_five_failures_and_expires():
    clock = Clock()
    th = LoginThrottle(clock=clock)
    key = th.key("A@x.co ", "1.1.1.1")
    for _ in range(4):
        th.record_failure(key)
        assert th.retry_after(key) == 0
    th.record_failure(key)
    assert 0 < th.retry_after(key) <= 900
    clock.t += 899
    assert th.retry_after(key) > 0
    clock.t += 2
    assert th.retry_after(key) == 0


def test_key_is_case_insensitive_and_ip_scoped():
    th = LoginThrottle()
    assert th.key("A@x.co", "1.1.1.1") == th.key("a@X.co", "1.1.1.1")
    assert th.key("a@x.co", "1.1.1.1") != th.key("a@x.co", "2.2.2.2")


def test_reset_clears():
    th = LoginThrottle()
    key = th.key("a@x.co", None)
    for _ in range(5):
        th.record_failure(key)
    assert th.retry_after(key) > 0
    th.reset(key)
    assert th.retry_after(key) == 0
