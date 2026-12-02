"""Creating a session must never answer a deliberate new submission with an old one.

Operator bug, 2026-12-01: a Google engagement existed; typing "google" to start a new one
opened the old engagement instead. The 60-second duplicate-create window (which exists only
to absorb the frontend's re-fired create on poll ticks) was matching real conversations.
The window now breaks only its own echo: the same name, no events on disk, within ten seconds.
"""

from __future__ import annotations

import sqlite3
import sys
import types

import pytest

from suijin.server.web import console_api


@pytest.fixture()
def isolated_console(tmp_path, monkeypatch):
    ws = tmp_path / ".suijin"
    (ws / "swarm").mkdir(parents=True)
    (ws / "engagements").mkdir()
    db = sqlite3.connect(str(ws / "swarm" / "swarm.db"))
    db.execute("CREATE TABLE agents (id TEXT PRIMARY KEY, swarm TEXT, status TEXT, current_intent TEXT, last_heartbeat REAL)")
    db.execute("CREATE TABLE intents (id TEXT PRIMARY KEY, text TEXT, title TEXT, state TEXT, created_at REAL, swarm TEXT, updated_at REAL, engagement TEXT, agent_id TEXT)")
    db.execute("CREATE TABLE findings_v2 (id TEXT PRIMARY KEY, program TEXT, engagement TEXT, target TEXT, title TEXT, severity TEXT)")
    db.commit()
    db.close()

    monkeypatch.setattr(console_api, "_ws", lambda: ws)
    monkeypatch.setattr(console_api, "_bus", lambda: None)
    monkeypatch.setattr(console_api, "_bus_addr_direct", lambda: None)
    monkeypatch.setattr(console_api, "_runtime", lambda: {"providerId": "test", "model": "leader"})
    monkeypatch.setattr(console_api, "_recent_sessions", {})
    monkeypatch.setattr(console_api, "_inflight_hunts", set())
    monkeypatch.setattr(console_api, "_deleted_sessions", set())
    monkeypatch.setattr(console_api, "_deleted_at", {})
    for key in ("_rings", "_seqs", "_event_offsets"):
        monkeypatch.setattr(console_api, key, {})
    spawns: list[str] = []
    from suijin.server.swarm import lifecycle as _lifecycle

    monkeypatch.setattr(_lifecycle, "run_swarm_hunt", lambda mission, **kw: spawns.append(mission) or 0)
    fake_index = types.ModuleType("suijin.server.platform.lib.engagement_index")
    fake_index.rebuild = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "suijin.server.platform.lib.engagement_index", fake_index)
    return ws, spawns


def test_an_echo_of_the_same_empty_create_returns_the_same_session(isolated_console):
    """The double-fire this window exists for: two creates back to back, nothing written
    between them — one session, not two folders."""
    first = console_api.sessions_create({"title": "google", "kind": "engagement"})["session"]
    second = console_api.sessions_create({"title": "google", "kind": "engagement"})["session"]
    assert first["id"] == second["id"]


def test_a_conversation_with_content_is_never_reopened_by_a_new_submission(isolated_console):
    """The operator's bug: an existing Google engagement with a journal, then a new
    submission of the same words — a NEW session, never the old one."""
    first = console_api.sessions_create({"title": "google", "kind": "engagement"})["session"]
    events = console_api._eng_dir(first["id"]) / "events.jsonl"
    events.write_text('{"kind": "assistant.message", "message": "an old hunt"}\n')
    second = console_api.sessions_create({"title": "google", "kind": "engagement"})["session"]
    assert second["id"] != first["id"]
    assert second["id"].startswith("google")
