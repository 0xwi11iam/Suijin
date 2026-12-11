"""Creating a session must never answer a deliberate new submission with an old one.

Operator 2026-12-05: typing the same hunt twice must never reopen an old one. The
duplicate-create window only absorbs the frontend's double-fire for a CHAT (no journal
written yet); an engagement with content is a real conversation and a new create gets
its own name.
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
    monkeypatch.setattr(console_api, "_runtime", lambda: {"providerId": "test", "model": "leader"})
    monkeypatch.setattr(console_api, "_recent_sessions", {})
    monkeypatch.setattr(console_api, "_inflight_hunts", set())
    monkeypatch.setattr(console_api, "_deleted_sessions", set())
    monkeypatch.setattr(console_api, "_deleted_at", {})
    monkeypatch.setattr(console_api, "_hunt_identity", lambda *a, **k: (True, ""))
    fake = types.ModuleType("suijin.server.platform.lib.engagement_index")
    fake.rebuild = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "suijin.server.platform.lib.engagement_index", fake)


def test_an_echo_of_the_same_chat_create_returns_the_same_session(isolated_console):
    """The double-fire this window exists for: two chat creates back to back — one session."""
    first = console_api.sessions_create({"title": "google", "kind": "chat"})["session"]
    second = console_api.sessions_create({"title": "google", "kind": "chat"})["session"]
    assert first["id"] == second["id"]


def test_a_deliberate_resubmission_gets_its_own_engagement(isolated_console):
    """Operator 2026-12-05: typing the same hunt twice must never reopen an old one."""
    first = console_api.sessions_create({"title": "google", "kind": "engagement"})["session"]
    second = console_api.sessions_create({"title": "google", "kind": "engagement"})["session"]
    assert first["id"] != second["id"]
    assert second["id"].startswith("google")
