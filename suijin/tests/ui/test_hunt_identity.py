"""The AI names and homes every hunt before any agent runs — a hard rule, not regex.

Operator 2026-12-04: "the AI is forced to home it using the proper syntax and give it a name.
not regex, make AI do it." These tests pin the contract with a fake model: a valid reply files
the hunt; a broken reply twice refuses to start it.
"""

from __future__ import annotations

import json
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
    fake = types.ModuleType("suijin.server.platform.lib.engagement_index")
    fake.rebuild = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "suijin.server.platform.lib.engagement_index", fake)
    d = ws / "engagements" / "hunt-1"
    d.mkdir(parents=True)
    (d / "engagement.json").write_text(json.dumps({"name": "placeholder", "mode": "bbp", "createdAt": "2026-12-04T00:00:00Z"}))
    return "hunt-1"


def test_a_valid_reply_names_and_homes_the_hunt(isolated):
    reply = json.dumps({"name": "Immutable BBP #3", "home": "immutable"})
    ok, why = console_api._hunt_identity(isolated, "immutable hunt", generator=lambda messages: reply)
    assert ok, why
    meta = console_api._session_engagement_meta(isolated)
    assert meta["name"] == "Immutable BBP #3"
    assert meta["target"] == "immutable"
    assert meta["name_source"] == "model"


def test_a_broken_reply_twice_refuses_to_start(isolated):
    calls = {"n": 0}

    def broken(messages):
        calls["n"] += 1
        return "I think this is about Immutable, somewhere."

    ok, why = console_api._hunt_identity(isolated, "immutable hunt", generator=broken)
    assert not ok and "JSON" in why
    assert calls["n"] == 2  # exactly two attempts, then stop
    assert console_api._session_engagement_meta(isolated)["name"] == "placeholder"
