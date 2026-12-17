"""console_api · agents_sessions — moved out of misc_routes, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException  # noqa: F401
from fastapi.responses import JSONResponse  # noqa: F401

import suijin.server.web.console_api as _facade  # the shared core + state

router = APIRouter()  # this domain's routes; assembled into the console router

def _agent_views(session: str) -> dict[str, dict]:
    """What each agent of a session is actually doing, from the records IT wrote.

    An agent with a fresh heartbeat used to be "working" by definition — it stayed that way while
    failing every model call, and again after it had run out of work — and the roster showed an
    empty transcript. An agent now journals its state (phase.transition), its failures, and each
    thought, reasoning piece and tool call as they happen (suijin/server/swarm/agent.py)."""
    views: dict[str, dict] = {}
    for r in _facade._journal_tail(_facade._eng_dir(session) / "events.jsonl"):
        agent = str(r.get("agent") or "")
        if not agent:
            continue
        view = views.setdefault(agent, {"state": "", "text": "", "error": "", "model": "", "turns": [], "_by_turn": {}})
        if r.get("model"):
            view["model"] = str(r["model"])
        kind = r.get("kind")
        if kind == "phase.transition":
            view["state"], view["text"] = str(r.get("to") or ""), str(r.get("text") or "")
            view["model"] = str(r.get("model") or view["model"])
            if view["state"] not in ("blocked", "retrying"):
                view["error"] = ""  # it moved on: the failure is history
            continue
        if kind == "assistant.message" and r.get("phase") == "error":
            view["error"] = " ".join(str(r.get("content") or "").split())
            continue
        if kind == "assistant.message" and r.get("phase") == "compaction":
            continue  # the compaction block is shaped into the transcript; not a worker turn
        if kind not in ("assistant.reasoning", "assistant.message", "tool.call", "tool.result"):
            continue
        turn_no = str(r.get("seq") or 0)
        key = (str(r.get("pass") or ""), turn_no)
        turn = view["_by_turn"].get(key)
        if turn is None:
            turn = {"turn": len(view["turns"]), "ts": _facade._epoch_ms(r.get("ts")), "tools": []}
            view["_by_turn"][key] = turn
            view["turns"].append(turn)
        if kind == "assistant.reasoning":
            turn["reasoning_summary"] = (turn.get("reasoning_summary", "") + str(r.get("content") or ""))[-600:]
        elif kind == "assistant.message":  # phase "thought": the model's summary of that reasoning
            turn["assistant"] = " ".join(str(r.get("content") or "").split())[:400]
        elif kind == "tool.call":
            call_id = str(r.get("id") or "")
            turn["tools"] = [tool for tool in turn["tools"] if tool["call"]["id"] != call_id] + [
                {
                    "callIndex": len(turn["tools"]),
                    "call": {"id": call_id, "name": str(r.get("name") or "tool"), "arguments": r.get("args") or {}},
                    "result": None,
                    "running": True,
                }
            ]
        else:
            for tool in turn["tools"]:
                if tool["call"]["id"] == str(r.get("id") or ""):
                    # EXACTLY WHAT THE TOOL RETURNED (operator 2026-12-02: "no truncation or
                    # modification in any way from our part"). The old line collapsed every
                    # run of whitespace with " ".join(split()) — that flattened newlines and
                    # indentation, which is why command output never looked like a terminal.
                    tool["result"] = str(r.get("output") or "")[:_facade.TOOL_OUTPUT_CAP]
                    tool["running"] = False
    for view in views.values():
        view.pop("_by_turn", None)
        view["turns"] = view["turns"][-40:]
        for turn in view["turns"]:
            if not turn.get("assistant") and turn.get("reasoning_summary"):
                # reasoning and no summary of it: its first line stands in
                turn["assistant"] = " ".join(turn["reasoning_summary"].split())[:200]
    return views

def _recent_engagement_sessions(live: set[str], per_target: int = 8) -> list[str]:
    """Previous engagements for the targets that are live right now.

    The sidebar is target-folders: a running agent should sit next to that
    target's older chats. Scanning all 1,000+ historical engagement folders
    is noise, so only folders whose derived target matches a live target are
    included, capped per target."""
    root = _facade._ws() / "engagements"
    if not root.is_dir():
        return []
    live_targets = {_facade._desk_session(name).get("targetKey") for name in live}
    candidates: list[tuple[float, str]] = []
    seen_entries: set[str] = set()
    entries: list[object] = [p for p in root.iterdir() if p.is_dir()]
    with _facade.contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _reg
        entries.extend(_reg.targets_root().glob("*/swarms/*"))
    for entry in entries:
        if not entry.is_dir() or entry.name in live or entry.name in ("_default", "default"):
            continue
        if entry.name in _facade._deleted_sessions or entry.name in seen_entries:
            continue
        seen_entries.add(entry.name)
        # THE REGISTRY FOLDER IS NOT A CHAT (field 2026-12-07; operator 2026-11-30:
        # "a bare swarm id is not a chat"): a swarm folder represents itself in the
        # sidebar tree — title, This Swarm, Leader, agents. Listing its slug (or its
        # id while agents heartbeat) as a flat chat row showed one swarm as two rows,
        # "probe swarm" idle next to "swarm 2026 …" working.
        if (entry / "swarm.json").is_file():
            continue
        if not (entry / "engagement.json").is_file() and not (entry / "events.jsonl").is_file():
            continue
        with _facade.contextlib.suppress(OSError):
            candidates.append((entry.stat().st_mtime, entry.name))
    candidates.sort(reverse=True)
    out: list[str] = []
    counts: dict[str, int] = {}
    for _mtime, name in candidates[:800]:
        meta = _facade._session_engagement_meta(name)
        if _facade._session_kind(meta) == "chat" or ("kind" in meta and not _facade._real_target(meta)):
            # Not about a target — a chat, a tool test, a question: it stays listed on its own under
            # General, like an explicit-target session.
            out.append(name)
            continue
        explicit = str(meta.get("target") or "").strip()
        key = _facade._target_for_meta(meta, name).lower()
        # Legacy folders with no target still join a live target when their
        # slug spells it: `example-com` → example.com, and
        # `audit-…-www-design-example-com` → design.example.com.
        if not explicit and key not in live_targets:
            dotted = _facade.re.sub(r"^\d{8}_\d{6}_", "", name).replace("-", ".")
            for target_key in live_targets:
                # Only HOST keys can be recovered from a slug; a program name
                # like "Example" would match every slug ending in ".example".
                if not target_key or "." not in target_key:
                    continue
                if dotted == target_key or dotted.endswith("." + target_key):
                    key = target_key
                    break
        # Explicit-target sessions persist after their agents stop (the five
        # operator-launched engagements stay as folders). Legacy folders with
        # no target join only while a live session shares their target.
        if not explicit and key not in live_targets:
            continue
        if counts.get(key, 0) >= per_target:
            continue
        counts[key] = counts.get(key, 0) + 1
        out.append(name)
    return out

def _agent_names(swarm_id: str) -> list[str]:
    """The swarm folder's population, from the folder itself."""
    with _facade.contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _registry

        folder = _registry.find_folder(swarm_id)
        agents_dir = folder / "agents" if folder else None
        if agents_dir and agents_dir.exists():
            return sorted(d.name for d in agents_dir.iterdir() if d.is_dir())
    return []

__all__ = ['_agent_names', '_agent_views', '_recent_engagement_sessions']
