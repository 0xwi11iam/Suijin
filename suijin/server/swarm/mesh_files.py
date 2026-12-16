"""Mesh files + read_mesh (UPLOADS-BOXES-PLAN phase 3).

A mesh message's body may name uploaded file ids (the uploads store)::

    Operator: notes-1a2b3c4d shot-9f8e7d6c Please check this file.

The body is never rewritten here — the ids already read naturally to the model,
and :func:`file_ids` is the one parser that finds them. :func:`resolve` turns
them into what the model can read (text always; an image block only when the
model reads pictures). :func:`read_mesh` is the housekeeping tool that reads
the mesh back: a channel's recent messages, a DM thread, or one message by id.
"""

from __future__ import annotations

import re
from pathlib import Path

#: An upload id: <slug>-<8 hex>[-n], bounded so a bare hash or a longer word never matches.
FILE_ID = re.compile(r"(?<![\w-])([a-z0-9][a-z0-9-]*?-[0-9a-f]{8}(?:-\d+)?)(?![\w-])")

#: How many messages a channel read returns by default, and at most.
DEFAULT_LIMIT = 10
MAX_LIMIT = 40


def file_ids(body: str) -> list[str]:
    """The uploaded file ids named in a mesh body, in order, deduped."""
    out: list[str] = []
    for match in FILE_ID.finditer(str(body or "")):
        fid = match.group(1)
        if fid not in out:
            out.append(fid)
    return out


def for_model(body: str) -> str:
    """The body as the model reads it. Unchanged: the ids are already legible."""
    return str(body or "")


def resolve(ids: list[str], reads_images: bool = True) -> list[dict]:
    """Each id resolved through the uploads store: {id, name, kind, ...} as
    uploads.read returns it, or {id, missing: True, note} when the id is unknown."""
    from suijin.server.platform.lib import uploads

    out: list[dict] = []
    for fid in ids:
        try:
            got = uploads.read(fid, reads_images=reads_images)
        except uploads.UploadError as error:
            out.append({"id": fid, "missing": True, "note": f"[{fid}: {error}]"})
            continue
        out.append({"id": fid, **got})
    return out


def _lines(entries: list[dict]) -> str:
    rows = []
    for entry in entries:
        who = str(entry.get("from") or "?")
        to = str(entry.get("to") or "")
        where = f" -> {to}" if to and to not in ("channel", "") else ""
        rows.append(f"[{who}{where}] {str(entry.get('body') or '').strip()}")
    return "\n".join(rows)


def read_mesh(args: dict, base: Path | None = None) -> str:
    """The read_mesh tool: verb = channel | dm | message.

    - channel: recent messages of one channel (``channel`` = <kind>:<slug>)
    - dm:      the thread between this node and one peer (``peer``); ``base`` is
               this node's mesh folder, resolved by the caller
    - message: one message by id (``id``)
    """
    from suijin.server.swarm import mesh_channels

    args = args or {}
    verb = str(args.get("verb") or "").strip().lower()
    if verb == "channel":
        thread = str(args.get("channel") or "").strip()
        if ":" not in thread:
            return "Error: read_mesh channel needs a channel like swarm:<slug> or target:<slug>."
        kind, slug = thread.split(":", 1)
        try:
            limit = max(1, min(int(args.get("limit") or DEFAULT_LIMIT), MAX_LIMIT))
        except (TypeError, ValueError):
            limit = DEFAULT_LIMIT
        entries = mesh_channels.channel_entries(kind.strip(), slug.strip())[-limit:]
        return _lines(entries) or "(no messages in that channel yet)"
    if verb == "dm":
        peer = str(args.get("peer") or "").strip()
        if not peer:
            return "Error: read_mesh dm needs the peer's id."
        if base is None:
            return "Error: read_mesh dm needs a node identity, and this session has no mesh folder."
        return _lines(_dm_entries(Path(base), peer)) or "(nothing in that thread yet)"
    if verb == "message":
        mid = str(args.get("id") or "").strip()
        if not mid:
            return "Error: read_mesh message needs the message id."
        for entry in _every_message():
            if str(entry.get("msg_id")) == mid:
                return _lines([entry])
        return f"No mesh message with id {mid}."
    return "Error: read_mesh verbs: channel <kind:slug>, dm <peer>, message <id>."


def _dm_entries(base: Path, peer: str) -> list[dict]:
    """One node's thread with a peer, as the disk really holds it: what the peer
    sent me (from its out/, before any drain, and from my in/) and what I sent it
    (my out/), deduped by msg_id, oldest first."""
    from suijin.server.swarm import mesh_channels

    me = str(base.name)
    peer_base = base.parent / peer
    sources = [
        (base / "mesh" / "in", lambda e: str(e.get("from")) == peer),
        (base / "mesh" / "out", lambda e: str(e.get("to")) == peer),
        (peer_base / "mesh" / "out", lambda e: str(e.get("from")) == peer and str(e.get("to")) == me),
    ]
    entries: list[dict] = []
    seen: set[str] = set()
    for folder, wanted in sources:
        for path in mesh_channels._seq_files(folder):
            for entry in mesh_channels.read_entries(path):
                if not wanted(entry):
                    continue
                key = str(entry.get("msg_id") or entry.get("hash") or "")
                if key in seen:
                    continue
                seen.add(key)
                entries.append(entry)
    entries.sort(key=lambda e: int(e.get("ts_ms") or 0))
    return entries



def _every_message() -> list[dict]:
    """Every channel's timeline, for a by-id lookup."""
    from suijin.server.swarm import mesh_channels

    out: list[dict] = []
    root = mesh_channels.channels_root()
    if not root.is_dir():
        return out
    for kind_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for slug_dir in sorted(p for p in kind_dir.iterdir() if p.is_dir()):
            out += mesh_channels.channel_entries(kind_dir.name, slug_dir.name)
    return out
