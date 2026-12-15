"""The mesh message envelope and its per-file hash chain (MESH-CHATS-FULL-PLAN §3).

One jsonl line, both channel kinds::

    {msg_id, ts_ms, channel, from, role, to, body, mentions[],
     in_reply_to, prev_hash, hash}

``hash = sha256(canonical_json(envelope_without_hash) + prev_hash)``

The chain is PER FILE: each ``<seq>.jsonl`` under a node's ``mesh/out`` or
``mesh/in`` starts at GENESIS and every line follows from the one before it.
A torn final line (a process killed mid-append) is dropped on read and the
chain still verifies up to the last complete line.

The same envelope and chain rule serve the target channel's file, so this
module is the ONE home for the shape (rule 4): the store, the API, the
mentions parser and the tests all import it.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid

GENESIS = "0" * 64
ROLES = ("leader", "agent", "operator")
#: `to` values that address the channel itself rather than one member
TO_CHANNEL = "channel"
TO_LEADER = "leader"
#: a body is one jsonl line; the cap keeps a file bounded per message.
#: Generous on purpose (2026-12-15): a message may carry attachments inline
#: (``[attachment: <name>]`` blocks with file text or an image data URL, the
#: console composer's own format), and the old 8000-char cut silently
#: amputated them. A body over the cap is REFUSED with an honest error by
#: :func:`make_envelope`'s callers' validation path (:func:`check_body`) —
#: never truncated.
BODY_CAP = 1_000_000


def check_body(body: str) -> str:
    """The body, validated: non-empty and under :data:`BODY_CAP`.

    Returns the text unchanged. Raises ``ValueError`` naming the actual and
    allowed sizes when it is over the cap — a silent cut loses the end of an
    attachment, so the only honest answer is a loud refusal.
    """
    text = str(body or "").strip()
    if not text:
        raise ValueError("a mesh message needs a body")
    if len(text) > BODY_CAP:
        raise ValueError(
            f"the mesh message is {len(text)} characters; the limit is {BODY_CAP} per message"
        )
    return text


def canonical(entry: dict) -> str:
    """Stable bytes for hashing: sorted keys, no whitespace, unicode kept."""
    return json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def entry_hash(prev: str, entry: dict) -> str:
    """The chain link: the entry's own fields (hash/prev_hash excluded)
    followed by its predecessor's hash."""
    payload = {k: v for k, v in entry.items() if k not in ("hash", "prev_hash")}
    return hashlib.sha256(f"{canonical(payload)}{prev}".encode()).hexdigest()


def new_msg_id() -> str:
    return uuid.uuid4().hex


def make_envelope(
    *,
    channel: str,
    sender: str,
    role: str,
    body: str,
    to: str = TO_CHANNEL,
    mentions: list[str] | None = None,
    in_reply_to: str | None = None,
    ts_ms: int | None = None,
    msg_id: str | None = None,
) -> dict:
    """A complete envelope MINUS the chain fields (the store adds those).

    Validation is loud: an unknown role or an empty body is a programming
    error at the caller, never a silently dropped message.
    """
    if role not in ROLES:
        raise ValueError(f"unknown mesh role {role!r} (one of {ROLES})")
    text = check_body(body)
    return {
        "msg_id": msg_id or new_msg_id(),
        "ts_ms": int(ts_ms if ts_ms is not None else time.time() * 1000),
        "channel": str(channel),
        "from": str(sender),
        "role": role,
        "to": str(to or TO_CHANNEL),
        "body": text,
        "mentions": list(mentions or []),
        "in_reply_to": in_reply_to or None,
    }


def chain(prev: str, envelope: dict) -> dict:
    """The stored line: the envelope plus prev_hash and hash."""
    return {**envelope, "prev_hash": prev, "hash": entry_hash(prev, envelope)}


def parse_line(line: str) -> dict | None:
    """One stored line → the envelope, or None for a torn/invalid line."""
    line = line.strip()
    if not line:
        return None
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    return entry if isinstance(entry, dict) and entry.get("hash") else None


def verify_entries(entries: list[dict]) -> dict:
    """Walk the chain. ``broken_at`` is the index of the first entry whose
    hash does not follow from its predecessor (None when intact)."""
    prev = GENESIS
    for index, entry in enumerate(entries):
        if entry.get("prev_hash") != prev or entry.get("hash") != entry_hash(prev, entry):
            return {"ok": False, "entries": len(entries), "broken_at": index}
        prev = entry["hash"]
    return {"ok": True, "entries": len(entries), "broken_at": None}
