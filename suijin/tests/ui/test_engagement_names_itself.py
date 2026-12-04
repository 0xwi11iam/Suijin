"""A hunt names and files itself before any agent exists.

Operator 2026-12-04: "immutable hunt" must become `Immutable BBP #3` — program, mode tag and the
next free number — with the folder under the program. The model may refine the name later; it is
never the reason a session is unnamed.
"""

from __future__ import annotations

import sqlite3
import sys
import types

import pytest

from suijin.server.web import console_api


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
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
    for key in ("_recent_sessions", "_rings", "_seqs", "_event_offsets"):
        monkeypatch.setattr(console_api, key, {} if key != "_recent_sessions" else {})
    monkeypatch.setattr(console_api, "_inflight_hunts", set())
    monkeypatch.setattr(console_api, "_deleted_sessions", set())
    monkeypatch.setattr(console_api, "_deleted_at", {})
    fake = types.ModuleType("suijin.server.platform.lib.engagement_index")
    fake.rebuild = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "suijin.server.platform.lib.engagement_index", fake)
    return ws


def test_a_bare_program_word_names_the_hunt_and_files_it(isolated):
    first = console_api.sessions_create({"title": "immutable hunt", "kind": "engagement", "mode": "bbp"})["session"]
    assert first["title"] == "Immutable BBP #1"
    meta = console_api._session_engagement_meta(first["id"])
    assert meta["mode"] == "bbp"

    second = console_api.sessions_create({"title": "immutable hunt", "kind": "engagement", "mode": "bbp"})["session"]
    assert second["title"] == "Immutable BBP #2"

    vdp = console_api.sessions_create({"title": "immutable hunt", "kind": "engagement", "mode": "vdp"})["session"]
    assert vdp["title"] == "Immutable VDP #1"


def test_no_program_means_general_with_a_capital_g(isolated):
    made = console_api.sessions_create({"title": "check the thing", "kind": "engagement", "mode": "vdp"})["session"]
    assert made["title"].endswith("#1")
    assert made["title"].split()[0] == "General"
