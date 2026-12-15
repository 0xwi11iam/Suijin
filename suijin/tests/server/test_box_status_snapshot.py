"""box_status.snapshot() regressions (field 2026-12-07).

The error-surfacing fix read ``_state["error"]`` on every snapshot, but the key only
came into existence after a failed refresh — so the FIRST snapshot of a fresh server
process raised KeyError, and the spawn request that triggered it answered 500 after
the swarm was already up. One test per truth, so they stay fixed:

* fresh state snapshots cleanly (loading, no error) — no KeyError
* a failed refresh surfaces the error; the next good refresh clears it
"""

from __future__ import annotations

import pytest

from suijin.server.web import box_status

# the fresh-state fixture swaps the module attribute for a no-op; tests that exercise
# the real refresh cycle call this captured original
_REAL_REFRESH = box_status._refresh


def _fresh_state() -> dict:
    return {"at": 0.0, "data": None, "refreshing": False, "freshness_at": 0.0, "fresh": None, "error": ""}


@pytest.fixture()
def fresh(monkeypatch):
    """Point the module at virgin state and keep the background thread out of tests."""
    state = _fresh_state()
    monkeypatch.setattr(box_status, "_state", state)
    monkeypatch.setattr(box_status, "_refresh", lambda: None)
    return state


def test_snapshot_on_fresh_state_is_loading_without_error(fresh):
    board = box_status.snapshot()
    assert board["loading"] is True
    assert board["stale"] is True
    assert "error" not in board


def test_failed_refresh_surfaces_error_and_good_refresh_clears_it(fresh, monkeypatch):
    # the real _refresh, with the engine probe stubbed: one bad collect, then a good one
    calls = {"n": 0}

    def flaky_collect() -> dict:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("engine daemon unreachable")
        return {"engine": "docker", "boxes": []}

    monkeypatch.setattr(box_status, "_collect", flaky_collect)

    _REAL_REFRESH()
    board = box_status.snapshot()
    assert board["error"] == "RuntimeError: engine daemon unreachable"

    _REAL_REFRESH()
    board = box_status.snapshot()
    # with real data on the board the failure is gone entirely — not even an empty error field
    assert "error" not in board
    assert board["loading"] is False
    assert board["engine"] == "docker"


# ── the boxed agent carries its swarm id (operator 2026-12-15) ─────────────────────────────


def test_a_boxed_agent_is_told_which_swarm_it_belongs_to():
    """The agent's own `--swarm` flag is what scopes its mesh mail and journal rows; the
    sandbox spec must pass the spawning swarm through, not leave it at "default"."""
    from suijin.server.box import hypervisor

    spec = hypervisor.sandbox_spec("suijin-sbx-sw-1-agent-1", "host.docker.internal:5000", "agent-1", "sw-1")
    assert spec["args"][spec["args"].index("--swarm") + 1] == "sw-1"
    assert spec["env"]["SUIJIN_ENGAGEMENT"] == "sw-1"
