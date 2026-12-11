"""Field review 2026-12-06 — swarm coordinator + worker-loop fixes.

The review found the coordinator's core loop broken three ways: inline
agents never heartbeated (the 15s health timeout requeued LIVE intents →
double execution); the claim UPDATE ignored its rowcount (two agents
raced one intent, the loser's complete_intent clobbered the winner's);
and one check_same_thread=False connection was shared across the bus
listener, the health loop and every inline agent, with the resulting
ProgrammingErrors swallowed per call site. The worker loop stranded
agents on a bare "404" anywhere in a note and its ask-budget note never
matched the prefix agent._after_pass tests.
"""

import os
import sqlite3
import threading

import pytest

from suijin.server.swarm.coordinator import SwarmCoordinator, _LockedDB
from suijin.server.swarm.worker_loop import is_permanent_failure


SCHEMA = """
CREATE TABLE agents (id TEXT PRIMARY KEY, swarm TEXT, kind TEXT, current_intent TEXT,
                     status TEXT, last_heartbeat REAL);
CREATE TABLE intents (id TEXT PRIMARY KEY, text TEXT, engagement TEXT, parent_fact TEXT,
                      state TEXT, swarm TEXT, created_at REAL, agent_id TEXT, claimed_at REAL);
"""


@pytest.fixture()
def coord(tmp_path):
    """A coordinator shell with a real temp db — no bus, no pool, no threads."""
    c = SwarmCoordinator.__new__(SwarmCoordinator)
    db = sqlite3.connect(str(tmp_path / "swarm.db"), timeout=10, check_same_thread=False)
    db.executescript(SCHEMA)
    db.execute("INSERT INTO agents (id, swarm, kind) VALUES ('a1', 'swarm-1', 'engagement')")
    db.execute("INSERT INTO agents (id, swarm, kind) VALUES ('a2', 'swarm-1', 'engagement')")
    db.execute(
        "INSERT INTO intents (id, text, engagement, state, swarm, created_at) "
        "VALUES ('in_1', 'probe the login', 'swarm-1', 'open', 'swarm-1', 1.0)"
    )
    db.commit()
    c._db = _LockedDB(db)
    c._agents = {}
    c._running = True
    c._last_work_ts = 0.0
    c._heartbeat_timeout = 15.0
    yield c
    c._db.close()


class TestClaimRace:
    def test_second_claimer_gets_nothing(self, coord):
        """Only the UPDATE that moved the row owns the claim — the loser
        of the race returns None instead of executing the same intent."""
        first = coord.claim_next_intent("a1")
        assert first is not None and first["id"] == "in_1"
        second = coord.claim_next_intent("a2")
        assert second is None

    def test_requeued_intent_is_claimable_again(self, coord):
        """A requeued (state back to 'open') intent claims cleanly — the
        rowcount guard never locks the queue."""
        first = coord.claim_next_intent("a1")
        coord._db.execute("UPDATE intents SET state = 'open', agent_id = NULL WHERE id = ?", (first["id"],))
        coord._db.commit()
        again = coord.claim_next_intent("a2")
        assert again is not None and again["id"] == "in_1"


class TestLockedDB:
    def test_concurrent_threads_share_one_connection(self, tmp_path):
        """The exact hazard the per-call-site suppress used to swallow:
        many threads, one connection, every statement lands."""
        db = sqlite3.connect(str(tmp_path / "shared.db"), timeout=10, check_same_thread=False)
        db.execute("CREATE TABLE t (n INTEGER)")
        db.commit()
        locked = _LockedDB(db)
        errors = []

        def hammer(worker):
            try:
                for i in range(50):
                    locked.execute("INSERT INTO t (n) VALUES (?)", (worker * 100 + i,))
                    locked.commit()
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        threads = [threading.Thread(target=hammer, args=(w,)) for w in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []
        assert locked.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 400

    def test_inline_agent_heartbeats_while_working(self, coord, monkeypatch):
        """_run_inline_agent's loop only wrote last_hb at REGISTER time —
        the health loop's 15s timeout declared live agents dead and
        requeued their running intents. The REAL loop must heartbeat
        while a (long) execute_intent is in flight."""
        import time as _time

        import suijin.server.swarm.worker_loop as worker_loop_mod

        monkeypatch.setattr(type(coord), "INLINE_HB_S", 0.05)

        beats = []
        monkeypatch.setattr(coord, "heartbeat", lambda aid: beats.append(aid))

        started = threading.Event()
        release = threading.Event()

        def fake_execute(identity, intent):
            started.set()
            release.wait(5)  # the "long model call" — no claims, no loop exits
            return {"state": "done"}

        # _run_inline_agent imports execute_intent from worker_loop INSIDE its
        # loop — patch it there, where the lookup actually lands
        monkeypatch.setattr(worker_loop_mod, "execute_intent", fake_execute)
        # register the inline agent in BOTH places, as the spawn_agents handler does
        coord._db.execute(
            "INSERT INTO agents (id, swarm, kind) VALUES ('inline-1', 'swarm-1', 'engagement')"
        )
        coord._db.commit()
        coord._agents["inline-1"] = {"identity": "inline-1", "last_hb": 0.0, "intent": None}
        worker = threading.Thread(target=coord._run_inline_agent, args=("inline-1", "swarm-1"), daemon=True)
        worker.start()
        assert started.wait(2), "execute_intent never ran"
        _time.sleep(0.3)  # several heartbeat intervals must elapse MID-intent
        release.set()
        worker.join(timeout=5)
        assert len(beats) >= 2, f"no heartbeats during the long intent (beats={beats})"


class TestPermanentFailure:
    def test_provider_errors_still_strand(self):
        assert is_permanent_failure("provider error: Error code: 404 - model not found")
        assert is_permanent_failure("404 Not Found from the provider")
        assert is_permanent_failure("unknown model 'glm-9'")
        assert is_permanent_failure("invalid api key")

    def test_target_shaped_urls_do_not_strand(self):
        """THE fix: a bare \b404\b matched inside paths and ids — a worker
        whose note merely quoted a target-shaped URL stranded itself as
        'waiting for the operator'."""
        assert not is_permanent_failure("GET /users/404/test returned the login page")
        assert not is_permanent_failure("scanned ranges 14040-14049, nothing open")
        assert not is_permanent_failure("ticket ref 404034 closed as duplicate")
        assert not is_permanent_failure("/api/v2/401callback registered")

    def test_asked_operator_note_matches_the_waiting_prefix(self):
        """The ask-budget note must start with the exact prefix agent.
        _after_pass tests — 'asked operator twice — …' never landed the
        waiting state."""
        from pathlib import Path

        src = Path(
            os.path.join(os.path.dirname(__file__), "..", "..", "server", "swarm", "worker_loop.py")
        ).read_text(encoding="utf-8")
        assert 'note": f"asked operator:' in src


class TestPidLiveness:
    def test_dead_and_foreign_pids_refuse(self):
        import subprocess
        import sys
        import time as _time

        from suijin.server.swarm.lifecycle import _pid_is_suijin_agent

        assert _pid_is_suijin_agent(os.getpid()) is False  # pytest, not an agent
        # a pid we KNOW is gone: start a process, kill it, wait for exit
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.kill()
        gone.wait(timeout=5)
        _time.sleep(0.1)
        assert _pid_is_suijin_agent(gone.pid) is False

    def test_a_live_suijin_agent_is_recognized(self):
        import subprocess
        import sys
        import time as _time

        from suijin.server.swarm.lifecycle import _pid_is_suijin_agent

        proc = subprocess.Popen(
            [sys.executable, "-u", "-m", "suijin.server.swarm.agent",
             "--coordinator", "127.0.0.1:1", "--identity", "probe"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
        )
        try:
            deadline = _time.time() + 5
            ok = False
            while _time.time() < deadline:
                ok = _pid_is_suijin_agent(proc.pid)
                if ok:
                    break
                _time.sleep(0.1)
            assert ok, "a live agent process was not recognized by its own guard"
        finally:
            proc.kill()
            proc.wait(timeout=5)

    def test_stop_only_signals_suijin_agents(self):
        """stop's SIGTERM sweep is guarded — the guard function exists and
        the sweep calls it (a pid file alone used to be licence to kill)."""
        from pathlib import Path

        src = Path(
            os.path.join(os.path.dirname(__file__), "..", "..", "server", "swarm", "lifecycle.py")
        ).read_text(encoding="utf-8")
        assert "_pid_is_suijin_agent(pid)" in src
        assert 'bc.publish("/cmd/graceful_stop"' in src  # the topic agents actually subscribe
