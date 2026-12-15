"""Mentions and wake notices (MESH-CHATS-FULL-PLAN §3, P3).

A mention NOTIFIES; it never narrows reading. Every member reads the whole
channel either way (the DM view is a filter the reader chooses, not a
permission). Parsing mirrors the console's own rule
(``server/web/console-ui/src/mesh/mentions.ts``): an ``@`` at the start of
the body or after whitespace, followed by an id character run — so
``ops@example.com`` is an address, not a mention.

``@everyone`` expands to every member AT PUBLISH TIME and is stored
resolved (the literal ``everyone`` is kept too, so the UI can emphasise
the original token).

Wake notices live in the recipient's own folder (``mesh/wake.jsonl``,
hash-free plain lines: they are notices, not the conversation): one per
(message, agent), so a re-drain can never wake the same agent twice, and
the agent's next turn reads and clears them (:func:`take_wakes`).
"""

from __future__ import annotations

import contextlib
import json
import re
from pathlib import Path

MENTION = re.compile(r"(^|\s)@([A-Za-z0-9][A-Za-z0-9_.-]*)")
EVERYONE = "everyone"
LEADER = "leader"


def parse_mentions(body: str) -> list[str]:
    """The mentioned ids, deduped in order of appearance."""
    ids: list[str] = []
    for _match in MENTION.finditer(str(body or "")):
        name = _match.group(2)
        if name not in ids:
            ids.append(name)
    return ids


def expand_mentions(body: str, members: list[str], leader_id: str = "leader-agent") -> list[str]:
    """Resolved mentions at publish time: ``everyone`` → every member (plus
    itself, kept for emphasis), ``leader`` → the leader's identity."""
    out: list[str] = []
    for name in parse_mentions(body):
        expanded = [leader_id] if name == LEADER else list(members) if name == EVERYONE else [name]
        for target in ([name] if name == EVERYONE else []) + expanded:
            if target and target not in out:
                out.append(target)
    return out


def _wake_path(node_dir: Path) -> Path:
    return node_dir / "mesh" / "wake.jsonl"


def queue_wake(node_dir: Path, *, msg_id: str, agent: str, channel: str, sender: str) -> bool:
    """Queue ONE wake notice for ``agent``; False when it was already queued
    (the same message read twice never wakes twice)."""
    path = _wake_path(node_dir)
    key = f"{msg_id}:{agent}"
    with contextlib.suppress(OSError):
        for line in path.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                if json.loads(line).get("key") == key:
                    return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"key": key, "msg_id": msg_id, "agent": agent, "channel": channel, "from": sender}) + "\n")
    return True


def take_wakes(node_dir: Path) -> list[dict]:
    """The notices queued since the last turn, cleared as they are returned
    (a wake is delivered once)."""
    path = _wake_path(node_dir)
    if not path.is_file():
        return []
    out: list[dict] = []
    with contextlib.suppress(OSError):
        for line in path.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                rec = json.loads(line)
                if isinstance(rec, dict):
                    out.append(rec)
        path.unlink(missing_ok=True)
    return out
