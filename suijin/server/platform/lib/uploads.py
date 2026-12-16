"""Uploads — one store, one manifest, ids on the wire (UPLOADS-BOXES-PLAN, phase 1).

Every uploaded file lands in ``<workspace>/uploads/`` (``.suijin/uploads`` on
the real home; a QA home keeps its own) under the id ``<slug>-<short-hash>``:

- the BODY on disk keeps its human name (``notes.txt``); a second file of that
  name becomes ``notes-2.txt`` and a NEW id — nothing is ever overwritten
- a manifest row per upload records id, original name, mime, bytes, sha256,
  uploaded-at, the scope (session id) and the path
- the manifest is written atomically (temp file + ``os.replace``) under one
  lock, so concurrent uploads never lose a row and a crash mid-write never
  leaves half a manifest

The MESSAGE carries ``[{id, name, kind}]``, not the file bodies: the AI reads
contents through the housekeeping ``read_attachment <id>`` tool, and the
next-turn notification (:func:`take_notification`) tells it what arrived.

Sanitization is the door's job, and every refusal is a SENTENCE
(``UploadError``), never a silent skip: the name (no traversal, no control
characters), the content (text must be UTF-8; an image must actually decode
as one, whatever the client's MIME header claims), and the type allowlist.
Caps: 10 files per message, 10 MB per file.
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

#: One file's ceiling (operator: 10 MB).
MAX_FILE_BYTES = 10 * 1024 * 1024
#: Files riding one message (operator: 10).
MAX_PER_MESSAGE = 10

#: Raster image types the reader understands (the same families as the chat
#: attachment kinds). Anything else picture-shaped is refused by name.
IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp")

_LOCK = threading.Lock()
_MANIFEST = "manifest.json"
_PENDING = "pending-notifications.json"
_GENERAL = "pending-general.json"


class UploadError(ValueError):
    """An upload cannot be accepted as sent. The message is the sentence shown."""


def _workspace() -> Path:
    from suijin.server.platform.lib.workspace import WORKSPACE_DIR

    return Path(WORKSPACE_DIR)


def _uploads_dir() -> Path:
    d = _workspace() / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read_manifest() -> dict:
    path = _uploads_dir() / _MANIFEST
    if not path.is_file():
        return {}
    with contextlib.suppress(Exception):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    return {}


def _write_json_atomic(path: Path, data: dict) -> None:
    """Temp file in the same directory, then one os.replace: readers see the
    old file or the new one, never a partial write."""
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _safe_name(raw: str) -> str:
    """The client's name, validated. Raises when it could not be a single,
    harmless file name; the original is kept for the manifest."""
    name = str(raw or "").strip()
    if not name:
        raise UploadError("the file name is empty")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise UploadError(f"the file name {name!r} carries control characters")
    if "/" in name or "\\" in name or ".." in Path(name).parts or name in (".", ".."):
        raise UploadError(f"the file name {name!r} is a path, not a name (traversal is refused)")
    if not re.search(r"[A-Za-z0-9]", Path(name).stem):  # " . . " is no name at all
        raise UploadError(f"the file name {name!r} has no usable characters")
    return name


def _disk_stem(name: str) -> str:
    """The safe on-disk form of a name: letters, digits, dot, dash, underscore."""
    path = Path(name)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", path.stem).strip("-.")[:80] or "file"
    suffix = re.sub(r"[^A-Za-z0-9.]+", "", path.suffix)[:20]
    return stem + suffix


def _slug(name: str) -> str:
    stem = Path(name).stem.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", stem).strip("-")[:40]
    return slug or "file"


def _disk_name(name: str, taken) -> str:
    """The safe name, suffixed until free: notes.txt → notes-2.txt."""
    path = Path(_disk_stem(name))
    candidate = path.name
    counter = 2
    while candidate in taken:
        candidate = f"{path.stem}-{counter}{path.suffix}"
        counter += 1
    return candidate


def _mime_of(name: str, declared: str) -> str:
    declared = str(declared or "").split(";")[0].strip().lower()
    if declared:
        return declared
    import mimetypes

    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _check_text(name: str, body: bytes) -> str:
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError as error:
        raise UploadError(f"{name}: text must be UTF-8 (byte {error.start:#x} is not)") from error


def _check_image(name: str, body: bytes, mime: str) -> None:
    """The MIME header is the client's word; the bytes decide. Decode, and
    require a raster format the reader understands."""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(body)) as image:
            image.verify()
        with Image.open(io.BytesIO(body)) as image:
            fmt = (image.format or "").lower()
    except Exception as error:  # noqa: BLE001 — any decode failure is the same refusal
        raise UploadError(f"{name}: not a decodable image ({type(error).__name__})") from error
    if fmt not in ("png", "jpeg", "webp", "gif", "bmp"):
        raise UploadError(f"{name}: image format {fmt or 'unknown'} is not supported")


def save(name: str, mime: str, body: bytes, *, scope: str) -> dict:
    """Store one uploaded file: validate, write the body, append the manifest
    row atomically, queue the next-turn notification. Returns the row."""
    name = _safe_name(name)
    if not isinstance(body, (bytes, bytearray)) or not body:
        raise UploadError(f"{name}: the file is empty")
    body = bytes(body)
    if len(body) > MAX_FILE_BYTES:
        raise UploadError(f"{name}: the file is larger than 10 MB ({len(body):,} bytes)")
    mime = _mime_of(name, mime)
    if mime in IMAGE_TYPES:
        _check_image(name, body, mime)
    elif mime.startswith("text/") or mime in ("application/json", "application/xml", "application/yaml"):
        _check_text(name, body)
    else:
        raise UploadError(f"{name}: {mime} is not a supported attachment type (images and text only)")
    import hashlib

    sha = hashlib.sha256(body).hexdigest()
    with _LOCK:
        manifest = _read_manifest()
        d = _uploads_dir()
        disk_name = _disk_name(name, {Path(r.get("path") or "").name for r in manifest.values()})
        base_id = f"{_slug(name)}-{sha[:8]}"
        file_id = base_id
        counter = 2
        while file_id in manifest:  # the same bytes a second time: still a new row
            file_id = f"{base_id}-{counter}"
            counter += 1
        path = d / disk_name
        path.write_bytes(body)
        row = {
            "id": file_id,
            "original_name": name,
            "mime": mime,
            "bytes": len(body),
            "sha256": sha,
            "uploaded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "scope": str(scope or ""),
            "path": str(path),
        }
        try:
            manifest[file_id] = row
            _write_json_atomic(d / _MANIFEST, manifest)
        except OSError as error:
            path.unlink(missing_ok=True)  # no orphan body without its row
            raise UploadError(f"{name}: could not record the upload ({error.strerror or error})") from error
        pending = _read_pending(d)
        pending.setdefault(str(scope or ""), []).append(
            {"id": file_id, "name": name, "kind": "image" if mime in IMAGE_TYPES else "text"}
        )
        _write_json_atomic(d / _PENDING, pending)
    return row


def check_batch(items: list[dict]) -> None:
    """At most MAX_PER_MESSAGE attachments ride one message."""
    if len(items or []) > MAX_PER_MESSAGE:
        raise UploadError(f"at most {MAX_PER_MESSAGE} attachments ride one message (sent {len(items)})")


# ── reading back ──────────────────────────────────────────────────────────


def _row(file_id: str) -> dict:
    row = _read_manifest().get(str(file_id or ""))
    if not isinstance(row, dict):
        raise UploadError(f"no uploaded file with id {file_id!r}")
    return row


def _body(row: dict) -> bytes:
    """The file's bytes, refusing any path that escapes the uploads dir (a
    tampered manifest must not become an arbitrary file reader)."""
    d = _uploads_dir().resolve()
    path = Path(str(row.get("path") or "")).resolve()
    if d != path.parent:
        raise UploadError(f"{row.get('id')}: its stored path is outside the uploads folder")
    if not path.is_file():
        raise UploadError(f"{row.get('id')}: the file is gone from disk")
    return path.read_bytes()


def read(file_id: str, *, reads_images: bool = True) -> dict:
    """One uploaded file for the model: text as words always; an image as its
    image block when the model reads pictures, else a labeled note (the model
    still learns WHAT arrived and can ask for its text form)."""
    row = _row(file_id)
    body = _body(row)
    name = str(row.get("original_name") or "file")
    mime = str(row.get("mime") or "")
    if mime in IMAGE_TYPES:
        if reads_images:
            return {
                "kind": "image",
                "name": name,
                "block": {
                    "type": "image",
                    "mediaType": mime,
                    "data": base64.b64encode(body).decode("ascii"),
                    "name": name,
                },
            }
        return {"kind": "image", "name": name, "block": None, "note": f"[an image was attached: {name}]"}
    return {"kind": "text", "name": name, "text": body.decode("utf-8", errors="replace")}


# ── the next-turn notifications ──────────────────────────────────────────
# Two classes, one delivery: an OPERATOR UPLOAD (the ids to read) and the
# GENERAL mesh note (a message or DM arrived). Both are backend context for
# the recipient's next turn, never UI chrome, and each is delivered once.


def _read_pending(d: Path) -> dict:
    path = d / _PENDING
    if not path.is_file():
        return {}
    with contextlib.suppress(Exception):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    return {}


def queue_general(scope: str, text: str) -> None:
    """Queue one general notification (a mesh message or DM) for ``scope``'s next turn."""
    with _LOCK:
        d = _uploads_dir()
        pending = _read_general(d)
        pending.setdefault(str(scope or ""), []).append(str(text or ""))
        _write_json_atomic(d / _GENERAL, pending)


def _read_general(d: Path) -> dict:
    path = d / _GENERAL
    if not path.is_file():
        return {}
    with contextlib.suppress(Exception):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    return {}


def take_general_notification(scope: str) -> dict | None:
    """The general notifications for ``scope`` since the last turn, as ONE note
    (delivered once). None when there are none."""
    with _LOCK:
        d = _uploads_dir()
        pending = _read_general(d)
        lines = pending.pop(str(scope or ""), None)
        if lines is not None:
            _write_json_atomic(d / _GENERAL, pending)
    if not lines:
        return None
    return {"text": "\n".join(lines)}


def take_notification(scope: str) -> dict | None:
    """The uploads made for ``scope`` since the last turn, as ONE notification
    block (delivered once): the sentence the agent reads plus the item list."""
    with _LOCK:
        d = _uploads_dir()
        pending = _read_pending(d)
        items = pending.pop(str(scope or ""), None)
        if items is not None:
            _write_json_atomic(d / _PENDING, pending)
    if not items:
        return None
    ids = ", ".join(str(i.get("id")) for i in items)
    return {
        "text": (
            "Operator has uploaded the following attachments, file ids: "
            f"{ids}. Read any of them with read_attachment <id>."
        ),
        "items": items,
    }
