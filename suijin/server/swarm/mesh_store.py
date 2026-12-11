"""The swarm mesh's honest storage (operator 2026-12-07: "all mesh chats are stored
in their agent folder so they don't contaminate each other").

THE RULES, enforced by shape rather than promise:

* THE WRITER PERSISTS FIRST. A message is appended to the SENDER's ``mesh/out``
  folder before it is published; the recipient appends to its own ``mesh/in`` when
  it drains. There is NO shared mailbox anywhere in this module — nothing exists
  that one agent's context could accidentally include from another agent's world.
* Every thread file is HASH-CHAINED (prev_hash → hash), the same tamper-evident
  pattern as the swarm audit. A deleted swarm's mesh stays verifiable through the
  audit copy in ``~/.suijin/audit/``.
* Thread files are named for the CONVERSATION, not the peer pair — one thread per
  ``to`` value ("leader", an agent identity, "swarm" broadcast, "target" channel),
  so a thread never mixes two conversations.

File layout inside a swarm folder (Targets/<target>/swarms/<slug>/agents/<identity>/):
    mesh/out/<thread>.jsonl   — what this identity sent
    mesh/in/<thread>.jsonl    — what arrived for this identity
And for the swarm as a whole:
    operator/mesh/out/<thread>.jsonl — what the operator injected (audited actor)
For the target-folder channel:
    Targets/<target>/mesh/channel.jsonl — leaders-only, one chain per target folder
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from pathlib import Path

SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$")
GENESIS = "0" * 64
_lock = threading.Lock()


def _canonical(entry: dict) -> str:
    return json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _entry_hash(prev: str, entry: dict) -> str:
    payload = dict(entry)
    payload.pop("hash", None)
    payload.pop("prev_hash", None)
    return hashlib.sha256(f"{prev}\n{_canonical(payload)}".encode()).hexdigest()


def _folder(identity_dir: Path, direction: str, thread: str) -> Path:
    """mesh/<direction>/<thread>.jsonl under one identity's folder."""
    clean = str(thread or "swarm").strip()
    if not SAFE_ID.match(clean):
        clean = "swarm"
    path = identity_dir / "mesh" / ("out" if direction == "out" else "in")
    path.mkdir(parents=True, exist_ok=True)
    return path / f"{clean}.jsonl"


def _last_hash(path: Path) -> str:
    try:
        with path.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 4096))
            lines = [line for line in fh.read().decode(errors="replace").splitlines() if line.strip()]
        if lines:
            entry = json.loads(lines[-1])
            if isinstance(entry, dict) and isinstance(entry.get("hash"), str):
                return entry["hash"]
    except (OSError, ValueError):
        pass
    return GENESIS


def append(identity_dir: Path, direction: str, thread: str, entry: dict) -> dict:
    """Persist one message into an identity's own mesh folder, hash-chained.

    Returns the envelope as written (hash included). The caller publishes to the
    bus ONLY after this returns — the write is the truth, the bus is transport."""
    with _lock:
        path = _folder(identity_dir, direction, thread)
        prev = _last_hash(path)
        envelope = {
            **entry,
            "prev_hash": prev,
            "hash": _entry_hash(prev, entry),
        }
        with path.open("a", encoding="utf-8") as fh:
            fh.write(_canonical(envelope) + "\n")
    return envelope


def _read_file(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out: list[dict] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue  # torn tail: the chain stops here, nothing after it is trusted
            if isinstance(entry, dict):
                out.append(entry)
    return out


def read(identity_dir: Path, direction: str, thread: str) -> list[dict]:
    """The thread as stored — oldest first. A torn final line is dropped (a killed
    process can die mid-write; the chain still verifies up to the last good line)."""
    return _read_file(_folder(identity_dir, direction, thread))


def _verify_entries(entries: list[dict]) -> dict:
    prev = GENESIS
    for index, entry in enumerate(entries):
        expected = _entry_hash(prev, entry)
        if entry.get("prev_hash") != prev or entry.get("hash") != expected:
            return {"ok": False, "entries": len(entries), "broken_at": index}
        prev = entry.get("hash", GENESIS)
    return {"ok": True, "entries": len(entries), "broken_at": None}


def verify(identity_dir: Path, direction: str, thread: str) -> dict:
    """Walk the chain. Returns {ok, entries, broken_at} — broken_at is the seq index
    of the first entry whose hash does not follow from its predecessor."""
    return _verify_entries(read(identity_dir, direction, thread))


def threads(identity_dir: Path, direction: str) -> list[str]:
    """The thread names an identity actually has, newest file first."""
    path = identity_dir / "mesh" / ("out" if direction == "out" else "in")
    if not path.is_dir():
        return []
    return sorted(
        (p.stem for p in path.glob("*.jsonl") if p.is_file()),
        key=lambda name: -(path / f"{name}.jsonl").stat().st_mtime,
    )


def target_channel(targets_root: Path, target_slug: str) -> Path:
    """The leaders-only channel file for one target folder. One chain per folder —
    the leader speaks outside its swarm but never outside its target."""
    clean = str(target_slug or "general").strip()
    if not SAFE_ID.match(clean):
        clean = "general"
    path = targets_root / clean / "mesh"
    path.mkdir(parents=True, exist_ok=True)
    return path / "channel.jsonl"


def append_channel(channel_path: Path, entry: dict) -> dict:
    """The target channel is its own chain (same envelope rules as agent threads)."""
    with _lock:
        prev = _last_hash(channel_path)
        envelope = {**entry, "prev_hash": prev, "hash": _entry_hash(prev, entry)}
        with channel_path.open("a", encoding="utf-8") as fh:
            fh.write(_canonical(envelope) + "\n")
    return envelope


def read_channel(channel_path: Path) -> list[dict]:
    return _read_file(channel_path)


def verify_channel(channel_path: Path) -> dict:
    return _verify_entries(_read_file(channel_path))
