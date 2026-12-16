"""Memory budgets are tight and host-aware (operator 2026-12-16: nothing
unbounded, a hunting agent stays far below 1 GB, a box is a share of the host)."""
from suijin.server.box import engine
from suijin.server.platform.lib import memory_guard


def test_the_agent_ceiling_is_far_below_a_gigabyte():
    assert memory_guard.limit_for("agent") <= 500
    # the measured floor: interpreter + the whole agent stack imports at ~53 MB
    assert memory_guard.limit_for("agent") >= 100


def test_role_limits_are_bounded_and_ordered():
    agent = memory_guard.limit_for("agent")
    coordinator = memory_guard.limit_for("coordinator")
    web = memory_guard.limit_for("web")
    assert 0 < agent < coordinator <= web <= 1024


def test_the_env_override_still_wins(monkeypatch):
    monkeypatch.setenv("SUIJIN_MEMORY_LIMIT_MB", "999")
    assert memory_guard.limit_for("agent") == 999


def test_evaluate_keeps_its_verdicts():
    assert memory_guard.evaluate(100, 200) == "ok"
    assert memory_guard.evaluate(170, 200) == "warn"
    assert memory_guard.evaluate(200, 200) == "kill"
    assert memory_guard.evaluate(10_000, 0) == "ok"  # no limit configured


def test_box_memory_is_a_host_share_bounded():
    mib = engine.box_memory_mib()
    assert 2048 <= mib <= 8192
