"""KEEP ASKING UNTIL IT WORKS (operator 2026-12-06): provider failures retry on the
operator's cadence — 5s between the first three attempts, 10s after, forever — with the
attempt number travelling to the error card; a caller may bound the wait (naming)."""
from __future__ import annotations

import pytest

from suijin.server.swarm import worker_loop


@pytest.fixture()
def sleep_log(monkeypatch):
    calls: list[float] = []
    monkeypatch.setattr(worker_loop.time, "sleep", lambda s: calls.append(s))
    return calls


def test_retries_on_the_operator_cadence_then_succeeds(sleep_log):
    calls = {"n": 0}

    def flaky(messages, cfg, on_delta=None):
        calls["n"] += 1
        if calls["n"] < 4:
            raise TimeoutError("provider timed out")
        return "answer"

    assert worker_loop._generate_with_retry(flaky, [], {}, None) == "answer"
    assert sleep_log == [5.0, 5.0, 5.0]  # 5s × first three, then success


def test_after_three_attempts_the_gap_is_ten_seconds(sleep_log):
    calls = {"n": 0}

    def flaky(messages, cfg, on_delta=None):
        calls["n"] += 1
        if calls["n"] < 6:
            raise TimeoutError("502 bad gateway")
        return "late answer"

    assert worker_loop._generate_with_retry(flaky, [], {}, None) == "late answer"
    assert sleep_log == [5.0, 5.0, 5.0, 10.0, 10.0]


def test_a_caller_may_bound_the_wait(sleep_log):
    def always_down(messages, cfg, on_delta=None):
        raise TimeoutError("provider down")

    with pytest.raises(TimeoutError):
        worker_loop._generate_with_retry(always_down, [], {}, None, max_attempts=4)
    assert sleep_log == [5.0, 5.0, 5.0]  # the naming call gives up after 4 tries (~25s)
