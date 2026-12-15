import pytest

from pipewright.util.errors import RetryError
from pipewright.util.retrying import ExponentialBackoff, Retrying


class FakeTime:
    """A clock that only moves when the code under test sleeps."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def flaky(failures):
    calls = []

    def fn():
        calls.append(len(calls) + 1)
        if len(calls) <= failures:
            raise ConnectionError(f"failure {len(calls)}")
        return "ok"

    return fn, calls


def test_retries_until_success_with_exponential_backoff():
    time = FakeTime()
    fn, calls = flaky(2)
    policy = Retrying(max_attempts=5, backoff=ExponentialBackoff(0.5, multiplier=3), sleep=time.sleep, clock=time.clock)
    assert policy.call(fn) == "ok"
    assert calls == [1, 2, 3]
    assert time.sleeps == [0.5, 1.5]


def test_gives_up_with_retry_error_chained_to_last_exception():
    time = FakeTime()
    fn, calls = flaky(10)
    with pytest.raises(RetryError, match=r"gave up after 3 attempt\(s\).*failure 3") as info:
        Retrying(max_attempts=3, backoff=1, sleep=time.sleep, clock=time.clock).call(fn)
    assert isinstance(info.value.__cause__, ConnectionError)
    assert time.sleeps == [1.0, 1.0]
