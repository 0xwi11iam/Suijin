"""console_api · skills_plugins — moved out of the one file, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException  # noqa: E402,F401
from fastapi.responses import JSONResponse  # noqa: E402,F401

import suijin.server.web.console_api as _facade  # the shared core + state

router = APIRouter()  # this domain's routes; assembled into the console router

def _module_items() -> list[dict]:
    """Every installed suijin module as a PluginItem. Real enable state
    from the module manager, name/description enriched from each pack's
    manifest.json (the manager's own description field is empty)."""
    with _facade.contextlib.suppress(Exception):
        from suijin.modules.manager import list_modules, module_info

        items = []
        for m in list_modules():
            enabled = bool(m.get("enabled"))
            mid = str(m.get("id"))
            desc = str(m.get("description") or "")
            with _facade.contextlib.suppress(Exception):
                source = module_info(mid).get("source")
                manifest = _facade.Path(str(source)) / "manifest.json"
                if manifest.is_file():
                    data = _facade.json.loads(manifest.read_text(errors="replace"))
                    desc = str(data.get("description") or desc)
            # The manual conventions map wins LAST — the manifest's sloppy
            # casing ("Jwtlab", "Bugscope") must never leak back onto the panel.
            name = _facade._NAME_OVERRIDES.get(mid, mid)
            items.append({
                "id": mid, "kind": "plugin",
                "name": name, "version": str(m.get("version") or "1.0"),
                "description": desc,
                "capabilities": [str(x) for x in (m.get("permissions") or [])],
                "signature": "verified", "error": None,
                "tier": str(m.get("tier") or ""),
                "state": "enabled" if enabled else "installed",
                "loaded": enabled, "icon": _facade._pack_icon(mid),
            })
        return items
    return []

@router.get("/api/console/plugins")
def plugins():
    # Core-tier modules (platform/tools/agent/console) are boot-required and
    # cannot be disabled — they never appear on the operator's panel at all.
    items = [p for p in _facade._module_items() if p.get("tier") != "core"]
    enabled = [p["id"] for p in items if p["loaded"]]
    tools: list[dict] = []
    with _facade.contextlib.suppress(Exception):
        from suijin.modules.tools.lib.dispatch import list_route_tools

        tools = [{"name": n, "description": f"Suijin tool: {n}"} for n in list(list_route_tools())[:12]]
    return {"executionProfile": "local",
            "registry": {"url": "vendored modules", "available": True, "error": None},
            "items": items, "deferred": [],
            "host": {"loadedPluginIds": enabled, "tools": tools}}

@router.post("/api/console/plugins/enable")
def plugins_enable(body: dict = Body(default={})):
    return _facade._module_action("enable", str(body.get("id") or ""))

@router.post("/api/console/plugins/disable")
def plugins_disable(body: dict = Body(default={})):
    return _facade._module_action("disable", str(body.get("id") or ""))

@router.post("/api/console/plugins/install")
def plugins_install(body: dict = Body(default={})):
    return _facade._module_action("install", str(body.get("id") or ""))

@router.post("/api/console/plugins/run")
def plugins_run(body: dict = Body(default={})):
    return _facade._module_action("run", str(body.get("id") or ""))

def _skills_mounts() -> list[dict]:
    """Mounted skill folders (read-only sources) persisted beside the library."""
    p = _facade._skills_root().parent / "skills-mounts.json"
    with _facade.contextlib.suppress(Exception):
        data = _facade.json.loads(p.read_text(errors="replace"))
        if isinstance(data, list):
            return [{"id": m.get("id") or "", "path": m.get("path") or ""} for m in data if isinstance(m, dict) and m.get("path")]
    return []

def _skills_mounts_save(mounts: list[dict]) -> None:
    p = _facade._skills_root().parent / "skills-mounts.json"
    with _facade.contextlib.suppress(OSError):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(_facade.json.dumps(mounts, indent=1))

def _skill_frontmatter(content: str) -> dict:
    """Parse the frontmatter head of a SKILL.md (name/description/version/
    category/tags). Tolerant: some imported skills carry license comment
    lines BEFORE the --- block, so search for the first block in the head."""
    out: dict = {}
    m = _facade.re.search(r"(?:^|\r?\n)---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)", content[:4000])
    if not m:
        return out
    lines = m.group(1).splitlines()
    collecting_tags = False
    tags: list[str] = []
    for line in lines:
        if collecting_tags:
            tm = _facade.re.match(r"^\s*-\s*(.+)$", line)
            if tm:
                tags.append(tm.group(1).strip().strip('"').strip("'"))
                continue
            collecting_tags = False
        lm = _facade.re.match(r"^(name|description|version|category|author|tags):\s*(.*)$", line.strip())
        if lm:
            if lm.group(1) == "tags":
                collecting_tags = True
                if lm.group(2).strip():
                    tags = [t.strip() for t in lm.group(2).split(",") if t.strip()]
            else:
                out[lm.group(1)] = lm.group(2).strip().strip('"').strip("'")
    if tags:
        out["tags"] = tags
    return out

def _skill_files(folder: _facade.Path) -> list[dict]:
    files: list[dict] = []
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            with _facade.contextlib.suppress(OSError):
                files.append({"path": str(p.relative_to(folder)), "size": p.stat().st_size})
    return files[:256]

def _skill_folder(skill_id: str) -> _facade.Path | None:
    """Locate a skill folder by id across the library and mounted roots."""
    if not _facade._SKILL_ID_RE.fullmatch(skill_id):
        return None
    folder = _facade._skills_root() / skill_id
    if (folder / "SKILL.md").is_file():
        return folder
    for mount in _facade._skills_mounts():
        candidate = _facade.Path(mount["path"]) / skill_id
        if (candidate / "SKILL.md").is_file():
            return candidate
    return None

@router.get("/api/skills")
def skills_list():
    root = _facade._skills_root()
    out: list[dict] = []
    if root.is_dir():
        for folder in sorted(root.iterdir()):
            if folder.is_dir():
                rec = _facade._skill_record(folder)
                if rec:
                    out.append(rec)
    for mount in _facade._skills_mounts():
        mroot = _facade.Path(mount["path"])
        if mroot.is_dir():
            for folder in sorted(mroot.iterdir()):
                if folder.is_dir():
                    rec = _facade._skill_record(folder, scope="mounted")
                    if rec and not any(x["id"] == rec["id"] for x in out):
                        out.append(rec)
    out.sort(key=lambda r: r["name"].lower())
    return {"skills": out, "mounts": _facade._skills_mounts(), "diagnostics": [], "workspacePath": str(root)}

@router.get("/api/skills/{skill_id}")
def skill_detail(skill_id: str):
    folder = _facade._skill_folder(skill_id)
    if not folder:
        return JSONResponse({"error": "skill not found"}, status_code=404)
    rec = _facade._skill_record(folder, scope="workspace" if folder.parent == _facade._skills_root() else "mounted") or {}
    content = ""
    with _facade.contextlib.suppress(OSError):
        content = (folder / "SKILL.md").read_text(errors="replace")
    return {"skill": {**rec, "id": skill_id, "content": content,
                      "files": _facade._skill_files(folder), "source": str(folder / "SKILL.md")}}

@router.post("/api/skills")
def skill_create(body: dict = Body(default={})):
    content = str(body.get("content") or "").strip()
    if not content:
        return JSONResponse({"error": "content required"}, status_code=400)
    fm = _facade._skill_frontmatter(content)
    base = _facade.re.sub(r"[^a-z0-9]+", "-", str(fm.get("name") or "skill").lower()).strip("-")[:48] or "skill"
    root = _facade._skills_root()
    with _facade.contextlib.suppress(OSError):
        root.mkdir(parents=True, exist_ok=True)
    slug, n = base, 2
    while (_facade._skills_root() / slug).exists():
        slug = f"{base}-{n}"
        n += 1
    folder = root / slug
    with _facade.contextlib.suppress(OSError):
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(content)
    rec = _facade._skill_record(folder)
    if not rec:
        return JSONResponse({"error": "could not write skill"}, status_code=500)
    return {"skill": rec}

@router.post("/api/skills/import")
def skill_import(body: dict = Body(default={})):
    import base64

    bundle = body.get("bundle") if isinstance(body.get("bundle"), dict) else body
    files = bundle.get("files") or []
    name = str(bundle.get("name") or "imported")
    slug = _facade.re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48] or "imported"
    root = _facade._skills_root()
    with _facade.contextlib.suppress(OSError):
        root.mkdir(parents=True, exist_ok=True)
    s, n = slug, 2
    while (root / s).exists():
        s = f"{slug}-{n}"
        n += 1
    folder = root / s
    with _facade.contextlib.suppress(OSError):
        folder.mkdir(parents=True)
    for f in files[:256]:
        if not isinstance(f, dict):
            continue
        rel = str(f.get("path") or "")
        if not rel or ".." in rel:
            continue
        with _facade.contextlib.suppress(Exception):
            dest = folder / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(base64.b64decode(str(f.get("content") or "")))
    if not (folder / "SKILL.md").is_file():
        with _facade.contextlib.suppress(OSError):
            (folder / "SKILL.md").write_text(f"---\nname: \"{s}\"\ndescription: \"Imported skill\"\n---\n\nImported skill.\n")
    rec = _facade._skill_record(folder)
    if not rec:
        return JSONResponse({"error": "could not write skill"}, status_code=500)
    return {"skill": rec}

@router.put("/api/skills/{skill_id}")
def skill_save(skill_id: str, body: dict = Body(default={})):
    folder = _facade._skill_folder(skill_id)
    if not folder or folder.parent != _facade._skills_root():
        return JSONResponse({"error": "skill not found or read-only"}, status_code=404)
    content = str(body.get("content") or "")
    if not content.strip():
        return JSONResponse({"error": "content required"}, status_code=400)
    with _facade.contextlib.suppress(OSError):
        (folder / "SKILL.md").write_text(content)
    rec = _facade._skill_record(folder) or {}
    return {"skill": {**rec, "id": skill_id}}

@router.post("/api/skills/{skill_id}/copy")
def skill_copy(skill_id: str, body: dict = Body(default={})):
    folder = _facade._skill_folder(skill_id)
    if not folder:
        return JSONResponse({"error": "skill not found"}, status_code=404)
    content = str(body.get("content") or "")
    if not content.strip():
        with _facade.contextlib.suppress(OSError):
            content = (folder / "SKILL.md").read_text(errors="replace")
    root = _facade._skills_root()
    slug, n = f"{skill_id}-custom", 2
    while (root / slug).exists():
        slug = f"{skill_id}-custom-{n}"
        n += 1
    new_folder = root / slug
    with _facade.contextlib.suppress(OSError):
        new_folder.mkdir(parents=True)
        (new_folder / "SKILL.md").write_text(content)
    rec = _facade._skill_record(new_folder)
    if not rec:
        return JSONResponse({"error": "could not write skill"}, status_code=500)
    return {"skill": rec}

@router.get("/api/skills/{skill_id}/export")
def skill_export(skill_id: str):
    import base64

    from fastapi import Response

    folder = _facade._skill_folder(skill_id)
    if not folder:
        return Response(status_code=404)
    files = []
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            with _facade.contextlib.suppress(OSError):
                files.append({"path": str(p.relative_to(folder)), "encoding": "base64",
                              "content": base64.b64encode(p.read_bytes()).decode()})
    bundle = {"format": "agent-skill", "version": 1, "name": skill_id, "files": files}
    return Response(_facade.json.dumps(bundle), media_type="application/json",
                    headers={"Content-Disposition": f"attachment; filename=\"{skill_id}.skill.json\""})

@router.post("/api/skills/mounts")
def skills_mount_add(body: dict = Body(default={})):
    path = str(body.get("path") or "").strip()
    folder = _facade.Path(path).expanduser()
    if not path or not folder.is_dir():
        return JSONResponse({"error": "folder does not exist"}, status_code=400)
    mounts = _facade._skills_mounts()
    entry = {"id": _facade.re.sub(r"[^a-z0-9]+", "-", folder.name.lower()).strip("-")[:48] or "mount", "path": str(folder)}
    if any(m["path"] == entry["path"] for m in mounts):
        return {"mount": entry}
    mounts.append(entry)
    _facade._skills_mounts_save(mounts)
    return {"mount": entry}

@router.delete("/api/skills/mounts/{mount_id}")
def skills_mount_remove(mount_id: str):
    mounts = [m for m in _facade._skills_mounts() if m["id"] != mount_id]
    _facade._skills_mounts_save(mounts)
    return {"ok": True}


__all__ = ['_module_items', '_skill_files', '_skill_folder', '_skill_frontmatter', '_skills_mounts', '_skills_mounts_save', 'plugins', 'plugins_disable', 'plugins_enable', 'plugins_install', 'plugins_run', 'skill_copy', 'skill_create', 'skill_detail', 'skill_export', 'skill_import', 'skill_save', 'skills_list', 'skills_mount_add', 'skills_mount_remove']
