"""Every ring write must honour the memory ceilings, and eviction must not reset cursors.

Field 2026-12-06, from the 22 GB-python leak class: _emit and _prime_ring used to append
straight to the deque past both ceilings (only the poller's _ring_append enforced them), and
eviction dropped _seqs with the ring — a re-primed session restarted sequences at 1 under a
live client's cursor, which froze the live view forever while reporting gap: False.
"""
from __future__ import annotations

import json

import pytest

from suijin.server.web import console_api


@pytest.fixture()
def isolated_console(tmp_path, monkeypatch):
    ws = tmp_path / ".suijin"
    (ws / "swarm").mkdir(parents=True)
    (ws / "engagements").mkdir()
    monkeypatch.setattr(console_api, "_ws", lambda: ws)
    monkeypatch.setattr(console_api, "_bus", lambda: None)
    return ws


def test_emit_honours_the_byte_ceiling(isolated_console, monkeypatch):
    monkeypatch.setattr(console_api, "RING_MAX_BYTES", 10_000)
    monkeypatch.setattr(console_api, "_ring_bytes", {})
    monkeypatch.setattr(console_api, "_rings", {})
    for _ in range(20):
        console_api._emit("ring-burst", {"type": "tool.result", "output": "x" * 5_000})
    with console_api._ring_lock:
        ring = list(console_api._rings["ring-burst"])
        size = console_api._ring_bytes["ring-burst"]
    assert size <= console_api.RING_MAX_BYTES
    assert len(ring) < 20  # the fat head was trimmed, not kept


def test_prime_ring_honours_the_byte_ceiling(isolated_console, monkeypatch):
    monkeypatch.setattr(console_api, "RING_MAX_BYTES", 10_000)
    monkeypatch.setattr(console_api, "_ring_bytes", {})
    monkeypatch.setattr(console_api, "_rings", {})
    monkeypatch.setattr(console_api, "_seqs", {})
    monkeypatch.setattr(console_api, "_event_offsets", {})
    d = console_api._eng_dir("primed")
    d.mkdir(parents=True)
    with (d / "events.jsonl").open("w") as f:
        for i in range(10):
            f.write(json.dumps({"kind": "tool.result", "output": "y" * 5_000, "ts": i}) + "\n")
    console_api._prime_ring("primed")
    with console_api._ring_lock:
        size = console_api._ring_bytes["primed"]
        seq = console_api._seqs["primed"]
    assert size <= console_api.RING_MAX_BYTES  # was ~50 MB before the fix
    assert seq == 10  # sequences still number every record, trimmed or not


def test_eviction_keeps_the_cursor_alive(isolated_console, monkeypatch):
    """A streamed session survives eviction with its sequence numbering intact: no freeze,
    no duplicate replay — the client's cursor keeps meaning what it meant."""
    monkeypatch.setattr(console_api, "RING_MAX_SESSIONS", 2)
    monkeypatch.setattr(console_api, "_ring_bytes", {})
    monkeypatch.setattr(console_api, "_rings", {})
    monkeypatch.setattr(console_api, "_seqs", {})
    monkeypatch.setattr(console_api, "_event_offsets", {})
    monkeypatch.setattr(console_api, "_ring_touch", {})
    # the streamed session talks, then enough other sessions open to crowd it out
    for _ in range(3):
        console_api._emit("hot", {"type": "notice", "text": "work"})
    console_api._emit("cold-1", {"type": "notice", "text": "x"})
    console_api._emit("cold-2", {"type": "notice", "text": "x"})
    console_api._emit("cold-3", {"type": "notice", "text": "x"})  # evicts the coldest ring
    assert "hot" not in console_api._rings  # the RAM cache went
    hot_seq = console_api._session_seq("hot")
    assert hot_seq == 3  # but the cursor state did NOT reset — it used to restart at 0
    # the stream resumes ABOVE the client's last cursor (2), never below it
    console_api._emit("hot", {"type": "notice", "text": "after eviction"})
    result = console_api.session_events("hot", after=2)
    assert [e["sequence"] for e in result["events"]] == [4]
    assert result["gap"] is False
