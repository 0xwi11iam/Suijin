"""console_api · attachments — moved out of the one file, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

import base64

from fastapi import APIRouter, Body, HTTPException  # noqa: E402,F401
from fastapi.responses import JSONResponse  # noqa: E402,F401

import suijin.server.web.console_api as _facade  # the shared core + state

router = APIRouter()  # this domain's routes; assembled into the console router

@router.post("/api/console/sessions/{session_id}/files")
def session_files_upload(session_id: str, body: dict = Body(default={})):
    """Operator inbox: text files the agent may use however it wants."""
    meta = _facade._session_engagement_meta(session_id)
    if not meta:
        return JSONResponse({"error": "session not found"}, status_code=404)
    inbox = _facade._eng_dir(session_id) / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    saved: list[dict] = []
    existing = [str(x) for x in (meta.get("files") or [])]
    for item in (body.get("files") or [])[:20]:
        if not isinstance(item, dict):
            continue
        raw_name = _facade.Path(str(item.get("name") or "file.txt")).name
        name = _facade.re.sub(r"[^A-Za-z0-9._ -]+", "_", raw_name).strip(" .")[:80] or "file.txt"
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        if len(content.encode("utf-8")) > 1_000_000:
            return JSONResponse({"error": f"{name}: file is larger than 1 MB"}, status_code=400)
        if any(ord(ch) < 32 and ch not in "\n\r\t" for ch in content):
            return JSONResponse({"error": f"{name}: not plain text (control characters)"}, status_code=400)
        path = inbox / name
        counter = 2
        while path.exists():
            path = inbox / f"{_facade.Path(name).stem}-{counter}{_facade.Path(name).suffix}"
            counter += 1
        path.write_text(content, encoding="utf-8")
        saved.append({"name": path.name, "bytes": len(content.encode("utf-8"))})
        if path.name not in existing:
            existing.append(path.name)
    meta["files"] = existing
    meta["inbox"] = str(inbox)
    (_facade._eng_dir(session_id) / "engagement.json").write_text(_facade.json.dumps(meta, indent=2))
    # Make the inbox reachable from the agent's userland without copying.
    home = _facade._eng_dir(session_id) / "home"
    home.mkdir(parents=True, exist_ok=True)
    link = home / "inbox"
    if not link.exists():
        with _facade.contextlib.suppress(OSError):
            link.symlink_to("../inbox", target_is_directory=True)
    readme = inbox / "README.md"
    readme.write_text(
        "# Operator inbox\n\n"
        "These files were provided by the operator. Use them however the engagement needs — "
        "scope, credentials, templates, prior notes, or target material.\n\n"
        + "\n".join(f"- `{name}`" for name in existing)
        + "\n",
        encoding="utf-8",
    )
    _facade._rebuild_engagement_index(session_id)
    return {"files": saved, "all": existing}

@router.post("/api/console/sessions/{session_id}/uploads")
def session_uploads(session_id: str, body: dict = Body(default={})):
    """Uploads: store files, return their ids (UPLOADS-BOXES-PLAN phase 1).

    The message path then carries ``[{id, name, kind}]`` instead of the bodies;
    the AI reads them with ``read_attachment`` and is notified next turn.
    Every refusal is the store's own sentence, with the file's name in it."""
    from suijin.server.platform.lib import uploads

    meta = _facade._session_engagement_meta(session_id)
    if not meta:
        return JSONResponse({"error": "session not found"}, status_code=404)
    raw = body.get("files")
    if not isinstance(raw, list) or not raw:
        return JSONResponse({"error": "files must be a non-empty list of {name, mime?, content(base64)}"}, status_code=400)
    if len(raw) > uploads.MAX_PER_MESSAGE:
        return JSONResponse(
            {"error": f"at most {uploads.MAX_PER_MESSAGE} attachments ride one message (sent {len(raw)})"},
            status_code=400,
        )
    saved: list[dict] = []
    try:
        for item in raw:
            if not isinstance(item, dict):
                raise uploads.UploadError("each file must be an object {name, mime?, content(base64)}")
            content = item.get("content")
            if not isinstance(content, str) or not content.strip():
                raise uploads.UploadError(f"{item.get('name') or 'file'}: empty content")
            try:
                body_bytes = base64.b64decode(content, validate=True)
            except Exception:  # noqa: BLE001
                raise uploads.UploadError(f"{item.get('name') or 'file'}: content must be base64") from None
            row = uploads.save(str(item.get("name") or "file"), str(item.get("mime") or ""), body_bytes, scope=session_id)
            saved.append({
                "id": row["id"],
                "name": row["original_name"],
                "kind": "image" if row["mime"] in uploads.IMAGE_TYPES else "text",
            })
    except uploads.UploadError as error:
        return JSONResponse({"error": str(error)}, status_code=400)
    return {"files": saved}


__all__ = ['session_files_upload', 'session_uploads']
