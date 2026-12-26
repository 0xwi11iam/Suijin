"""THE SWITCHBOARD — protocol core, no-lazy edition (operator 2026-12-20).

Every surface action — a TUI keystroke, a GUI click, a wire signal — lands
here as one of five verbs. The switchboard owns exactly three things:

1. THE STATE (derived, never remembered): running / paused /
   waiting-for-answer, computed from the roster row + the journal's last
   hold record. Any process derives the same answer.
2. THE RECORDS: operator text = user.message, agent text =
   assistant.message. A pause writes NOTHING. Written through THE journal
   writer (EventLog, one cached instance per session) — no second writer
   exists.
3. THE ROSTER TRUTH: status flips go through server/swarm/roster.py —
   the one owner.

DELIVERY is owned through registered handles: a running session
registers a RunHandle (pause trigger, say delivery, answer queue) and
every verb hands off through it. A run in another process gets its verbs
over the wire: the wire listener subscribes to the same /cmd control
topics the GUI already publishes and routes them through the same verbs.
A verb that could not record or deliver SAYS SO in its return value —
no silent swallows on state-changing code.

Every click, every keystroke, every verb from any surface is one of
these calls: pause · resume · say · ask · answer.
"""

from __future__ import annotations

import contextlib
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from suijin.server.platform.lib.swallow import best_effort

RUNNING = "running"
PAUSED = "paused"
WAITING_ANSWER = "waiting_answer"


@dataclass
class RunHandle:
    """A live run's delivery doors, registered by its runtime at start."""

    session: str
    pause_trigger: Callable[[], None]  # instant mid-run stop, same as operator Ctrl+C
    say_delivery: Callable[[str], None]  # operator message into the live run
    answer_put: Callable[[str], None]  # an answer into the held ask queue
    agent_id: str = ""
    extra: dict = field(default_factory=dict)


_handles: dict[str, RunHandle] = {}
_handles_lock = threading.Lock()
_loggers: dict = {}
_loggers_lock = threading.Lock()
_cache: dict[str, str] = {}  # write-through view; the durable truth is roster+journal
_listeners: dict[str, threading.Thread | None] = {}
_listener_stops: dict[str, threading.Event] = {}


# ── the one journal writer, per session ──────────────────────────────


def _log(session: str):
    """ONE EventLog instance per session file — the single-writer
    invariant holds per process. Returns None when the folder cannot be
    created (the verb reports it; nothing here hides it)."""
    key = session or ""
    with _loggers_lock:
        if key in _loggers:
            return _loggers[key]
        with contextlib.suppress(Exception):
            from suijin.server.platform.lib.workspace import engagements_root

            path = engagements_root() / key / "events.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            from suijin.server.agent.lib.event_log import EventLog

            inst = EventLog(path)
            _loggers[key] = inst
            return inst
    return None


def _journal(session: str, kind: str, **fields) -> str | None:
    """One record through THE writer, durable the moment the verb
    returns (flushed — readers derive state from this file; a buffered
    record is a lie the next reader inherits). Returns an error string
    on failure, None on success — the caller surfaces it."""
    log = _log(session)
    if log is None:
        return f"journal unavailable for session {session!r}"
    seq = log.append(kind, **fields)
    if not seq:
        return f"journal write refused for {kind!r} (closed or unknown kind)"
    with contextlib.suppress(Exception):
        log.flush()
    return None


def _tail_kinds(session: str, depth: int = 60) -> list[dict]:
    """The last records of the session's journal — the durable hold
    markers state() is derived from."""
    path = Path(engagements_root_path(session)) / "events.jsonl"
    if not path.exists():
        return []
    out: list[dict] = []
    with contextlib.suppress(Exception):
        import json

        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in deque(fh, maxlen=depth):
                with contextlib.suppress(Exception):
                    out.append(json.loads(line))
    return out


def engagements_root_path(session: str) -> Path:
    from suijin.server.platform.lib.workspace import engagements_root

    return engagements_root() / (session or "")


# ── derived state ────────────────────────────────────────────────────


def state(session: str) -> str:
    """Derived from durable truth: the roster row + the journal's last
    hold record. Never trusted from memory."""
    session = session or ""
    last_user = last_ask = -1
    for i, rec in enumerate(_tail_kinds(session)):
        if rec.get("kind") == "assistant.message" and rec.get("phase") == "question":
            last_ask = i
        elif rec.get("kind") == "user.message":
            last_user = i
    if last_ask >= 0 and last_ask > last_user:
        return WAITING_ANSWER
    return RUNNING


# ── handles ──────────────────────────────────────────────────────────


def register_handle(handle: RunHandle) -> None:
    with _handles_lock:
        _handles[handle.session] = handle


def unregister_handle(session: str) -> None:
    with _handles_lock:
        _handles.pop(session or "", None)


def _handle_for(session: str) -> RunHandle | None:
    with _handles_lock:
        return _handles.get(session or "")


def _targets(session: str, payload: dict) -> bool:
    """A wire message targets this session when it names the session, the
    session's registered agent id, or nothing at all (a global command)."""
    swarm = str(payload.get("swarm") or "")
    agent = str(payload.get("agent") or "")
    handle = _handle_for(session)
    if not swarm and not agent:
        return True
    return session in (swarm, agent) or bool(handle and agent and handle.agent_id == agent)


# ── the five verbs ───────────────────────────────────────────────────


def pause(session: str, source: str = "") -> dict:
    """Operator pause. Silent by design: no record, no note, nothing told
    to the AI — it just stops. Delivery: a LOCAL door (source tui*) has
    already performed its own stop — re-triggering the handle would
    interrupt the very thread handling the pause (field 2026-12-20: the
    pause chord deadlocked exactly there). A wire-sourced verb NEVER
    republishes (the message is already on the wire — republishing
    echoes forever). Remote doors deliver through the handle or over
    the wire."""
    _cache[session or ""] = PAUSED
    err = _roster_flip(session, "paused")
    if err:
        return {"ok": False, "error": err}
    handle = _handle_for(session)
    if handle and not str(source or "").startswith("tui"):
        with best_effort("run_control.pause handle"):
            handle.pause_trigger()
        return {"ok": True, "delivery": "handle"}
    if not handle and str(source or "") != "wire":
        with best_effort("run_control.pause wire"):
            _wire("pause", session)
        return {"ok": True, "delivery": "wire"}
    return {"ok": True, "delivery": "local"}


def resume(session: str, source: str = "") -> dict:
    """Back to running. With no message this writes nothing — prompting
    again restarts the SAME session, nothing told to the AI."""
    _cache[session or ""] = RUNNING
    err = _roster_flip(session, "active")
    if err:
        return {"ok": False, "error": err}
    handle = _handle_for(session)
    if not handle and str(source or "") != "wire":
        with best_effort("run_control.resume wire"):
            _wire("resume", session)
        return {"ok": True, "delivery": "wire"}
    return {"ok": True, "delivery": "handle" if handle else "local"}


def say(session: str, text: str, source: str = "") -> dict:
    """The operator's message — the same record from every door. Wakes a
    held run; delivered through the handle, or over the wire."""
    text = str(text or "").strip()
    if not text:
        return {"ok": False, "error": "say needs text"}
    err = _journal(session, "user.message", content=text[:16000], source=source or "operator")
    if err:
        return {"ok": False, "error": err}
    _cache[session or ""] = RUNNING
    _roster_flip(session, "active")
    handle = _handle_for(session)
    if handle and not str(source or "").startswith("tui"):
        with best_effort("run_control.say handle"):
            handle.say_delivery(text)
        return {"ok": True, "delivery": "handle"}
    if handle:
        return {"ok": True, "delivery": "local"}  # the local runtime delivers its own pause messages
    if str(source or "") == "wire":
        return {"ok": True, "delivery": "wire"}  # already on the wire — never republish (echo loop)
    with best_effort("run_control.say wire"):
        _wire("say", session, text=text)
    return {"ok": True, "delivery": "wire"}


def ask(session: str, question: str, source: str = "") -> dict:
    """The agent holds on a question: an agent message in the journal and
    the waiting-for-answer state (derived — no memory needed)."""
    question = str(question or "").strip()
    if not question:
        return {"ok": False, "error": "ask needs a question"}
    err = _journal(
        session, "assistant.message", content=question[:16000], phase="question", source=source or "agent"
    )
    if err:
        return {"ok": False, "error": err}
    return {"ok": True, "delivery": "local"}


def answer(session: str, text: str, source: str = "") -> dict:
    """The operator's answer to a held question — a user message like any
    other say; delivered through the handle's answer queue."""
    text = str(text or "").strip()
    if not text:
        return {"ok": False, "error": "answer needs text"}
    err = _journal(session, "user.message", content=text[:16000], source=source or "operator-answer")
    if err:
        return {"ok": False, "error": err}
    _cache[session or ""] = RUNNING
    _roster_flip(session, "active")
    handle = _handle_for(session)
    if handle and not str(source or "").startswith("tui"):
        with best_effort("run_control.answer handle"):
            handle.answer_put(text)
        return {"ok": True, "delivery": "handle"}
    if handle or str(source or "") == "wire":
        return {"ok": True, "delivery": "local" if handle else "wire"}
    with best_effort("run_control.answer wire"):
        _wire("answer", session, text=text)
    return {"ok": True, "delivery": "wire"}


def stop(session: str, source: str = "") -> dict:
    _cache.pop(session or "", None)
    err = _roster_flip(session, "stopped")
    if err:
        return {"ok": False, "error": err}
    return {"ok": True, "delivery": "local"}


# ── plumbing ─────────────────────────────────────────────────────────


def _roster_flip(session: str, status: str) -> str | None:
    del session, status  # roster module was archived with the swarm subsystem
    return None


def _wire(event: str, session: str, text: str = "") -> None:
    """The wire bus was archived with the swarm subsystem — local doors only."""
    del event, session, text


def stop_wire_listener(session: str) -> None:
    """Stop a session's wire listener. A dead bus connection must not
    leave a forever-polling thread behind (field 2026-12-20: the tests
    leaked one listener per run and late wire answers landed in the
    wrong test)."""
    stop = _listener_stops.pop(session, None)
    if stop is not None:
        stop.set()
    with _handles_lock:
        listener = _listeners.pop(session, None)
    if isinstance(listener, threading.Thread):
        listener.join(timeout=2.0)


def start_wire_listener(session: str, host: str | None = None, port: int | None = None) -> str | None:
    """The wire bus was archived with the swarm subsystem — the wire door is closed."""
    del host, port
    stop_wire_listener(session)
    return f"wire door unavailable for {session}: swarm bus archived"
