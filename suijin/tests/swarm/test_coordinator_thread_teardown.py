"""A stopped coordinator stops every thread it started.

Memory audit (2026-12-16, operator: "nothing unbounded"): the bus listener,
the mesh bridge and the health loop are daemon threads, and SwarmCoordinator
.stop() did not stop any of them — each coordinator a test (or a server
restart) started kept its loop state, sockets and buffers alive forever; a
full suite run peaked at 257 live threads. stop() now ends all three; this
test pins it so a future helper thread cannot silently reintroduce the leak.
"""

from __future__ import annotations

import threading
import time

from suijin.server.swarm import registry
from suijin.server.swarm.coordinator import SwarmCoordinator

#: the helper threads start() launches (daemon loops that outlived stop())
_HELPERS = {"bus-listener", "mesh-bridge", "swarm-health"}


def test_stop_ends_every_thread_the_coordinator_started(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "suijin.server.swarm.coordinator.swarm_db_path",
        lambda: tmp_path / "swarm.db",
    )
    monkeypatch.setenv(registry._ROOT_ENV, str(tmp_path / "Targets"))
    # identity, not names: leftovers from earlier tests must not confuse this
    before = set(threading.enumerate())

    coord = SwarmCoordinator()
    coord.start()
    deadline = time.time() + 5
    while time.time() < deadline and {t.name for t in set(threading.enumerate()) - before} & _HELPERS != _HELPERS:
        time.sleep(0.02)
    mine = set(threading.enumerate()) - before
    assert {t.name for t in mine} >= _HELPERS, "the coordinator did not start its helper threads"

    coord.stop()
    deadline = time.time() + 5
    while time.time() < deadline and (mine & set(threading.enumerate())):
        time.sleep(0.02)
    survived = {t.name for t in mine & set(threading.enumerate())}
    assert not survived, f"threads outlived stop(): {sorted(survived)}"
