"""console_api · events_ring — moved out of misc_routes, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

import suijin.server.web.console_api as _facade  # the shared core + state

from fastapi import APIRouter, Body, HTTPException  # noqa: F401
from fastapi.responses import JSONResponse  # noqa: F401

router = APIRouter()  # this domain's routes; assembled into the console router

def _ring_push_locked(session: str, payload: dict) -> None:
    """Append one shaped event to a session's ring, honouring both ceilings.
    Caller holds _ring_lock. Never raises."""
    while len(_facade._rings) >= _facade.RING_MAX_SESSIONS and session not in _facade._rings:
        # EVICT THE COLDEST RING, not the oldest-created one: insertion-order eviction could
        # drop the session being actively streamed while idle pages kept their slots warm.
        # Eviction drops only the RAM cache — _seqs and _event_offsets stay, so sequences
        # continue monotonically and a client's cursor survives the eviction (a re-primed
        # ring used to restart sequences at 1 below the cursor and froze the live view).
        coldest = min(_facade._rings, key=lambda s: _facade._ring_touch.get(s, 0.0))
        _facade._rings.pop(coldest, None)
        _facade._ring_bytes.pop(coldest, None)
        _facade._ring_touch.pop(coldest, None)
    ring = _facade._rings.setdefault(session, _facade.deque(maxlen=_facade.MAX_RING))
    ring.append(payload)
    _facade._ring_touch[session] = _facade.time.time()
    try:
        _facade._ring_bytes[session] = _facade._ring_bytes.get(session, 0) + len(str(payload))
    except Exception:  # noqa: BLE001 — a size estimate must never break delivery
        _facade._ring_bytes[session] = _facade._ring_bytes.get(session, 0)
    while ring and _facade._ring_bytes[session] > _facade.RING_MAX_BYTES:
        removed = ring.popleft()
        try:
            _facade._ring_bytes[session] -= len(str(removed))
        except Exception:  # noqa: BLE001
            _facade._ring_bytes[session] = 0
    if not ring:
        _facade._ring_bytes[session] = 0

def _ring_append(session: str, payload: dict) -> None:
    """Append one shaped event to a session's ring, honouring both ceilings. Never raises."""
    with _facade._ring_lock:
        _facade._ring_push_locked(session, payload)

def _new_event_records(session: str) -> list[dict]:
    """Only the NEW tail of events.jsonl since the last read (the file
    grows while agents work — re-reading it all every poll throttled the
    whole console)."""
    f = _facade._eng_dir(session) / "events.jsonl"
    if not f.exists():
        return []
    # OFFSET RMW IS LOCKED (field 2026-12-06, review): session_events runs on
    # the threadpool — two concurrent polls could both read the same stored
    # offset and re-append the same records as NEW events with fresh
    # sequences, which replayed duplicates into every client cursor.
    with _facade._ring_lock:
        off = _facade._event_offsets.get(session, 0)
        size = f.stat().st_size
        if off > size:
            # the journal was rotated (or recreated): start over from the
            # top instead of waiting for it to grow past the old offset —
            # otherwise the live feed goes blind after every rotation
            off = 0
        if size <= off:
            return []
        _facade._event_offsets[session] = size
    out = []
    with _facade.contextlib.suppress(OSError):
        with f.open("r", errors="replace") as fh:
            fh.seek(off)
            chunk = fh.read()
        for line in chunk.splitlines():
            with _facade.contextlib.suppress(Exception):
                out.append(_facade.json.loads(line))
    return out

def _ev_records(session: str, limit: int = 400) -> list[dict]:
    """Raw agent event records from the engagement's events.jsonl."""
    f = _facade._eng_dir(session) / "events.jsonl"
    if not f.exists():
        return []
    out = []
    for line in f.read_text(errors="replace").splitlines()[-limit:]:
        with _facade.contextlib.suppress(Exception):
            out.append(_facade.json.loads(line))
    return out

def _shape_events(session: str, records: list[dict]) -> list[dict]:
    """events.jsonl records → DesktopConsoleEvent payloads (ring-fed)."""
    shaped = []
    for r in records:
        kind = r.get("kind")
        phase = str(r.get("phase") or "")
        if kind == "assistant.message" and phase == "error":
            # A RETRY attempt is not a new failure (operator 2026-12-15): the record keeps
            # its audit trail, but the transcript shows ONE red block whose text updates.
            shaped.append({"type": "error", "message": str(r.get("content") or ""), **({"retry": True} if r.get("retry") else {})})
        elif kind == "assistant.message" and phase == "thought":
            # An agent's thought. The record stays assistant.message (the terminal UIs read it
            # from there); here it is reasoning, shown as such — not as the agent's answer.
            shaped.append({"type": "reasoning-delta", "text": str(r.get("content") or ""), "occurredAt": str(r.get("ts") or "")})
        elif kind == "assistant.message" and phase == "say":
            # THE SAY (operator 2026-11-30): one short spoken sentence between the thinking
            # and the tool block. Rendered as normal speech, never as the answer.
            shaped.append({"type": "say", "text": str(r.get("content") or ""), "occurredAt": str(r.get("ts") or "")})
        elif kind == "assistant.message" and phase == "step":
            # chat steps with a tool: the reply IS the say-line (chat dialect) — spoken.
            shaped.append({"type": "say", "text": str(r.get("content") or ""), "occurredAt": str(r.get("ts") or "")})
        elif kind == "assistant.message" and phase == "compaction":
            # THE CONTEXT WAS COMPACTED (operator 2026-12-15): a block in the transcript,
            # in the thinking style - "Compacting" with a spinner while it runs, then
            # "Compacted in Ns" - and the conversation continues as if nothing happened.
            elapsed = r.get("elapsed_ms")
            shaped.append({
                "type": "compaction",
                "state": "done" if isinstance(elapsed, (int, float)) else "running",
                **({"elapsedMs": int(elapsed)} if isinstance(elapsed, (int, float)) else {}),
                "occurredAt": str(r.get("ts") or ""),
            })
        elif kind == "assistant.message":
            shaped.append({"type": "assistant-delta", "text": str(r.get("content") or ""), "occurredAt": str(r.get("ts") or "")})
        elif kind == "phase.transition":
            # An agent's own account of what it is doing (suijin/server/swarm/agent.py). The states
            # worth a line in the transcript; "working" and "resumed" are not.
            agent, to, text = str(r.get("agent") or "agent"), str(r.get("to") or ""), str(r.get("text") or "")
            if to == "waiting":
                shaped.append({"type": "notice", "text": f"{agent} is waiting for you — {text}"})
            elif to in ("pausing", "paused", "idle", "stopped"):
                shaped.append({"type": "notice", "text": f"{agent}: {text}"})
            else:
                continue
        elif kind == "guidance.delivered":
            shaped.append({"type": "notice", "text": f"message delivered to {r.get('agent') or 'the agent'}"})
        elif kind == "user.message":
            # The attachments travel with the message (the console's user event carries them),
            # so the live view shows them exactly like a reloaded transcript does.
            shaped.append({"type": "user", "text": str(r.get("content") or ""),
                           "attachments": r.get("attachments") or None,
                           "occurredAt": str(r.get("ts") or "")})
        elif kind == "assistant.reasoning":
            # THE REAL THINKING SPAN (operator 2026-12-13): the record carries the reasoning's
            # own started/ended stamps when the turn streamed them — the reloaded transcript
            # shows the genuine "Thought for Xs", and a record without stamps shows no number
            # at all (the frontend never invents one). The swarm path journals one record per
            # streamed piece stamped with its arrival time (agent.py): such a record IS the
            # span's end stamp, so a piece with no started/ended still carries its occurredAt.
            shaped.append({
                "type": "reasoning-delta",
                "text": str(r.get("content") or ""),
                "occurredAt": str(r.get("ts") or ""),
                **({"started": str(r["started"]), "ended": str(r["ended"])} if r.get("started") and r.get("ended") else {}),
            })
        elif kind == "tool.call":
            shaped.append({"type": "tool-start", "call": {
                "id": str(r.get("id") or ""), "name": str(r.get("name") or "tool"),
                "arguments": r.get("args") or {}}})
        elif kind == "tool.result":
            shaped.append(
                {
                    "type": "tool-result",
                    "call": {"id": str(r.get("id") or ""), "name": str(r.get("name") or "tool"), "arguments": {}},
                    "result": str(r.get("output") or "")[:_facade.TOOL_OUTPUT_CAP],
                }
            )
        elif kind == "finding":
            shaped.append({"type": "notice", "text": f"finding: {r.get('title','')}"})
        elif kind == "tool.job":
            shaped.append({"type": "tool-job", "id": str(r.get("id") or ""), "name": str(r.get("name") or "")})
        else:
            continue
        # stamp session envelope
        shaped[-1] = {"schemaVersion": _facade.SCHEMA_VERSION, "sessionId": session,
                      "sequence": 0, "occurredAt": str(r.get("ts") or _facade._now_iso()),
                      **shaped[-1]}
    return shaped

@router.get("/api/events/recent")
def recent_events():
    return {"events": []}

@router.get("/api/v1/presentation/events")
def presentation_events():
    return {"events": []}

__all__ = ['_ev_records', '_new_event_records', '_ring_append', '_ring_push_locked', '_shape_events', 'presentation_events', 'recent_events']
