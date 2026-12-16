"""console_api · tools_meta — moved out of misc_routes, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

import suijin.server.web.console_api as _facade  # the shared core + state

from fastapi import APIRouter, Body, HTTPException  # noqa: F401
from fastapi.responses import JSONResponse  # noqa: F401

router = APIRouter()  # this domain's routes; assembled into the console router

def _pack_icon(mid: str) -> str:
    d = _facade._TOOL_DOMAINS.get(mid) or (_facade._TOOL_DOMAINS.get(mid.split(".")[-1]) if "." in mid else "") or ""
    if not d:
        return ""
    if d == "local:sui":
        return "/favicon.png"
    if d.startswith("github/"):
        return f"/api/console/provider-icon/{d}"
    return f"/api/console/provider-icon/{d}"

def _pack_tools() -> dict[str, tuple[str, str, str]]:
    global _pack_tools_cache
    if _pack_tools_cache is None:
        import json as _json

        mapping: dict[str, tuple[str, str]] = {}
        roots = (_facade.Path(__file__).resolve().parents[2] / "modules",
                 _facade.Path(__file__).resolve().parents[2] / "addons")
        for root in roots:
            with _facade.contextlib.suppress(OSError):
                for mf in root.glob("*/manifest.json"):
                    with _facade.contextlib.suppress(Exception):
                        data = _json.loads(mf.read_text(errors="replace"))
                        pack = mf.parent.name
                        for t, spec in (data.get("tools") or {}).items():
                            desc = ""
                            if isinstance(spec, dict):
                                desc = str(spec.get("description") or "")
                            elif isinstance(spec, str):
                                desc = spec
                            mapping.setdefault(str(t), (pack, desc, str(data.get("name") or pack)))
        _pack_tools_cache = mapping
    return _pack_tools_cache

def _pack_of_tool(name: str) -> str:
    """Owning pack for a route tool: exact manifest match, else the longest
    pack id contained in the tool name (gobuster_dir → gobuster)."""
    mapping = _facade._pack_tools()
    if name in mapping:
        return mapping[name][0]
    nl = name.lower()
    best = ""
    for pid in {v[0] for v in mapping.values()}:
        if len(pid) > len(best) and pid in nl:
            best = pid
    return best

def _tool_icon(name: str) -> str:
    if not name:
        return ""
    d = _facade._TOOL_DOMAINS.get(name)
    if d is None:
        d = _facade._TOOL_DOMAINS.get(_facade._pack_of_tool(name), "")
    if not d:
        return ""
    if d == "local:sui":
        return "/favicon.png"
    return f"/api/console/provider-icon/{d}"

def _tool_label(name: str) -> str:
    """The curated casing map keyed by pack/module ids; tool names carry suffixes
    (gobuster_dir, crtsh_search) — the longest contained id wins, like _tool_icon.
    No curated entry: the owning pack's manifest display name (Gobuster, Nikto…)."""
    low = str(name).lower()
    best = ""
    for key in _facade._NAME_OVERRIDES:
        if (low == key or low.startswith(key + "_") or key + "_" in low or low == key.replace("_", "")) and len(key) > len(best):
            best = key
    if best:
        return _facade._NAME_OVERRIDES.get(best, "")
    owned = _facade._pack_tools().get(str(name))
    if owned and owned[2]:
        return owned[2]
    owner = _facade._pack_of_tool(str(name))
    if owner:
        for v in _facade._pack_tools().values():
            if v[0] == owner and v[2]:
                return v[2]
    return ""

@router.get("/api/console/tools")
def console_tools():
    tools = []
    with _facade.contextlib.suppress(Exception):
        from suijin.modules.tools.lib.dispatch import list_route_tools

        tools = [{"name": n, "description": f"Suijin tool: {n}",
                  "roles": ["worker", "planner"], "icon": _facade._tool_icon(n),
                  "label": _facade._tool_label(n)} for n in list_route_tools()]
    # Pack tools (gobuster, nikto, sqlmap, …) the AI dispatches through packs —
    # every one lands on the menu with its owning pack's icon.
    seen = {t["name"] for t in tools}
    for name, (pack, desc, _pname) in sorted(_facade._pack_tools().items()):
        if name in seen:
            continue
        seen.add(name)
        tools.append({"name": name, "description": desc or f"{pack} pack tool",
                      "roles": ["worker", "planner"], "icon": _facade._tool_icon(name),
                      "label": _facade._tool_label(name), "pack": pack})
    return {"roles": ["worker", "planner"], "tools": tools, "plugins": []}

__all__ = ['_pack_icon', '_pack_of_tool', '_pack_tools', '_tool_icon', '_tool_label', 'console_tools']
