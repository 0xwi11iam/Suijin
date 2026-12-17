"""console_api · chat_runtime — moved out of the one file, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException  # noqa: E402,F401
from fastapi.responses import JSONResponse  # noqa: E402,F401

import suijin.server.web.console_api as _facade  # the shared core + state

router = APIRouter()  # this domain's routes; assembled into the console router

def _chat_say(session: str, record, text: str, attachments: list[dict] | None = None) -> None:
    """The operator's message, the moment the model reads it. Its attachments are
    journaled with it (validated ones only), so a reloaded transcript still shows them."""
    record(
        "user.message",
        content=text[:_facade.CHAT_USER_CAP],
        author="operator",
        attachments=attachments or None,
    )

def _chat_generate(session: str, messages: list, on_delta) -> str:
    """One model call on the leader (model_1 — the model the operator picked on the landing)."""
    from suijin.modules.platform.lib.config_loader import load_config, load_env

    load_env()
    from suijin.modules.providers.lib import generate

    cfg = dict(load_config() or {})
    with _facade.contextlib.suppress(Exception):
        from suijin.server.tools.lib.model_routing import apply_routing

        cfg = apply_routing(cfg, task="tier:leader") or cfg
    # THE COMPOSER'S PICK RIDES THE NEXT TURN (operator 2026-12-13): this chat's own
    # runtime pick (session_config stores it on the meta) overlays the routed tier
    # config — the next generate call runs exactly what the operator picked HERE. The
    # hero's GLOBAL effort (model_1_effort) maps onto the one key generate actually
    # consumes (intelligence) when the session sets none — until this mapping the
    # effort picks never reached chat calls at all. A refused effort is the provider's
    # error to surface, never a crash.
    with _facade.contextlib.suppress(Exception):
        meta = _facade._session_engagement_meta(session)
        pick = meta.get("runtime_pick") if isinstance(meta.get("runtime_pick"), dict) else {}
        provider = str(pick.get("providerId") or "").strip().lower()
        if provider == "z-ai":
            provider = "zai"
        picked_model = str(pick.get("model") or "").strip()
        if provider:
            cfg["provider"] = provider
        if picked_model:
            cfg[f"{provider or str(cfg.get('provider') or '')}_model"] = picked_model
        effort = str(pick.get("effort") or "").strip().lower() or str(cfg.get("model_1_effort") or "").strip().lower()
        if effort:
            cfg["intelligence"] = effort
    cfg["max_tokens_per_request"] = max(int(cfg.get("max_tokens_per_request") or 0), 4000)
    return generate(messages, cfg, on_delta=on_delta)

def _chat_upload_notification(session: str) -> list[dict]:
    """The next-turn backend notifications for this chat, delivered once: the
    operator-upload note and the general mesh note (the same notification
    class as mesh wakes, never UI chrome)."""
    notes: list[dict] = []
    try:
        from suijin.server.platform.lib import uploads

        for note in (uploads.take_notification(session), uploads.take_general_notification(session)):
            if note:
                notes.append(note)
    except Exception:  # noqa: BLE001 — a notification must never fail the turn
        pass
    return notes

def _chat_take_pending(session: str, record) -> dict | None:
    """The next message queued behind the running turn, if any — recorded as read.
    ``{text, attachments}`` (a message with only attachments is still a message)."""
    with _facade._chat_lock:
        queued = _facade._chat_queue.get(session)
        item = queued.pop(0) if queued else None
        if queued is not None and not queued:
            _facade._chat_queue.pop(session, None)
    if not item:
        return None
    _facade._chat_say(session, record, item["text"], item.get("attachments"))
    return item

def _chat_turn(session: str, text: str, attachments: list[dict] | None = None) -> None:
    """Thread body: one conversation turn, then whatever was queued behind it."""
    from suijin.server.web.chat_operator import build_system_prompt, history_from_records, run_turn

    _facade._prime_ring(session)
    with _facade._chat_lock:
        cancel = _facade._chat_cancel.setdefault(session, _facade.threading.Event())
    log = _facade._chat_log(session)
    write = _facade._chat_recorder(session, log)

    def gone() -> bool:
        """Delete landed on this chat while the turn ran. Stop is different: a stopped turn
        finishes its current step and records it; a deleted one winds down in silence. The two are
        told apart by the flag itself — Stop sets it and leaves it registered, Delete
        (_chat_forget) sets it and takes it away."""
        return cancel.is_set() and _facade._chat_cancel.get(session) is not cancel

    def record(kind: str, **fields) -> int:
        # DELETED MEANS DELETED (2026-11-28): Delete can land while the model call is in flight.
        # The turn used to go on ringing events and writing records as it wound down — into a fresh
        # ring under the same session id, which the next chat of that name then opened on.
        if gone():
            return 0
        # ring under the same session id, which the next chat of that name then opened on.
        if gone():
            return 0
        # The model labels the chat on its first reply ([[name: …]], prompt doctrine): strip the
        # tag from what the operator reads and rename the session. First tag wins.
        if kind == "assistant.message" and "[[name:" in str(fields.get("content") or ""):
            import re as _re

            content = str(fields.get("content") or "")
            m = _re.search(r"\[\[name:\s*([^\]]{2,60})\]\]", content)
            if m:
                fields = {**fields, "content": content.replace(m.group(0), "").strip()}
                # FIRST TAG WINS (operator 2026-12-08, "don't rename every time i send
                # a prompt"): the first model tag names the chat; every later tag is
                # stripped from the text and ignored — the operator's words or the
                # first tag stand, no per-prompt renames.
                if session not in _facade._chat_named:
                    _facade._chat_named.add(session)
                    with _facade.contextlib.suppress(Exception):
                        _facade._chat_rename(session, m.group(1).strip())
        return write(kind, **fields)

    try:
        _records = _facade._ev_records(session)
        history = history_from_records(_records)
        # SORTED AND NAMED BEFORE THE FIRST WORD (operator 2026-12-02: the chat "doesn't give a
        # name and does not classify either"). A chat created empty kept "New chat" until the
        # model happened to emit [[name:]] — and the model often never classified at all.
        # Both now happen here, deterministically and for free, on the first turn.
        if not any(r.get("kind") == "assistant.message" for r in _records):
            with _facade.contextlib.suppress(Exception):
                _m = _facade._session_engagement_meta(session)
                _current = str(_m.get("name") or "").strip()
                if not _current or _current.lower() in ("new chat", "new swarm", "untitled"):
                    _facade._chat_rename(session, _facade._safe_display(text))
            with _facade.contextlib.suppress(Exception):
                _p = _facade._eng_dir(session) / "engagement.json"
                _m = _facade.json.loads(_p.read_text()) if _p.is_file() else {}
                _m["request_kind"] = _facade._classify_request(text)
                _p.write_text(_facade.json.dumps(_m, indent=2))
        _facade._chat_say(session, record, text, attachments)
        run_turn(
            text,
            attachments=attachments,
            history=history,
            system_prompt=build_system_prompt(_facade._chat_tool_listing(), state_note=_facade._chat_state_note(session)),
            generate_step=lambda messages, on_delta: _facade._chat_generate(session, messages, on_delta),
            run_tool=lambda name, args: _facade._chat_tool(session, name, args),
            supports_images=_facade._chat_leader_vision,
            notifications=lambda: _facade._chat_upload_notification(session),
            emit_delta=lambda kind, piece: None
            if gone()
            else _facade._emit(session, {"type": "reasoning-delta" if kind == "reasoning" else "assistant-delta", "text": piece}),
            record=record,
            cancelled=cancel.is_set,
            paused=lambda: session in _facade._chat_paused,
            pending=lambda: _facade._chat_take_pending(session, record),
        )
    except Exception as e:  # noqa: BLE001 — the operator sees it; the console carries on
        if not gone():
            with _facade.contextlib.suppress(Exception):
                record(
                    "assistant.message",
                    phase="error",
                    content=f"I couldn't finish that reply: {type(e).__name__}: {str(e)[:160]}",
                )
    finally:
        log.close()
        with _facade._chat_lock:
            next_item = None
            if _facade._chat_cancel.get(session) is not cancel:
                pass  # the chat was DELETED: whatever owns this name now (it may have been made again) is not this turn's to touch
            else:
                queued = _facade._chat_queue.get(session)
                next_item = queued.pop(0) if queued else None
                if queued is not None and not queued:
                    _facade._chat_queue.pop(session, None)
                if next_item:
                    # The follow-up turn takes over the "running" mark without a gap, with a fresh
                    # cancel flag — Stop must never slip through the handoff.
                    _facade._chat_cancel[session] = _facade.threading.Event()
                else:
                    _facade._chat_running.discard(session)
                    _facade._chat_cancel.pop(session, None)
    if next_item:
        _facade.threading.Thread(
            target=_chat_turn, args=(session, next_item["text"], next_item.get("attachments")),
            daemon=True, name=f"chat-{session}",
        ).start()

def _chat_message(session: str, text: str, attachments: list[dict] | None = None) -> dict:
    """A message into a CHAT session runs a conversation turn — never a hunt.
    ``attachments`` are already validated (validate_attachments) and ride the turn."""
    text = text.strip()[:_facade.CHAT_USER_CAP]
    with _facade._chat_lock:
        # THE DELETED CHECK LIVES INSIDE THE LOCK (field 2026-12-06): outside it, a delete
        # landing between the check and the add left an orphaned _chat_running/_chat_cancel
        # pair whose zombie turn recreated the deleted folder (EventLog's mkdir) and queued
        # the operator's text behind a dead turn — a chat resurrected under a deleted name.
        if session in _facade._deleted_sessions:
            return {"session": _facade._desk_session(session)}
        busy = session in _facade._chat_running
        if busy:
            _facade._chat_queue.setdefault(session, []).append({"text": text, "attachments": attachments or []})
        else:
            _facade._chat_running.add(session)
            _facade._chat_cancel[session] = _facade.threading.Event()
    if busy:
        # Recorded when the model reads it, so it is shown exactly once.
        _facade._emit(session, {"type": "notice", "text": "Queued — answered as soon as the current reply is done."})
    else:
        _facade.threading.Thread(
            target=_facade._chat_turn, args=(session, text, attachments), daemon=True, name=f"chat-{session}"
        ).start()
    return {"session": _facade._desk_session(session)}


__all__ = ['_chat_generate', '_chat_message', '_chat_say', '_chat_take_pending', '_chat_turn', '_chat_upload_notification']
