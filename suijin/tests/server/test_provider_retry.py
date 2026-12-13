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


def test_the_operator_cadence_bands_2026_12_13():
    """Operator 2026-12-13: 5s for attempts 1-3, 10s for 4-10, 30s from 11 on; the stop
    count is 100. ONE function and ONE constant — the surfaces import them, no inline
    magic numbers."""
    from suijin.server.providers.lib import operator_retry_cap, operator_retry_delay

    assert [operator_retry_delay(n) for n in (1, 2, 3)] == [5.0, 5.0, 5.0]
    assert [operator_retry_delay(n) for n in (4, 7, 10)] == [10.0, 10.0, 10.0]
    assert operator_retry_delay(11) == 30.0 and operator_retry_delay(50) == 30.0 and operator_retry_delay(99) == 30.0
    assert operator_retry_cap == 100


def test_an_unmatched_error_stops_after_three_attempts(sleep_log):
    """UNKNOWN (operator 2026-12-13): retry 3 attempts, then stop. The old worker code
    stopped at once on anything unmatched; the chat side retried forever."""
    calls = {"n": 0}

    def mystery(messages, cfg, on_delta=None):
        calls["n"] += 1
        raise ValueError("Error: total nonsense from nowhere")

    with pytest.raises(ValueError):
        worker_loop._generate_with_retry(mystery, [], {}, None)
    assert calls["n"] == 3 and sleep_log == [5.0, 5.0]


def test_the_worker_cap_stops_at_100_attempts(sleep_log):
    """The bounded cadence replaces keep-asking-forever: attempt 100 is the last, and
    the bands travel the waits (5s×3, 10s×7, 30s from 11)."""
    attempts = {"n": 0}

    def always_down(messages, cfg, on_delta=None):
        attempts["n"] += 1
        raise TimeoutError("provider down")

    with pytest.raises(TimeoutError):
        worker_loop._generate_with_retry(always_down, [], {}, None)
    assert attempts["n"] == 100
    assert len(sleep_log) == 99
    assert sleep_log[0] == 5.0 and sleep_log[3] == 10.0 and sleep_log[10] == 30.0 and sleep_log[-1] == 30.0
