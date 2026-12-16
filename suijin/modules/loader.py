"""
suijin/modules/loader.py
========================
Scans every pack root for modular tool packs. The roots, in order:
  1. suijin/modules/            (the vendored packs that ship with the package)
  2. <workspace>/modules/       (the operator's own extension dir)
  3. ~/.suijin/modules/         (legacy read-only fallback)

Each pack is a folder containing:
  manifest.json — metadata (name, version, tools, dependencies)
  main.py       — tool implementations (auto-imported)
  skill.md      — AI usage instructions (indexed, fetched on demand)

The loader discovers all packs via discover_modules() and makes their tools
available via get_module_tools() and their skills via get_module_skills().
discover_modules() is re-entrant and publishes atomically (see its docstring).
"""

_loaded_modules: dict = {}
_module_tools: dict = {}
_module_skills: list = []

import importlib.util
import json
import sys
import threading
from pathlib import Path

# Scan generation + re-entrancy guard (audit 2026-12-02). Consumers that memoize
# registry-derived data compare against generation() instead of guessing.
_generation = 0
_scan_lock = threading.RLock()
_scan_state = threading.local()


def generation() -> int:
    """Monotonic counter, bumped by every completed pack scan."""
    return _generation



BASE_DIR = Path(__file__).resolve().parent.parent  # suijin/ root
# v4.1: packs are vendored INTO the module home (suijin/modules/<pack>/)
# plus the user extension dir. The legacy repo-level Modules/Tools tree
# is gone.
# v7.2 ALIGNMENT (2026-10-20): the user extension root derives from the
# WORKSPACE (config/modules) instead of the hardcoded ~/.suijin/modules —
# the hardcoded root is kept as a READ fallback so packs written before
# the alignment keep loading. Tests may monkeypatch PACK_ROOTS freely.


def _default_pack_roots() -> list[Path]:
    import contextlib

    roots = [BASE_DIR / "modules"]
    with contextlib.suppress(Exception):
        from suijin.modules.platform.lib.workspace import WORKSPACE_DIR

        if WORKSPACE_DIR:
            p = Path(WORKSPACE_DIR) / "modules"
            if p not in roots:
                roots.append(p)
    legacy = Path.home() / ".suijin" / "modules"
    if legacy not in roots:
        roots.append(legacy)
    return roots


PACK_ROOTS = _default_pack_roots()

# Recon profiles, container images, DNS records — defined inline


_verbose = False


def set_verbose(v: bool):
    global _verbose
    _verbose = v


# ── Centralized force-load helper ─────────────────────────────────────
# Many suijin modules need to import sibling .py files bypassing the
# installed package. This single helper replaces the 6 duplicate copies
# of importlib.util.spec_from_file_location scattered across the codebase.

# Canonical name -> module object. One instance per file, forever: the old
# behavior re-executed the file on every call, spawning split-brain
# instances (providers.py ran FIVE times, each with its own USAGE
# accumulator — "shares ONE instance" comments were false).
_local_cache: dict[str, object] = {}

# Search order: root first, then subdirs. The canonical name for caching
# is the resolved file's real import path (e.g. "suijin.modules.providers.lib"),
# so force-loaded and normally-imported modules share sys.modules.
SEARCH_DIRS = [BASE_DIR]  # v4.1: all subsystems live in modules/ — by-name loads go through CANONICAL_ALIASES

# v4.1 clean break: names whose old files are gone map straight to their
# canonical module homes (dynamic load == normal import, always).
CANONICAL_ALIASES = {
    "providers": "suijin.modules.providers.lib",
    "audit": "suijin.modules.platform.lib.security.audit",
    "oracle": "suijin.modules.redteam.lib.intel.oracle",
    "knowledge_graph": "suijin.modules.redteam.lib.intel.knowledge_graph",
}


def load_local_module(mod_name: str):
    """Import a sibling .py by name, searching suijin/ root and subdirs.

    Contract (Phase 0, item 3):
      - returns the SAME module object on every call for a given file
      - when the file maps to a real package module, the sys.modules entry
        IS that module (dynamic load == normal import)
      - raises ModuleNotFoundError (clear, catchable) when nothing matches
    """
    import importlib.util

    if mod_name in CANONICAL_ALIASES:
        return __import__(CANONICAL_ALIASES[mod_name], fromlist=["_"])

    for search in SEARCH_DIRS:
        path = search / f"{mod_name}.py"
        if not path.exists():
            continue
        # Canonical import path: suijin/<rel>.py -> suijin.<rel with dots>
        try:
            rel = path.resolve().relative_to(BASE_DIR.resolve()).with_suffix("")
            canonical = "suijin." + ".".join(rel.parts)
        except ValueError:
            canonical = f"suijin_local.{mod_name}"
        cached = sys.modules.get(canonical)
        if cached is not None:
            return cached
        spec = importlib.util.spec_from_file_location(canonical, str(path))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[canonical] = mod  # register BEFORE exec (self-import safety)
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            sys.modules.pop(canonical, None)
            raise
        return mod
    raise ModuleNotFoundError(
        f"suijin module '{mod_name}' not found in any search dir ({', '.join(str(d.name) for d in SEARCH_DIRS)})"
    )


def discover_modules() -> None:
    """Scan the pack roots (vendored suijin/modules + ~/.suijin/modules) and load tool packs.

    A pack = a directory with manifest.json (+ main.py / skill.md).

    RE-ENTRANT, ATOMIC (audit 2026-12-02). The old body emptied the three
    registries in place and then refilled them, so a scan triggered by a reader
    while another scan was running — the catalog builder did exactly that,
    hundreds of times per prompt — left the registries empty on unwind, and
    every concurrent reader saw a half-built toolbar. The build now happens in
    fresh objects and is published in one assignment; a nested call returns
    immediately.
    """
    global _loaded_modules, _module_tools, _module_skills, _generation

    if getattr(_scan_state, "active", False):
        return
    with _scan_lock:
        if getattr(_scan_state, "active", False):
            return
        _scan_state.active = True
        try:
            modules: dict = {}
            tools: dict = {}
            skills: list = []

            total_modules = 0
            total_tools = 0
            total_skills = 0

            pack_dirs: list[Path] = []
            seen: set[str] = set()
            for root in PACK_ROOTS:
                if not root.is_dir():
                    continue
                for folder in sorted(root.iterdir()):
                    if not folder.is_dir() or folder.name.startswith((".", "__pycache__")):
                        continue
                    if folder.name in seen:
                        continue  # vendored copy wins over a user dir of the same name
                    if (folder / "manifest.json").exists():
                        pack_dirs.append(folder)
                        seen.add(folder.name)

            for folder in pack_dirs:
                manifest_path = folder / "manifest.json"
                try:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                # Optional (additive) manifest fields — documented in context.md:
                #   platforms     ["macos","linux","kali","windows"] — where the
                #                 pack runs; the doctor skips deps of packs that
                #                 don't support the host OS
                #   prereqs       ["go","gem","pip"] — runtimes its tools need
                #   tool_install  {tool: {platforms, prereqs, install, verify}} —
                #                 install metadata for the pack's dependencies,
                #                 merged into the tool manifest (box + doctor)
                # Unknown fields are carried through untouched (no schema gate).

                key = folder.name
                modules[key] = {"manifest": manifest, "tools": {}, "skill": ""}

                py_file = folder / "main.py"
                tools_found = 0
                if py_file.exists():
                    try:
                        mod = _force_load_module(f"suijin_pack.{folder.name}", str(py_file))
                        for tool_name in manifest.get("tools") or {}:
                            func = getattr(mod, tool_name, None)
                            if callable(func):
                                if tool_name in tools and tools[tool_name] is not func:
                                    # collision: sorted() order means the LATER pack wins —
                                    # that used to shadow SILENTLY (the openapi/graphql ×2)
                                    import logging as _lg

                                    _lg.getLogger("suijin").warning(
                                        f"tool '{tool_name}' declared by multiple packs — {key} shadows the previous one"
                                    )
                                tools[tool_name] = func
                                modules[key]["tools"][tool_name] = func
                                tools_found += 1
                    except Exception as e:
                        if _verbose:
                            print(f"[ModuleLoader] FAILED {key}: {e}")
                        continue

                skill_path = folder / "skill.md"
                if skill_path.exists():
                    try:
                        skill_text = skill_path.read_text(encoding="utf-8", errors="ignore")
                        modules[key]["skill"] = skill_text
                        skills.append((manifest.get("name", key), skill_text))
                    except Exception:  # noqa: BLE001 - a skill that fails to read is listed without its text
                        pass

                if tools_found > 0 or modules[key]["skill"]:
                    total_modules += 1
                    total_tools += tools_found
                    if modules[key]["skill"]:
                        total_skills += 1

            # PUBLISH: one assignment, no half-built window.
            _loaded_modules, _module_tools, _module_skills = modules, tools, skills
            _generation += 1
            if _verbose and total_modules > 0:
                print(f"[ModuleLoader] {total_modules} modules ({total_tools} tools, {total_skills} skills)")
        finally:
            _scan_state.active = False



def _force_load_module(module_name, file_path):
    """Import a Python file as a module by path."""
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def get_module_tools():
    """Return dict of {tool_name: callable} from all loaded modules.

    Call discover_modules() first. Tolerates the undiscovered state
    (returns {} instead of NameError — route_tool must work pre-boot).
    """
    return dict(globals().get("_module_tools") or {})


def get_module_skills():
    """Return merged skill documentation from all loaded modules.

    Returns a string suitable for injection into the system prompt.
    Call discover_modules() first. Tolerates the undiscovered state
    (returns {} instead of NameError — route_tool must work pre-boot).
    """
    if not _module_skills:
        return ""
    parts = []
    for mod_name, skill_text in _module_skills:
        parts.append(f"## Module: {mod_name}\n{skill_text}\n")
    return "\n".join(parts)


def get_loaded_modules():
    """Return a summary of all loaded modules."""
    return dict(_loaded_modules)
