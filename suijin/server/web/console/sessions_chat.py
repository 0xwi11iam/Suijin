"""console_api · sessions_chat — moved out of the one file, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException  # noqa: E402,F401
from fastapi.responses import JSONResponse  # noqa: E402,F401

import suijin.server.web.console_api as _facade  # the shared core + state

router = APIRouter()  # this domain's routes; assembled into the console router







def _chat_log(session: str):
    """The session's append-only log — the same file the hunt agents write."""
    from suijin.server.agent.lib.event_log import EventLog

    return EventLog(_facade._eng_dir(session) / "events.jsonl")

def _chat_ring(session: str, record: dict) -> None:
    """Put one chat record on the session's ring now, with a monotonic sequence."""
    with _facade._ring_lock:
        for payload in _facade._shape_events(session, [record]):
            n = _facade._seqs.get(session, 0) + 1
            _facade._seqs[session] = n
            payload["sequence"] = n
            _facade._ring_append(session, payload)

def _chat_recorder(session: str, log):
    """``record(kind, **fields)`` for one turn: append to the log, ring it at once, and remember
    the seq — the poller skips records a turn already rang, or every reply would show twice."""

    def record(kind: str, **fields) -> int:
        seq = log.append(kind, **fields)
        if seq:
            with _facade._chat_lock:
                _facade._chat_streamed.setdefault(session, set()).add(seq)
            _facade._chat_ring(
                session,
                {"kind": kind, "seq": seq, "ts": _facade._now_iso(), **{k: v for k, v in fields.items() if v is not None}},
            )
        return seq

    return record

def _chat_rename(session: str, title: str) -> None:
    """The model named the chat (first-reply [[name: …]] doctrine). Update the
    on-disk metadata name; the sidebar reads it on the next poll."""
    clean = _facade._clean_chat_title(title)
    if not clean:
        return
    meta = _facade._session_engagement_meta(session)
    if not meta:
        return
    meta["name"] = clean
    meta["name_source"] = "model"
    (_facade._eng_dir(session) / "engagement.json").write_text(_facade.json.dumps(meta, indent=2))
    _facade._rebuild_engagement_index(session)

def _chat_leader_vision() -> bool:
    """Whether THIS chat's leader model reads pictures: the config's ``vision``
    override first, then models.dev's input_modalities for the model the leader
    tier resolves to. Unknown → True (attempt; the endpoint says so itself).
    Never raises — a broken probe must not take the turn down."""
    try:
        from suijin.modules.platform.lib.config_loader import load_config, load_env

        load_env()
        cfg = dict(load_config() or {})
        with _facade.contextlib.suppress(Exception):
            from suijin.server.tools.lib.model_routing import apply_routing

            cfg = apply_routing(cfg, task="tier:leader") or cfg
        provider = str(cfg.get("provider") or "").strip().lower()
        model = str(cfg.get(f"{provider}_model") or cfg.get("model_1") or cfg.get("model") or "").strip()
        if not model:
            # A silent config is not "unknown model": generate() falls back to its
            # own branch default (providers/lib generate), and the probe must ask
            # about the model that would REALLY be called — deepseek's default is
            # text-only, so a silent config must degrade, not attempt.
            model = {
                "gemini": "gemini-2.5-flash",
                "deepseek": "deepseek-v4-flash",
                "zai": "glm-5.3",
                "anthropic": "claude-opus-4-7",
            }.get(provider, "")
        # the model's own prefix is authoritative, exactly as generate() routes it
        if ":" in model and not model.startswith("openai:"):
            prefix, bare = model.split(":", 1)
            prefix = prefix.strip().lower()
            if prefix and prefix != provider:
                provider, model = prefix, bare.strip()
        from suijin.modules.providers.lib.model_meta import supports_images

        return supports_images(provider, model, cfg)
    except Exception:  # noqa: BLE001 — yes is the honest default; the call decides
        return True


def _chat_state_note(session: str) -> str:
    """A few true lines about right now, so a simple question needs no tool call."""
    lines: list[str] = []
    runtime = _facade._runtime()
    # THE LEADER (operator 2026-11-30): a session bound to a swarm leads it —
    # its state note carries the swarm's population and lanes, and its tool set
    # gains the swarm controls (see _chat_tool).
    if session.startswith("leader-"):
        with _facade.contextlib.suppress(Exception):
            from suijin.server.swarm import registry as _registry

            _def = _registry.load(session[len("leader-"):])
            if _def:
                lines.append("- YOU ARE THE LEADER of the swarm \"" + str(_def.get("title") or _def.get("id")) + "\". You direct, verify and steer; the workers grind. Use the swarm_* tools to message, pause, resume or stop them, and swarm_status to see who is alive.")
                lines.append("- lanes: " + ("; ".join(_def.get("lanes") or []) or "none"))
                lines.append("- CONTINUE WORKING until the operator tells you to stop — swarms run long hunts; do not wrap up early.")
                lines.append("- A new operator prompt in a running engagement is GUIDANCE to keep going, not a restart. Fold it into the current hunt and keep your lanes moving.")
                lines.append("- Tools: swarm_message(agent, body) messages one agent privately; swarm_say broadcasts to all; swarm_status shows who is alive.")
                lines.append("- workers: " + (", ".join(_facade._agent_names(str(_def.get("id")))) or "none yet"))
    if runtime:
        lines.append(f"- model you are running on: {runtime.get('providerId')}/{runtime.get('model')}")
    # STOP WHEN THE TASK IS DONE (operator 2026-12-07) + the Suijin-data window:
    lines.append("- When the operator's task is complete, SAY SO and STOP — do not invent follow-up work or keep the turn alive.")
    lines.append('- ACKNOWLEDGE new operator prompts in your next say before working ("Got it, checking now").')
    lines.append("- Endings: stop_work(say) concludes the task and stops; operator_question(question) asks the operator and holds. Both render your text verbatim.")
    lines.append("- suijin_data tool: what=swarms|agents|findings|engagements|mesh returns live Suijin data — use it instead of guessing.")
    meta = _facade._session_engagement_meta(session)
    _rk = str(meta.get("request_kind") or "")
    if _rk in ("engagement", "question", "chat"):
        # SORTED BEFORE THE MODEL SPOKE (operator 2026-12-02). The classification is made
        # deterministically when the first message lands; the prompt is told what it is so
        # the model acts on the sort instead of re-deriving it (or ignoring it).
        _rules = {
            "engagement": "this asks for a hunt — confirm the target in ONE short question if it is unclear, then start_engagement",
            "question": "this is a question — answer briefly and directly; a tool only when the answer needs live state",
            "chat": "this is a conversation — answer or act briefly; no research",
        }
        lines.append(f"- sorted before you spoke: {_rk}. {_rules[_rk]}.")
    attached = [str(name) for name in (meta.get("files") or [])]
    if attached:
        where = str(meta.get("inbox") or (_facade._eng_dir(session) / "inbox"))
        lines.append(
            f"- files the operator attached to this chat (in {where}; read them with read_file): " + ", ".join(attached)
        )
    with _facade.contextlib.suppress(Exception):
        sessions = _facade.sessions_list().get("sessions") or []
        engagements = [s for s in sessions if s.get("kind") != "chat"]
        lines.append(
            "- engagements: "
            + ("; ".join(f'"{s.get("title") or s.get("id")}" ({s.get("status")})' for s in engagements[:8]) or "none")
        )
        lines.append(f"- chats (this one included): {sum(1 for s in sessions if s.get('kind') == 'chat')}")
    conn = _facade._db()
    if conn:
        try:
            rows = conn.execute("SELECT severity, COUNT(*) FROM findings_v2 GROUP BY severity").fetchall()
            counts = {str(r[0] or "info").lower(): int(r[1]) for r in rows}
        except Exception:  # noqa: BLE001 — no findings table on this install
            counts = {}
        finally:
            conn.close()
        if counts:
            lines.append(
                "- findings catalogued: "
                + str(sum(counts.values()))
                + " ("
                + ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1]))
                + ")"
            )
        else:
            lines.append("- findings catalogued: none")
    return "\n".join(lines) or "- (state unavailable — look it up)"




def _chat_forget(session: str) -> None:
    """Delete: stop a running turn at the end of its current step and drop its chat state."""
    with _facade._chat_lock:
        cancel = _facade._chat_cancel.get(session)
        if cancel is not None:
            cancel.set()
        _facade._chat_cancel.pop(session, None)
        _facade._chat_queue.pop(session, None)
        _facade._chat_streamed.pop(session, None)
        # Not "running" from this moment: its turn winds down in silence, and a chat made again
        # under this name must not queue its first message behind a deleted one.
        _facade._chat_running.discard(session)















__all__ = ['_chat_forget', '_chat_leader_vision', '_chat_log', '_chat_recorder', '_chat_rename', '_chat_ring', '_chat_state_note']
