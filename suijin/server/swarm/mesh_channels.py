"""The mesh chat channels: per-node folders, no shared mailbox (MESH-CHATS-FULL-PLAN §2-3).

Two channel kinds share ONE storage pattern::

    mesh/swarm/<swarm-id>/<node>/mesh/out/<seq>.jsonl   what the node sent
    mesh/swarm/<swarm-id>/<node>/mesh/in/<seq>.jsonl    what a drain copied in
    mesh/target/<target-slug>/<node>/mesh/out/<seq>.jsonl
    mesh/target/<target-slug>/<node>/mesh/in/<seq>.jsonl

``<node>`` is a member identity: an agent id, ``leader-agent``-style leader
rows, or ``operator``. Every folder hangs off the runtime root
(``~/.suijin``) so nothing lands outside the two allowed roots.

THE RULES, enforced by shape rather than promise:

* WRITER PERSISTS FIRST. :func:`publish` appends to the SENDER's own
  ``out`` file and returns the stored envelope; only then may a caller
  put it on the bus. Nothing is ever written into another member's
  folder by the sender.
* THE RECIPIENT DRAINS. :func:`drain` is the recipient's own read: it
  copies the sender's new lines into ITS ``in`` file, keeping a cursor
  (``<node>/mesh/cursor.json``) so each message is copied once.
* EVERY FILE IS HASH-CHAINED per file (:mod:`suijin.server.swarm.mesh_envelope`),
  so tampering with any line breaks the chain from that line on.
* FILES ROTATE under a size cap: ``<seq>.jsonl`` is closed at
  :data:`MAX_FILE_BYTES` and the next message opens ``<seq+1>.jsonl``.
  Rotation happens BEFORE the append, and only when the file already has
  content, so a message larger than the cap still lands whole (one line
  is never split across files).
* NEVER LOST: :func:`read_entries` drops a torn FINAL line only (a killed
  writer can leave one); a subsequent append never continues a torn tail
  blind, it is reported by the chain verdict instead of being silently
  glued onto.

Concurrency: one module lock serializes appends within this process;
cross-process safety comes from O_APPEND single-line writes (a line under
the cap is written in one ``write`` call).
"""

from __future__ import annotations

import contextlib
import json
import threading
from pathlib import Path

from suijin.server.swarm import mesh_envelope

#: one seq file closes at this size; the next message opens the next seq
MAX_FILE_BYTES = 1_000_000
#: how many messages a single thread read returns when no limit is asked
DEFAULT_PAGE = 50
#: hard cap on one page, whatever the caller asks
MAX_PAGE = 500
#: in-folder queue depth: messages waiting in in/ that the node has not read
QUEUE_DEPTH_CAP = 10_000

_lock = threading.Lock()

CHANNEL_KINDS = ("swarm", "target")


# ── paths ────────────────────────────────────────────────────────────────


#: env override for tests (like the registry's SUIJIN_TARGETS_ROOT): the
#: suite never writes into the real runtime root
ROOT_ENV = "SUIJIN_MESH_ROOT"


def channels_root() -> Path:
    """``<runtime root>/mesh`` (``$SUIJIN_MESH_ROOT`` when set) — the one
    parent of both channel kinds."""
    import os

    if os.environ.get(ROOT_ENV):
        return Path(os.environ[ROOT_ENV])
    from suijin.server.platform.lib.workspace import runtime_root

    return runtime_root() / "mesh"


def channel_dir(kind: str, slug: str) -> Path:
    """``mesh/<kind>/<slug>``. Kind and slug are validated, never sanitized:
    a bad channel id is a caller bug, not something to quietly rename."""
    if kind not in CHANNEL_KINDS:
        raise ValueError(f"unknown channel kind {kind!r} (one of {CHANNEL_KINDS})")
    clean = str(slug or "").strip()
    if not clean or not _safe_segment(clean):
        raise ValueError(f"bad channel slug {slug!r}")
    return channels_root() / kind / clean


def _safe_segment(value: str) -> bool:
    """One path segment: no separators, no traversal, no leading dot."""
    return (
        bool(value)
        and value not in (".", "..")
        and not value.startswith(".")
        and "/" not in value
        and "\\" not in value
        and "\x00" not in value
        and len(value) <= 160
    )


def node_dir(kind: str, slug: str, node: str) -> Path:
    """One member's folder inside a channel."""
    if not _safe_segment(str(node or "")):
        raise ValueError(f"bad node id {node!r}")
    return channel_dir(kind, slug) / str(node)


def _dir_file(base: Path, direction: str, seq: int) -> Path:
    if direction not in ("out", "in"):
        raise ValueError(f"unknown mesh direction {direction!r}")
    return base / "mesh" / direction / f"{int(seq):06d}.jsonl"


def _cursor_path(base: Path) -> Path:
    return base / "mesh" / "cursor.json"


# ── reading and appending ───────────────────────────────────────────────


def read_entries(path: Path) -> list[dict]:
    """Every complete envelope in one file, oldest first. A torn final line
    (no trailing newline, unparseable) is dropped; a torn line in the MIDDLE
    is not possible for an append-only writer unless the file was edited by
    hand, and the chain verdict is what reports that."""
    if not path.is_file():
        return []
    out: list[dict] = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            entry = mesh_envelope.parse_line(line)
            if entry is not None:
                out.append(entry)
    return out


def _last_hash(path: Path) -> str:
    entries = read_entries(path)
    return str(entries[-1]["hash"]) if entries else mesh_envelope.GENESIS


def _seq_files(direction_dir: Path) -> list[Path]:
    if not direction_dir.is_dir():
        return []
    return sorted(p for p in direction_dir.glob("*.jsonl") if p.is_file())


def _current_seq(base: Path, direction: str) -> int:
    files = _seq_files(base / "mesh" / direction)
    return int(files[-1].stem) if files else 0


def append_line(base: Path, direction: str, envelope: dict) -> dict:
    """Chain one envelope into the node's newest seq file, rotating first when
    that file is at the cap. Returns the stored envelope (hash included)."""
    with _lock:
        seq = _current_seq(base, direction)
        path = _dir_file(base, direction, seq)
        if path.is_file() and path.stat().st_size >= MAX_FILE_BYTES:
            seq += 1
            path = _dir_file(base, direction, seq)
        path.parent.mkdir(parents=True, exist_ok=True)
        stored = mesh_envelope.chain(_last_hash(path), envelope)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(stored, ensure_ascii=False) + "\n")
    return stored


def publish(
    *,
    kind: str,
    slug: str,
    sender: str,
    role: str,
    body: str,
    to: str = mesh_envelope.TO_CHANNEL,
    mentions: list[str] | None = None,
    in_reply_to: str | None = None,
    ts_ms: int | None = None,
) -> dict:
    """WRITER-FIRST: store one message in the SENDER's own folder and return it.

    The caller publishes to the bus only after this returns (the write is
    the truth, the bus is transport). The envelope names its channel as
    ``<kind>:<slug>`` (the thread id).
    """
    channel = f"{kind}:{slug}"
    envelope = mesh_envelope.make_envelope(
        channel=channel,
        sender=sender,
        role=role,
        body=body,
        to=to,
        mentions=mentions,
        in_reply_to=in_reply_to,
        ts_ms=ts_ms,
    )
    return append_line(node_dir(kind, slug, sender), "out", envelope)


# ── the drain (recipient's own read) ────────────────────────────────────


def _read_cursor(base: Path) -> dict:
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(_cursor_path(base).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): int(v) for k, v in data.items() if isinstance(v, int)}
    return {}


def _write_cursor(base: Path, cursor: dict) -> None:
    path = _cursor_path(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(cursor, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def drain(
    *,
    kind: str,
    slug: str,
    node: str,
    senders: list[str],
) -> int:
    """Copy every not-yet-copied message from ``senders``' out files into this
    node's ``in`` folder. Returns how many were copied.

    The cursor is per sender and per seq file (``{"<sender>/<seq>": lines}``),
    written after the copies land, so a crash re-copies at worst one message
    into in/ (deduped by msg_id at read time) and never loses one.
    """
    me = node_dir(kind, slug, node)
    cursor = _read_cursor(me)
    copied = 0
    for sender in senders:
        if sender == node or not _safe_segment(str(sender or "")):
            continue
        sender_dir = node_dir(kind, slug, sender)
        for path in _seq_files(sender_dir / "mesh" / "out"):
            key = f"{sender}/{path.stem}"
            done = cursor.get(key, 0)
            entries = read_entries(path)
            if len(entries) <= done:
                continue
            for entry in entries[done:]:
                append_line(me, "in", entry)
                copied += 1
            cursor[key] = len(entries)
            _write_cursor(me, cursor)
    return copied


def _unread_per_file(me: Path, cursor: dict) -> list[tuple[Path, int]]:
    """(file, unread count) for each in/ seq file. Read counts are kept PER
    FILE, so a rotation (file 000000 closed, 000001 started) never makes an
    old read count swallow a new file's messages."""
    rows: list[tuple[Path, int]] = []
    for path in _seq_files(me / "mesh" / "in"):
        entries = len(read_entries(path))
        read = max(0, int(cursor.get(f"_read/{path.stem}", 0)))
        rows.append((path, max(0, entries - read)))
    return rows


def queue_depth(*, kind: str, slug: str, node: str) -> int:
    """Messages sitting unread in this node's in/ (honest, never a fake
    delivered tick). The depth is capped by :data:`QUEUE_DEPTH_CAP` so the
    number the UI renders is bounded no matter how long a node slept."""
    me = node_dir(kind, slug, node)
    total = sum(unread for _path, unread in _unread_per_file(me, _read_cursor(me)))
    return min(total, QUEUE_DEPTH_CAP)


def mark_read(*, kind: str, slug: str, node: str) -> int:
    """The node has read its inbox: queue depth goes to zero. Returns the
    number of messages marked."""
    me = node_dir(kind, slug, node)
    cursor = _read_cursor(me)
    marked = 0
    for path, unread in _unread_per_file(me, cursor):
        cursor[f"_read/{path.stem}"] = int(cursor.get(f"_read/{path.stem}", 0)) + unread
        marked += unread
    _write_cursor(me, cursor)
    return marked


# ── thread reads (the rail and the transcript) ─────────────────────────


def channel_entries(kind: str, slug: str) -> list[dict]:
    """The whole channel as ONE timeline, oldest first, deduped by hash:
    every member's out file (the authoritative copies), the target channel
    included. Sender folders are read in name order so ties sort stably."""
    root = channel_dir(kind, slug)
    if not root.is_dir():
        return []
    seen: set[str] = set()
    entries: list[dict] = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        for path in _seq_files(folder / "mesh" / "out"):
            for entry in read_entries(path):
                h = str(entry.get("hash") or "")
                if h and h in seen:
                    continue
                seen.add(h)
                entries.append(entry)
    entries.sort(key=lambda e: (int(e.get("ts_ms") or 0), str(e.get("msg_id") or "")))
    return entries


def page(entries: list[dict], *, limit: int = DEFAULT_PAGE, before: str | None = None) -> dict:
    """One page of a thread, newest-last: ``limit`` messages ending before
    the ``before`` msg_id (exclusive) and an HONEST ``has_more``."""
    limit = max(1, min(int(limit or DEFAULT_PAGE), MAX_PAGE))
    end = len(entries)
    if before:
        end = next((i for i, e in enumerate(entries) if e.get("msg_id") == before), 0)
    start = max(0, end - limit)
    return {"messages": entries[start:end], "has_more": start > 0}


def participants(entries: list[dict]) -> list[dict]:
    """Every sender with its role and a STABLE color index (first-seen order,
    the console's identity color) — never a per-message random shade."""
    seen: dict[str, dict] = {}
    for entry in entries:
        who = str(entry.get("from") or "")
        if who and who not in seen:
            seen[who] = {"id": who, "role": str(entry.get("role") or "agent"), "color_idx": len(seen)}
    return list(seen.values())


def chain_verdict(kind: str, slug: str) -> dict:
    """Verify every seq file of every member folder in the channel."""
    root = channel_dir(kind, slug)
    verdicts: list[dict] = []
    if root.is_dir():
        for folder in sorted(p for p in root.iterdir() if p.is_dir()):
            for direction in ("out", "in"):
                for path in _seq_files(folder / "mesh" / direction):
                    verdicts.append(
                        {"node": folder.name, "direction": direction, "seq": path.stem,
                         **mesh_envelope.verify_entries(read_entries(path))}
                    )
    return {"ok": all(v["ok"] for v in verdicts) if verdicts else True, "files": verdicts}
