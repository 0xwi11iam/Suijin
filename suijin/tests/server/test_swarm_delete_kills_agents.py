"""ops_swarm_delete regressions (field 2026-12-07).

The delete published /cmd/stop fire-and-forget and then removed the roster rows —
the identities that name the agent pid files. An agent mid-turn can miss the bus
message, and once its row is gone nothing can ever find the process again: two host
agents outlived their deleted swarm, still running against a coordinator that no
longer knew them. The kill path is the lifecycle's per-identity pid files (the
roster has no pid column — the earlier "pid column" guard silently never fired on
a real install). One test: deleting a swarm kills the processes its roster names.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import time

import pytest

from suijin.server.swarm import lifecycle, registry
from suijin.server.web import console_api, ops_api


def test_swarm_delete_kills_the_processes_its_roster_names(tmp_path, monkeypatch):
    rt = tmp_path / "rt"
    (rt / "swarm").mkdir(parents=True)
    db_path = rt / "swarm" / "swarm.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE agents (id TEXT, identity TEXT, swarm TEXT, status TEXT)")
    conn.execute("CREATE TABLE intents (id TEXT, swarm TEXT)")

    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        # give the interpreter a moment to be a real, killable process
        deadline = time.time() + 5
        while sleeper.poll() is not None and time.time() < deadline:
            time.sleep(0.05)
        assert sleeper.poll() is None, "sleeper died before the test could delete it"

        identity = "agent-0001-host"
        conn.execute("INSERT INTO agents (id, identity, swarm, status) VALUES (?, ?, 'swarm-x', 'active')", (identity, identity))
        conn.execute("INSERT INTO intents (id, swarm) VALUES ('i-1', 'swarm-x')")
        conn.commit()
        conn.close()

        # the spawn's pid ledger — the ONLY place a killer can find the process
        monkeypatch.setattr(lifecycle, "PID_DIR", tmp_path)
        lifecycle.agent_pid_file(identity).write_text(str(sleeper.pid))

        published: list[str] = []
        monkeypatch.setattr(ops_api, "_publish", lambda topic, payload: published.append(topic) or True)
        monkeypatch.setattr(ops_api, "_rt", lambda: rt)
        # the audit lives in the registry folder; the copy must happen BEFORE that
        # folder is removed — every delete used to answer audit_preserved:null
        swarm_folder = tmp_path / "registry" / "swarm-x"
        swarm_folder.mkdir(parents=True)
        (swarm_folder / "audit.jsonl").write_text('{"seq": 1}\n')
        monkeypatch.setattr(ops_api, "_swarm_audit_dir", lambda swarm_id: swarm_folder)
        monkeypatch.setattr(registry, "delete", lambda swarm_id: True)
        # the chat folders leave through the one battle-tested path
        closed: list[str] = []
        monkeypatch.setattr(console_api, "session_close", lambda session_id, _via_swarm_delete=False: closed.append(session_id) or {"ok": True})

        result = ops_api.ops_swarm_delete("swarm-x")

        assert result["ok"] is True
        assert "/cmd/stop" in published
        # the process is dead — not "stop was published" but dead
        sleeper.wait(timeout=5)
        assert sleeper.returncode is not None
        # the roster rows went with it
        after = sqlite3.connect(str(db_path))
        assert after.execute("SELECT COUNT(*) FROM agents").fetchone()[0] == 0
        assert after.execute("SELECT COUNT(*) FROM intents").fetchone()[0] == 0
        after.close()
        # ZERO-DELAY (operator 2026-12-08): the response answers before the background
        # sweep lands — poll for its completion instead of asserting synchronously
        deadline = time.time() + 5
        kept = rt / "audit" / "swarm-x.audit.jsonl"
        while time.time() < deadline and not (kept.is_file() and len(closed) == 2):
            time.sleep(0.1)
        assert kept.is_file() and kept.read_text() == '{"seq": 1}\n'
        # the zero-delay response honestly says "in progress" — the FILE is the truth
        assert result["audit_preserved"] == "in progress"
        assert sorted(closed) == ["leader-swarm-x", "swarm-x"]
    finally:
        if sleeper.poll() is None:  # the test must never leave a sleeper behind on failure
            sleeper.kill()
            sleeper.wait(timeout=5)


def test_swarm_delete_purges_even_without_pid_files(tmp_path, monkeypatch):
    """A missing pid file skips the kill, not the purge (the console_api rule)."""
    rt = tmp_path / "rt"
    (rt / "swarm").mkdir(parents=True)
    db_path = rt / "swarm" / "swarm.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE agents (id TEXT, identity TEXT, swarm TEXT, status TEXT)")
    conn.execute("INSERT INTO agents (id, identity, swarm, status) VALUES ('agent-0001-host', 'agent-0001-host', 'swarm-y', 'active')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(lifecycle, "PID_DIR", tmp_path)  # no pid file written for it
    monkeypatch.setattr(ops_api, "_publish", lambda topic, payload: True)
    monkeypatch.setattr(ops_api, "_rt", lambda: rt)
    monkeypatch.setattr(ops_api, "_swarm_audit_dir", lambda swarm_id: None)
    monkeypatch.setattr(registry, "delete", lambda swarm_id: True)
    monkeypatch.setattr(console_api, "session_close", lambda session_id, _via_swarm_delete=False: {"ok": True})

    result = ops_api.ops_swarm_delete("swarm-y")
    assert result["ok"] is True
    after = sqlite3.connect(str(db_path))
    assert after.execute("SELECT COUNT(*) FROM agents").fetchone()[0] == 0
    after.close()
