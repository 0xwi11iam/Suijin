"""A structured watchdog can be stopped.

Memory audit (2026-12-16): _watchdog looped `while True` forever - one live
thread per structured swarm, never ended, even after the swarm was gone.
It now runs until its stop event is set; stop_structured_watchdog(slug)
sets it. This test pins both the exit and the registry bookkeeping.
"""

from __future__ import annotations

import threading
import time

from suijin.server.swarm import structured


def test_stop_ends_the_watchdog_and_clears_its_registry(tmp_path, monkeypatch):
    monkeypatch.setattr(structured, "_root", lambda: tmp_path)
    monkeypatch.setattr(structured, "_steer", lambda *a, **k: True)
    topology = {"leader": "leader-1", "supervisors": {"recon": ["sup-1"]}}
    thread = threading.Thread(target=structured._watchdog, args=("qa-slug", 1, topology), daemon=True)
    thread.start()
    deadline = time.time() + 5
    while time.time() < deadline and "qa-slug" not in structured._WATCHDOGS:
        time.sleep(0.01)

    assert structured.stop_structured_watchdog("qa-slug") is True
    thread.join(timeout=5)
    assert not thread.is_alive(), "the watchdog kept looping after its stop event was set"
    assert "qa-slug" not in structured._WATCHDOGS
    assert structured.stop_structured_watchdog("qa-slug") is False  # already stopped: honest no
