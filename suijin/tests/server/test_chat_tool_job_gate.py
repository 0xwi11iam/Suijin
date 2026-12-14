"""The chat tool job gate: fast tools answer synchronously, slow tools become jobs.

Rule 6/9e (overnight wave 2): the gate's synchronous branch was dead —
``Thread.join(timeout)`` returns None unconditionally, so ``if runner.join(10.0)``
never fired and EVERY gated tool became a job, fast or slow. These tests pin both
sides: a fast fake gets its answer back as the return value (no job, no store
entry, no tool.job record), a slow fake still trips the gate and journals its
result through the job path (the twin assertions live in
test_console_chat_mode.py against the same store).
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
import types

import pytest

from suijin.server.agent.lib import event_log as event_log_module
from suijin.server.mesh import bus as bus_module
from suijin.server.web import console_api


@pytest.fixture()
def isolated_console(tmp_path, monkeypatch):
    """A console whose workspace is a temp dir: no bus, no provider, no hunt, no index rebuild."""
    ws = tmp_path / ".suijin"
    (ws / "swarm").mkdir(parents=True)
    (ws / "engagements").mkdir()
    db = sqlite3.connect(str(ws / "swarm" / "swarm.db"))
    db.execute(
        "CREATE TABLE agents (id TEXT PRIMARY KEY, swarm TEXT, status TEXT, current_intent TEXT, last_heartbeat REAL)"
    )
    db.execute(
        "CREATE TABLE intents (id TEXT PRIMARY KEY, text TEXT, title TEXT, state TEXT, created_at REAL, swarm TEXT, updated_at REAL, engagement TEXT, agent_id TEXT)"
    )
    db.execute(
        "CREATE TABLE findings_v2 (id TEXT PRIMARY KEY, program TEXT, engagement TEXT, target TEXT, title TEXT, severity TEXT)"
    )
    db.commit()
    db.close()

    monkeypatch.setattr(console_api, "_ws", lambda: ws)
    monkeypatch.setattr(console_api, "_hunt_identity", lambda *a, **k: (True, ""))
    monkeypatch.setattr(console_api, "_bus", lambda: None)
    monkeypatch.setattr(console_api, "_bus_addr_direct", lambda: None)
    monkeypatch.setattr(console_api, "_runtime", lambda: {"providerId": "test", "model": "leader"})
    monkeypatch.setattr(bus_module, "discover_bus", lambda: None)
    monkeypatch.setattr(event_log_module, "_EVENT_BUS", False)
    monkeypatch.setattr(console_api, "_chat_running", set())
    monkeypatch.setattr(console_api, "_chat_streamed", {})
    for key in (
        "_chat_cancel",
        "_chat_queue",
        "_chat_catalog_cache",
        "_rings",
        "_seqs",
        "_event_offsets",
        "_recent_sessions",
    ):
        monkeypatch.setattr(console_api, key, {})
    monkeypatch.setattr(console_api, "_inflight_hunts", set())
    monkeypatch.setattr(console_api, "_deleted_sessions", set())
    monkeypatch.setattr(console_api, "_deleted_at", {})
    fake_index = types.ModuleType("suijin.server.platform.lib.engagement_index")
    fake_index.rebuild = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "suijin.server.platform.lib.engagement_index", fake_index)
    monkeypatch.setattr(console_api, "_publish", lambda topic, payload: True)
    yield ws


def _chat(title="job gate chat"):
    created = console_api.sessions_create({"title": title, "kind": "chat"})["session"]
    assert created["kind"] == "chat"
    return created["id"]


def _record_kinds(slug):
    path = console_api._eng_dir(slug) / "events.jsonl"
    if not path.exists():
        return []  # nothing wrote the journal at all — the sync path's proof
    return [json.loads(line)["kind"] for line in path.read_text().splitlines() if line.strip()]


def test_a_fast_gated_tool_answers_synchronously(isolated_console, monkeypatch):
    """THE SYNC PATH (the promise the old comment made): a gated tool that finishes
    inside the gate returns its text as the tool answer — no job message, no
    _CHAT_JOBS entry, no tool.job record, no second tool.result journal line (the
    turn loop records the returned answer itself in chat_operator.run_turn)."""
    from suijin.modules.tools.lib import dispatch

    monkeypatch.setattr(dispatch, "route_tool", lambda name, args, config=None: "fast tool output")
    monkeypatch.setattr(console_api, "_CHAT_JOBS", {})
    monkeypatch.setattr(console_api, "_CHAT_JOB_GATE_S", 0.05)
    slug = _chat()
    reply = console_api._chat_tool(slug, "nmap_scan", {"target": "example.com"})
    assert reply == "fast tool output", f"a fast tool must answer synchronously, got: {reply!r}"
    assert console_api._CHAT_JOBS == {}, "a synchronously answered tool must never enter the jobs store"
    kinds = _record_kinds(slug)
    assert "tool.job" not in kinds, f"an answered tool must not record a job — kinds: {kinds}"
    assert "tool.result" not in kinds, (
        "_chat_tool must not journal the result itself on the sync path — run_turn owns that record"
    )


def test_a_slow_gated_tool_becomes_a_job_and_journals_its_result(isolated_console, monkeypatch):
    """THE GATE REALLY GATES: a tool still running at the gate deadline answers the
    job message at once, and its finished result lands BOTH in the journal
    (tool.result) and the _CHAT_JOBS store — never lost in silence."""
    from suijin.modules.tools.lib import dispatch

    def _slow(name, args, config=None):
        time.sleep(0.3)
        return "slow tool output"

    monkeypatch.setattr(dispatch, "route_tool", _slow)
    monkeypatch.setattr(console_api, "_CHAT_JOBS", {})
    monkeypatch.setattr(console_api, "_CHAT_JOB_GATE_S", 0.05)
    slug = _chat()
    reply = console_api._chat_tool(slug, "nmap_scan", {"target": "example.com"})
    assert reply.startswith("Tool has become a job")
    # Wait on the JOURNAL LINE, not the store entry: the background thread
    # writes the store first and the journal second, and the journal flushes
    # in 50ms batches (EventLog.append) — waiting on the store then reading
    # the file raced the flush (3/30 runs red, 2026-12-14).
    deadline = time.time() + 3
    while time.time() < deadline and "tool.result" not in _record_kinds(slug):
        time.sleep(0.01)
    kinds = _record_kinds(slug)
    assert "tool.job" in kinds, f"the gate must record the job at once — kinds: {kinds}"
    assert "tool.result" in kinds, f"the finished job never journaled its result — kinds: {kinds}"
    stored = [job for job in console_api._CHAT_JOBS.values() if job["name"] == "nmap_scan"]
    assert stored and stored[0]["state"] == "done" and stored[0]["text"] == "slow tool output", (
        "the finished job never reached the _CHAT_JOBS store the jobs command reads"
    )
