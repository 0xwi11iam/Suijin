"""The spawn gate must never fire on anything but a real, owned session.

Covers the field findings of 2026-12-06:
  * a message POSTed to a slug with no session (stale tab, typo'd id, deleted folder)
    must 404 — it used to fall into lazy spawn, conjure the folder via EventLog's mkdir,
    and run a real agent with the slug as the mission;
  * the inflight marker must live for the WHOLE spawn (naming included) and be released
    in a finally — never by a blind timer, never forever;
  * the chat echo-dedupe must never bind a chat create to an ENGAGEMENT that recently
    took the same words;
  * a message to a deleted chat must not resurrect its chat-turn state behind a zombie.
"""
from __future__ import annotations

import sys
import threading
import time
import types

import pytest

from suijin.server.web import console_api


@pytest.fixture()
def isolated_console(tmp_path, monkeypatch):
    """A console whose workspace is a temp dir, with no bus and no index rebuild."""
    ws = tmp_path / ".suijin"
    (ws / "swarm").mkdir(parents=True)
    (ws / "engagements").mkdir()
    import sqlite3

    db = sqlite3.connect(str(ws / "swarm" / "swarm.db"))
    db.execute("CREATE TABLE agents (id TEXT PRIMARY KEY, swarm TEXT DEFAULT 'default', status TEXT DEFAULT 'active', current_intent TEXT, last_heartbeat REAL DEFAULT 0, pid INTEGER)")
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
    monkeypatch.setattr(console_api, "_hunt_identity", lambda *a, **k: (True, ""))
    fake = types.ModuleType("suijin.server.platform.lib.engagement_index")
    fake.rebuild = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "suijin.server.platform.lib.engagement_index", fake)
    return ws


def _no_hunt(monkeypatch, spawned: list[str], release: threading.Event | None = None):
    """run_swarm_hunt stands in: records the swarm, optionally blocks until released."""
    from suijin.server.swarm import lifecycle as _lifecycle

    def _fake(mission, **kw):
        spawned.append(kw.get("swarm") or "default")
        if release is not None:
            release.wait(5)
        return 0

    monkeypatch.setattr(_lifecycle, "run_swarm_hunt", _fake)


# ── phantom sessions ────────────────────────────────────────────────────────────────────────

def test_a_message_to_a_session_that_does_not_exist_is_a_404(isolated_console, monkeypatch):
    """The lazy-spawn branch used to take any slug: folder conjured, agent spawned, the
    slug string itself the mission. A lazily spawnable session always has engagement.json."""
    spawned: list[str] = []
    _no_hunt(monkeypatch, spawned)
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as err:
        console_api.session_message("never-created-session", {"text": "recon everything"})
    assert getattr(err.value, "status_code", None) == 404
    # nothing was conjured: no folder, no mission record, no marker, no agent
    assert not console_api._eng_dir("never-created-session").exists()
    assert "never-created-session" not in console_api._inflight_hunts
    assert spawned == []


def test_a_message_to_a_deleted_session_is_a_404_not_a_resurrection(isolated_console, monkeypatch):
    """Deleted is deleted: a stale tab re-posting to the old id must not re-spawn."""
    made = console_api.sessions_create({"title": "ghost hunt", "kind": "engagement"})["session"]
    console_api.session_close(made["id"])
    spawned: list[str] = []
    _no_hunt(monkeypatch, spawned)
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as err:
        console_api.session_message(made["id"], {"text": "keep hunting"})
    assert getattr(err.value, "status_code", None) == 404
    assert spawned == []


def test_a_message_to_a_deleted_chat_does_not_run_a_zombie_turn(isolated_console, monkeypatch):
    """A deleted chat's id is dead: the message is refused (404 — no engagement.json left)
    and no chat-turn state is ever taken under the dead name."""
    made = console_api.sessions_create({"title": "hello again", "kind": "chat"})["session"]
    console_api.session_close(made["id"])
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as err:
        console_api.session_message(made["id"], {"text": "anyone there?"})
    assert getattr(err.value, "status_code", None) == 404
    assert made["id"] not in console_api._chat_running
    assert made["id"] not in console_api._chat_cancel
    assert not console_api._chat_queue.get(made["id"])


# ── the inflight marker's lifecycle ────────────────────────────────────────────────────────

def test_the_marker_outlives_a_slow_spawn_and_is_released_after(isolated_console, monkeypatch):
    """A naming call that takes longer than any timer must not open a double-spawn window:
    the marker holds until run_swarm_hunt has landed, then goes in a finally."""
    spawned: list[str] = []
    release = threading.Event()
    _no_hunt(monkeypatch, spawned, release)
    made = console_api.sessions_create({"title": "slow name", "kind": "engagement", "spawn": True})["session"]
    # while the hunt thread is still inside run_swarm_hunt, the marker is HELD
    deadline = time.time() + 5
    while made["id"] not in console_api._inflight_hunts and time.time() < deadline:
        time.sleep(0.01)
    assert made["id"] in console_api._inflight_hunts  # claimed
    release.set()
    deadline = time.time() + 10
    while made["id"] in console_api._inflight_hunts and time.time() < deadline:
        time.sleep(0.01)
    assert made["id"] not in console_api._inflight_hunts  # released by the finally
    assert spawned == [made["id"]]  # ONE hunt, no double spawn


def test_a_failed_spawn_releases_the_marker_so_a_retry_can_start(isolated_console, monkeypatch):
    """rc != 0 is a definitive failure: the marker goes, the next message may respawn."""
    from suijin.server.swarm import lifecycle as _lifecycle

    monkeypatch.setattr(_lifecycle, "run_swarm_hunt", lambda mission, **kw: 3)
    made = console_api.sessions_create({"title": "refused hunt", "kind": "engagement", "spawn": True})["session"]
    deadline = time.time() + 10
    while made["id"] in console_api._inflight_hunts and time.time() < deadline:
        time.sleep(0.01)
    assert made["id"] not in console_api._inflight_hunts
    # and a message CAN lazily respawn now
    monkeypatch.setattr(_lifecycle, "run_swarm_hunt", lambda mission, **kw: 0)
    console_api.session_message(made["id"], {"text": "try again"})
    deadline = time.time() + 10
    while made["id"] in console_api._inflight_hunts and time.time() < deadline:
        time.sleep(0.01)
    assert made["id"] not in console_api._inflight_hunts  # the lazy spawn released too


def test_two_parallel_creates_spawn_one_hunt(isolated_console, monkeypatch):
    """The locked claim: two identical creates racing the same slug — one hunt, one folder."""
    spawned: list[str] = []
    gate = threading.Event()
    from suijin.server.swarm import lifecycle as _lifecycle

    def _slow_exists(name: str) -> bool:
        # widen the race window: both creates can be inside the uniquify loop at once
        gate.wait(2)
        return False

    monkeypatch.setattr(console_api, "_session_exists", _slow_exists)
    _no_hunt(monkeypatch, spawned)
    results: list[dict] = []

    def _create():
        results.append(console_api.sessions_create({"title": "race hunt", "kind": "engagement", "spawn": True}))

    threads = [threading.Thread(target=_create) for _ in range(2)]
    for t in threads:
        t.start()
    time.sleep(0.2)  # let both threads reach the gate
    gate.set()
    for t in threads:
        t.join(10)
    ids = {r["session"]["id"] for r in results}
    assert len(ids) == 2  # the loser uniquified instead of colliding
    deadline = time.time() + 10
    while console_api._inflight_hunts and time.time() < deadline:
        time.sleep(0.01)
    assert len(spawned) == 2  # each claimed session spawns exactly its own hunt
    assert len(set(spawned)) == 2  # never the same swarm twice


# ── the chat echo window ───────────────────────────────────────────────────────────────────

def test_a_chat_create_never_echoes_into_a_recent_engagement(isolated_console, monkeypatch):
    """An engagement titled 'google' exists; ten seconds later a chat titled 'google' is a
    NEW chat — it must not bind to the hunt and steer it from the composer."""
    hunt = console_api.sessions_create({"title": "google", "kind": "engagement"})["session"]
    chat = console_api.sessions_create({"title": "google", "kind": "chat"})["session"]
    assert chat["id"] != hunt["id"]
    assert console_api._session_engagement_meta(chat["id"]).get("kind") == "chat"
