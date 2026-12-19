"""The AI names and homes every hunt before any agent runs.

Operator 2026-12-05: give the model one rule — spell the program as the company does — and trust
its judgement; the `<Program> <TAG> #<n>` syntax is assembled around it. No hardcoded brand
tables. These tests pin the contract with a fake model.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import types

import pytest

from suijin.server.web import console_api


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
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
    return ws


def _hunt(ws, slug: str, mode: str = "bbp") -> str:
    d = ws / "engagements" / slug
    d.mkdir(parents=True, exist_ok=True)
    (d / "engagement.json").write_text(json.dumps({"name": "placeholder", "mode": mode, "createdAt": "2026-12-05T00:00:00Z"}))
    return slug


def test_the_model_spelling_is_kept_and_the_syntax_is_ours(workspace):
    slug = _hunt(workspace, "posthog-hunt")
    reply = json.dumps({"program": "PostHog", "home": "posthog"})
    ok, why = console_api._hunt_identity(slug, "hunt PostHog", generator=lambda messages: reply)
    assert ok, why
    meta = console_api._session_engagement_meta(slug)
    assert meta["name"] == "PostHog BBP #1"
    assert meta["target"] == "PostHog"  # the folder is the program, as the model spelled it
    assert meta["host"] == "posthog"
    assert meta["targetLabel"] == "PostHog"


def test_the_number_counts_earlier_hunts_of_the_same_program_and_tag(workspace):
    first = _hunt(workspace, "posthog-one")
    second = _hunt(workspace, "posthog-two")
    other = _hunt(workspace, "posthog-vdp", mode="vdp")
    reply = json.dumps({"program": "PostHog", "home": "posthog"})
    console_api._hunt_identity(first, "hunt PostHog", generator=lambda m: reply)
    console_api._hunt_identity(second, "hunt PostHog", generator=lambda m: reply)
    assert console_api._session_engagement_meta(second)["name"] == "PostHog BBP #2"
    console_api._hunt_identity(other, "hunt PostHog", generator=lambda m: reply)
    assert console_api._session_engagement_meta(other)["name"] == "PostHog VDP #1"  # the tag and the number separate modes


def test_a_reply_without_a_program_refuses_to_start(workspace):
    slug = _hunt(workspace, "broken")
    calls = {"n": 0}

    def vague(messages):
        calls["n"] += 1
        return "I think it is about some bug bounty program."

    ok, why = console_api._hunt_identity(slug, "hunt something", generator=vague)
    assert not ok and "program" in why
    assert calls["n"] == 2  # two attempts, then the hunt does not start
    assert console_api._session_engagement_meta(slug)["name"] == "placeholder"

