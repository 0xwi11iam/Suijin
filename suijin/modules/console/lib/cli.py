"""Suijin command-line entry point.

`suijin`                 -> launch the classic Rich TUI
`suijin doctor`          -> verify the environment is ready
`suijin status`          -> one-page system summary
`suijin selftest`        -> offline smoke test (no network, no keys)
`suijin version`         -> release / python / package details
`suijin env`             -> API key presence (names only)
`suijin tools`           -> all agent tools + availability
`suijin modules`         -> loaded module packs
`suijin skills`          -> agent-editable skills
`suijin config show`     -> effective config (secrets redacted)
`suijin config validate` -> Pydantic validation of both configs
`suijin workspace`       -> workspace layout + usage + symlink health
`suijin reports`         -> engagement reports
`suijin sessions`        -> saved sessions
`suijin labs`            -> built-in vulnerable labs with ports
`suijin pull kb ...`     -> build/inspect the offline knowledge base

Every subcommand is non-interactive and scriptable (exit 0 = healthy).
"""

import argparse
import contextlib
import importlib
import json
import os
import socket
import sys
import time
from pathlib import Path

# Make the repo root importable so `from suijin import ...` works regardless of
# where this script lives (source checkout or installed into ~/.suijin/repo).
_pkg_parent = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
)  # lib/console/modules/suijin/repo
if _pkg_parent not in sys.path:
    sys.path.insert(0, _pkg_parent)

# Single source of truth: suijin/version.json (via the package __init__).
from suijin.modules.platform.lib.workspace import artifact_dir as _ad  # noqa: E402 — console surface (boundary-exempt)

VERSION = None  # patchable seam; resolved lazily


def _ver():
    v = globals().get("VERSION")
    if v is not None:
        return v
    from suijin import __version__ as _v

    return _v


_PKG_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)  # suijin/ package

REQUIRED_BINARIES = ["nmap", "gobuster", "feroxbuster", "john", "curl"]
# OPTIONAL_BINARIES retired: the sweep below checks EVERY dependency the
# loaded packs declare (vendored + user ~/.suijin/modules) — the hardcoded
# list went stale the moment a new pack landed.
CORE_IMPORTS = ["rich", "flask", "flask_cors", "langgraph", "pydantic", "requests", "urllib3"]
LAB_PORT = 5906


def _ok(name, detail=""):
    return ("PASS", name, detail)


def _warn(name, detail=""):
    return ("WARN", name, detail)


def _fail(name, detail=""):
    return ("FAIL", name, detail)


def run_doctor() -> int:
    from suijin.modules.platform.lib.runtime import init_runtime
    from suijin.modules.tools.lib.availability import install_hint, which_any

    init_runtime()
    rows = []
    critical = 0

    # Python version
    py = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 10):
        rows.append(_ok("python", py))
    else:
        rows.append(_fail("python", f"{py} (need 3.10+)"))
        critical += 1

    # INSTALL SHADOWING — the 2026-10-02 incident: three stale `pip install
    # --user` copies outranked the real launcher in PATH, so the operator
    # ran a months-old snapshot while every fix "verified" against the
    # live tree. Doctor now answers the question that burned a whole day:
    # WHICH suijin actually runs, and is it this one?
    try:
        import shutil as _sh
        import subprocess as _sp

        _here = str(Path(__file__).resolve().parents[4])  # <repo> root (cli.py is 4 deep)
        _winner = _sh.which("suijin") or ""
        with contextlib.suppress(Exception):
            _ap = _sp.run(["bash", "-lc", "type -ap suijin"], capture_output=True, text=True, timeout=5)
        _all = list(dict.fromkeys((_ap.stdout if "_ap" in dir() else "").split()))
        _ap = None
        if not _winner:
            rows.append(_warn("install", "no `suijin` on PATH"))
        else:
            # THE ONLY HONEST CHECK — reproduce the winner's runtime shape:
            # (a) a launcher that EXECs a cli.py path: resolve that path and
            #     ask if it lives in this tree (no execution needed);
            # (b) a pip console script (from suijin... import): probe its
            #     interpreter with the script's own bin dir on sys.path,
            #     from a NEUTRAL cwd — exactly the world it runs in.
            _winner_pts_to_us = False
            _py = None
            with contextlib.suppress(Exception):
                _txt = Path(_winner).read_text()[:500]
                # (a) bash launcher: exec "<python>" "<...>/cli.py"
                for _ln in _txt.splitlines():
                    if "/cli.py" in _ln and "exec" in _ln:
                        _script = _ln.split('"')[-2] if _ln.count('"') >= 2 else ""
                        if _script:
                            _winner_pts_to_us = _here in str(Path(_script).resolve())
                            break
                # (b) pip console script: shebang python + its bin dir on sys.path
                if not _winner_pts_to_us and _txt.startswith("#!"):
                    import shlex
                    import subprocess as _sp
                    import tempfile as _tf

                    _shebang = shlex.split(_txt.splitlines()[0][2:].strip())
                    _py = _shebang[0] if _shebang else None  # interpreter
                    if _py:
                        _sc = Path(_tf.gettempdir()) / f"suijin_probe_{os.getpid()}.py"
                        _sc.write_text(
                            "import runpy, sys\n"
                            "try:\n"
                            f"    runpy.run_path({_winner!r}, run_name='__main__')\n"
                            "except SystemExit:\n"
                            "    pass\n"
                            "m = sys.modules.get('suijin')\n"
                            "sys.stdout.write(getattr(m, '__file__', '') or '')\n"
                        )
                        _probe = _sp.run(
                            [*_shebang, str(_sc)],
                            capture_output=True,
                            text=True,
                            timeout=30,
                            # cwd = the script's own dir: sys.path[0] is what a
                            # real console-script launch gets.
                            cwd=str(Path(_winner).parent),
                            env=dict(os.environ, PYTHONPATH=str(Path(_winner).parent)),
                        )
                        with contextlib.suppress(OSError):
                            _sc.unlink(missing_ok=True)
                        _got = _probe.stdout.strip()
                        _winner_pts_to_us = bool(_got) and _here in str(Path(_got).resolve())
            _shadowed = [x for x in _all if x != _winner]
            if _py is None and not _winner_pts_to_us:
                pass  # a stub/non-python winner (tests, containers): no verdict
            elif _winner_pts_to_us:
                rows.append(_ok("install", f"{_winner}"))
            else:
                rows.append(
                    _fail(
                        "install",
                        f"{_winner} does NOT run this tree ({_here}) — a stale "
                        "pip copy is shadowing the launcher. Fix: pip uninstall suijin "
                        "from the python that owns it, or reorder PATH.",
                    )
                )
                critical += 1
            if len(_shadowed) >= 1:
                rows.append(
                    _warn(
                        "install shadowing",
                        f"{len(_shadowed)} other suijin binary(ies) on PATH (stale installs "
                        "can outrank the launcher after PATH changes)",
                    )
                )
    except Exception:  # noqa: BLE001 — doctor never crashes on its own checks
        pass

    # Core dependencies
    # PLATFORM DETECTION (v7.2): report OS, container, and folder health
    import platform as _plat
    import sys as _sys

    _os = _sys.platform
    _plat_name = {"darwin": "macOS", "linux": "Linux", "win32": "Windows"}.get(_os, _os)
    _in_docker = Path("/.dockerenv").exists()
    _is_kali = (
        Path("/etc/kali-release").exists() or "kali" in str(Path("/etc/os-release").read_text().lower())
        if Path("/etc/os-release").exists()
        else False
    )
    _plat_str = _plat_name
    if _in_docker:
        _plat_str += " (Docker"
        if _is_kali:
            _plat_str += "/Kali"
        _plat_str += ")"
    rows.append(_ok("platform", f"{_plat_str} ({_plat.machine()})"))

    # FOLDER HEALTH: verify the two-folder layout at the ACTUAL workspace
    # (honors SUIJIN_WORKSPACE — the distro-run catch: this row used to
    # probe the machine home and cry wolf under an override)
    import suijin.modules.platform.lib.workspace as ws

    _cfg_dir = ws.WORKSPACE_DIR
    _eng_dir = ws.engagements_root()
    _folder_issues = []
    if _cfg_dir.is_dir():
        _cfg_count = len(list(_cfg_dir.iterdir()))
    else:
        _folder_issues.append("config/ missing")
        _cfg_count = 0
    if _eng_dir.is_dir():
        _eng_count = len(
            [d for d in _eng_dir.iterdir() if d.is_dir() and d.name != "_default" and not d.name.startswith(".")]
        )
    else:
        _folder_issues.append("engagements/ missing")
        _eng_count = 0
    _old_ws = ws.base_dir() / "workspace"
    if _old_ws.is_dir():
        _folder_issues.append("old workspace/ exists (migrate: delete after confirming new layout)")
    if _folder_issues:
        rows.append(_warn("folders", "; ".join(_folder_issues)))
    else:
        rows.append(_ok("folders", f"config/ ({_cfg_count} items), engagements/ ({_eng_count} runs)"))

    missing_deps = [m for m in CORE_IMPORTS if not _importable(m)]
    if not missing_deps:
        rows.append(_ok("dependencies", f"{len(CORE_IMPORTS)} core packages"))
    else:
        rows.append(_fail("dependencies", "missing: " + ", ".join(missing_deps)))
        critical += 1

    # KG backend status — which storage answers (json default / neo4j
    # switch), and whether the selected backend is actually ALIVE
    try:
        from suijin.modules.redteam.lib.intel.kg_backend import backend_status

        line = backend_status()
        if "DOWN" in line or "misconfigured" in line:
            rows.append(_warn("knowledge graph", line))
        else:
            rows.append(_ok("knowledge graph", line))
    except Exception as e:
        rows.append(_warn("knowledge graph", str(e)[:60]))

    # Provider failover telemetry (D29) — informational
    try:
        from suijin.modules.providers.lib import FAILOVER_STATS as _fs

        if _fs["chains"]:
            note = f"{_fs['chains']} chains: {_fs['primary_ok']} primary-ok, {_fs['failovers']} failovers, {_fs['all_down']} all-down"
            if _fs["last_event"]:
                note += f" | last: {_fs['last_event'][:60]}"
            rows.append(_ok("provider failover", note))
        else:
            rows.append(_ok("provider failover", "no chain calls yet this session"))
    except Exception as e:
        rows.append(_warn("provider failover", str(e)[:60]))

    # Context window resolution (the model_meta chain: config override →
    # models.dev fetch → 1M fallback) — the budgets scale from this
    try:
        from suijin.modules.providers.lib.model_meta import window_status

        _cfg = {}
        with contextlib.suppress(Exception):
            import json as _json

            with open(os.path.join(_PKG_DIR, "config.json")) as _f:
                _cfg = _json.load(_f)
        _prov = str(_cfg.get("provider") or "")
        _mdl = str(_cfg.get(f"{_prov}_model") or "")
        ws = window_status(_prov, _mdl, _cfg)
        rows.append(_ok("context window", f"{ws['window_tokens']:,} tokens ({ws['source']})"))
    except Exception as e:
        rows.append(_warn("context window", str(e)[:60]))

    # Required binaries
    for b in REQUIRED_BINARIES:
        p = which_any(b)
        if p:
            rows.append(_ok(f"bin/{b}", p))
        else:
            rows.append(_fail(f"bin/{b}", f"not found — {install_hint(b)}"))
            critical += 1

    # Pack-declared dependencies — EVERY dep of EVERY loaded pack (vendored
    # + user ~/.suijin/modules), each miss with the OS-tailored install
    # command. The manifest adds the declared prereqs; packs that already
    # declare `platforms` are honored — a dependency that only exists for
    # another OS must not read as a missing install on this one.
    try:
        from suijin.modules.tools.lib.availability import binary_status
        from suijin.modules.tools.lib.tool_manifest import (
            host_platform,
            platform_supported,
            prereqs_of,
        )
        from suijin.modules.tools.lib.tool_manifest import (
            platforms_of as prereq_platforms,
        )

        _host_plat = host_platform()
        _dep_platforms: dict[str, list[list]] = {}
        with contextlib.suppress(Exception):
            from suijin.modules.loader import get_loaded_modules

            for _mod_data in (get_loaded_modules() or {}).values():
                _mf = _mod_data.get("manifest") or {}
                _plats = list(_mf.get("platforms") or [])
                if not _plats:
                    continue  # no declaration → inherit the tool manifest's
                for _dep in _mf.get("dependencies") or []:
                    _dep_platforms.setdefault(str(_dep), []).append(_plats)

        declared = {d: ok for d, ok in binary_status().items() if d not in REQUIRED_BINARIES}
        applicable: dict[str, bool] = {}
        skipped = 0
        for _dep, _dep_ok in declared.items():
            # pack-declared platforms win; a pack that declares none
            # inherits the tool manifest's declaration
            _plats_list = _dep_platforms.get(_dep) or []
            if not _plats_list:
                _plats_list = [prereq_platforms(_dep)]
            if _plats_list and not any(platform_supported(p, _host_plat) for p in _plats_list):
                skipped += 1
                continue
            applicable[_dep] = _dep_ok
        missing = sorted(d for d, ok in applicable.items() if not ok)
        for dep in missing:
            hint = install_hint(dep)
            pre = prereqs_of(dep, _host_plat)
            if pre:
                hint += f" (needs {', '.join(pre)})"
            rows.append(_warn(f"tool/{dep}", f"missing — {hint}"))
        if skipped:
            rows.append(_ok("tool platform", f"{skipped} dependency(ies) not applicable on {_host_plat}"))
        if applicable:
            avail = len(applicable) - len(missing)
            cov = f"{avail}/{len(applicable)} pack dependencies available"
            rows.append(
                _ok("tool coverage", cov) if not missing else _warn("tool coverage", f"{cov} (see hints above)")
            )
    except Exception as e:
        rows.append(_warn("tool coverage", f"dependency sweep failed: {e}"))

    # Config — lives inside the suijin/ package dir, not the repo root.
    cfg = os.path.join(_PKG_DIR, "config.json")
    if os.path.exists(cfg):
        try:
            import json

            with open(cfg) as f:
                data = json.load(f)
            has_key = _has_any_api_key(_PKG_DIR)
            provider = data.get("provider", "unset")
            detail = f"provider={provider}"
            if provider == "zai":
                endpoint = data.get("zai_endpoint") or "coding"
                detail += f", endpoint={endpoint} ({'Coding Plan quota' if endpoint == 'coding' else 'pay-as-you-go'})"
            if has_key:
                rows.append(_ok("config", f"{detail}, api key set"))
            else:
                rows.append(_warn("config", f"{detail}, no api key (heuristic mode works)"))
        except Exception as e:
            rows.append(_warn("config", f"unreadable: {e}"))
    else:
        rows.append(_warn("config", "no config.json (heuristic mode works)"))

    # Lab port
    if _port_free(LAB_PORT):
        rows.append(_ok("lab", f"port {LAB_PORT} free"))
    else:
        rows.append(_warn("lab", f"port {LAB_PORT} already in use"))

    # Module packs — vendored + user-installed, with the split visible
    try:
        from suijin.modules.loader import PACK_ROOTS, discover_modules, get_loaded_modules, get_module_tools

        discover_modules()
        vendored = sum(1 for p in PACK_ROOTS[0].glob("*/manifest.json")) if len(PACK_ROOTS) > 0 else 0
        user = sum(1 for p in PACK_ROOTS[1].glob("*/manifest.json")) if len(PACK_ROOTS) > 1 else 0
        rows.append(
            _ok(
                "modules",
                f"{len(get_module_tools())} tools · {len(get_loaded_modules())} packs (vendored {vendored} + user {user})",
            )
        )
    except Exception as e:
        rows.append(_fail("modules", str(e)))
        critical += 1

    # Addons — zero-boilerplate tool drops (suijin/addons + wheel-shipped)
    try:
        from suijin.modules.addons.entry import scan_addons

        addons = scan_addons()
        n_tools = sum(len(t) for t in addons.values())
        if addons:
            rows.append(_ok("addons", f"{n_tools} tools · {len(addons)} addon(s) ({', '.join(sorted(addons))})"))
        else:
            rows.append(_warn("addons", "none installed — `suijin install <pack.sja>` drops one here"))
    except Exception as e:
        rows.append(_warn("addons", str(e)[:60]))

    # Knowledge base (optional — built on demand via `suijin pull kb`)
    try:
        from suijin.modules.knowledge.lib.kb import kb_status

        st = kb_status()
        if st:
            per = ", ".join(f"{k}:{v:,}" for k, v in sorted(st.get("per_source", {}).items()))
            detail = f"{st['docs']:,} docs / {st['sources']} sources (built {st['built_at'][:10]})"
            if per:
                detail += f" [{per}]"
            if st.get("age_days") is not None and st["age_days"] > 30:
                detail += f" — STALE ({st['age_days']}d old, rerun: suijin pull kb --force)"
                rows.append(_warn("knowledge base", detail))
            else:
                rows.append(_ok("knowledge base", detail))
        else:
            rows.append(_warn("knowledge base", "not built — run: suijin pull kb"))
    except Exception as e:
        rows.append(_warn("knowledge base", str(e)))

    # Workspace layout (v7.2 clean layout: config/ + engagements/)
    try:
        import suijin.modules.platform.lib.workspace as ws

        _layout_err = None
        try:
            ws.ensure_global_layout()
        except Exception as e:  # noqa: BLE001 — the whole point is to SAY it
            _layout_err = str(e)[:120]
        inner = ws.PROJECT_DIR / "suijin" / "suijin_agent"
        if _layout_err:
            rows.append(_warn("workspace", f"cannot create layout at {ws.WORKSPACE_DIR} ({_layout_err})"))
        elif inner.exists() or inner.is_symlink():
            rows.append(_warn("workspace", "retired suijin_agent path still exists (safe to delete)"))
        elif ws.WORKSPACE_DIR.name == "config" or os.environ.get("SUIJIN_WORKSPACE"):
            rows.append(_ok("workspace", f"{ws.WORKSPACE_DIR} (clean layout)"))
        else:
            rows.append(_warn("workspace", f"non-standard workspace: {ws.WORKSPACE_DIR}"))
    except Exception as e:
        rows.append(_warn("workspace", str(e)))

    # Print
    print("Suijin doctor v" + _ver())
    print("-" * 56)
    for status, name, detail in rows:
        mark = {"PASS": "ok", "WARN": "!!", "FAIL": "XX"}[status]
        print(f"  [{mark}] {name:14} {detail}")
    print("-" * 56)
    if critical:
        print(f"\n{critical} critical problem(s). Fix them and re-run 'suijin doctor'.")
        return 1
    print("\nReady. Run 'suijin' to start the interface.")
    return 0


def _has_any_api_key(pkg_dir: str) -> bool:
    """True if any supported provider key is set (env var or suijin/.env).

    API keys live in .env / environment variables — never in config.json.
    """
    env_names = (
        "DEEPSEEK_API_KEY",
        "OPENAI_API_KEY",
        "HF_TOKEN",
        "GEMINI_API_KEY",
        "ANTHROPIC_API_KEY",
        "AMD_API_KEY",
        "ZAI_API_KEY",
    )
    if any(os.environ.get(n) for n in env_names):
        return True
    env_file = os.path.join(pkg_dir, ".env")
    try:
        with open(env_file) as f:
            for line in f:
                name, _, value = line.partition("=")
                if name.strip() in env_names and value.strip():
                    return True
    except OSError:
        pass
    return False


def _importable(name: str) -> bool:
    try:
        importlib.import_module(name)
        return True
    except Exception:
        return False


def _port_free(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1)
            return s.connect_ex(("127.0.0.1", port)) != 0
    except Exception:
        return False


def run_pull_kb(args) -> int:
    """`suijin pull kb` — download & compile the security knowledge base."""
    from suijin.modules.knowledge.lib.kb import DB_PATH, SOURCES, compile_kb, kb_status

    if getattr(args, "list_sources", False):
        print("Available knowledge base sources:")
        for name, cfg in SOURCES.items():
            note = f"  [{cfg['note']}]" if cfg.get("note") else ""
            print(f"  {name:12} {cfg['repo']}  ({', '.join(cfg['patterns'])}){note}")
        return 0

    if getattr(args, "status", False):
        st = kb_status()
        if not st:
            print("Knowledge base NOT BUILT — knowledge base features are DISABLED.")
            print("Enable them with: suijin pull kb")
            return 1
        per = st.get("per_source", {})
        print(
            f"Knowledge base: {st['docs']:,} docs / {st['sources']} sources "
            f"(built {st['built_at'][:19].replace('T', ' ')})"
        )
        print(
            f"  db: {DB_PATH} ({st['size_bytes'] / 1_048_576:.1f} MB, {'FTS5' if st.get('fts5') else 'LIKE fallback'})"
        )
        for name in sorted(per):
            print(f"    {name:12} {per[name]:,} docs")
        for name in sorted(st.get("failed", {})):
            print(f"    {name:12} FAILED at last build — retry: suijin pull kb --sources {name}")
        if st.get("age_days") is not None and st["age_days"] > 30:
            print(f"  stale: built {st['age_days']} days ago — refresh with: suijin pull kb --force")
        print("Knowledge base features are ENABLED (search_kb available to the agent).")
        return 0

    sources = getattr(args, "sources", None) or None
    try:
        summary = compile_kb(sources=sources, force=getattr(args, "force", False))
    except ValueError as e:
        print(f"error: {e}")
        return 2
    except Exception as e:
        print(f"error: {e}")
        return 1
    total = summary.pop("_total", 0)
    fts = summary.pop("_fts5", False)
    failed = summary.pop("_failed", {})
    print("\nKnowledge base compiled:")
    for name, count in summary.items():
        print(f"  {name:12} {count:,} docs")
    print(f"  {'TOTAL':12} {total:,} docs (full-text search: {'FTS5' if fts else 'LIKE fallback'})")
    if failed:
        print("\nWARNING: some sources failed (cached tarballs of the rest are kept):")
        for name, err in failed.items():
            print(f"  {name:12} {err}")
        print("Re-run later: suijin pull kb --sources " + " ".join(failed))
        print("Knowledge base PARTIALLY ENABLED — failed sources above are not searchable.")
    else:
        print("Knowledge base ENABLED — search_kb is now available to the agent.")
    return 0


# ── Non-interactive info commands ─────────────────────────────────────
# All offline, all safe to script: `suijin status && suijin labs` etc.

ENV_KEY_NAMES = (
    "DEEPSEEK_API_KEY",
    "OPENAI_API_KEY",
    "HF_TOKEN",
    "GEMINI_API_KEY",
    "ANTHROPIC_API_KEY",
    "AMD_API_KEY",
    "ZAI_API_KEY",
    "NVD_API_KEY",  # optional — raises NVD rate limits for search_cve
)


def run_version() -> int:
    with contextlib.suppress(Exception):  # the dragon on the identity command
        from rich.console import Console as _Console

        from suijin.modules.platform.lib.banner import render_boot_banner

        render_boot_banner(_Console(force_terminal=True))
    """Detailed version info: release, python, platform, package location."""
    import json
    import platform

    codename = release = ""
    try:
        with open(os.path.join(_PKG_DIR, "version.json")) as f:
            vj = json.load(f)
        codename, release = vj.get("codename", ""), vj.get("release_date", "")
    except (OSError, ValueError):
        pass
    print(f"suijin {_ver()}" + (f'  "{codename}"' if codename else "") + (f"  ({release})" if release else ""))
    print(f"python {platform.python_version()} on {platform.system()} {platform.machine()}")
    print(f"package: {_PKG_DIR}")
    return 0


def run_env() -> int:
    """Show API-key presence by name only — values are NEVER printed."""
    file_keys = set()
    try:
        with open(os.path.join(_PKG_DIR, ".env")) as f:
            for line in f:
                name, _, value = line.partition("=")
                if name.strip() and value.strip():
                    file_keys.add(name.strip())
    except OSError:
        pass
    print("API keys (names only — values never shown):")
    for name in ENV_KEY_NAMES:
        if os.environ.get(name):
            where = "environment"
        elif name in file_keys:
            where = "suijin/.env"
        else:
            where = ""
        print(f"  {name:20} {'SET' if where else 'not set':8}" + (f"({where})" if where else ""))
    return 0


def run_custom() -> int:
    """Add an OpenAI-compatible provider: base URL + API key (ANY value —
    gateways and self-hosted boxes use arbitrary tokens; blank = keyless).
    Addressed as provider 'custom:<name>' from then on."""
    from suijin.modules.redteam.lib.red.config_loader import add_custom_provider

    return 0 if add_custom_provider() else 1


def run_status() -> int:
    """One-page system summary: provider, KB, workspace, modules, lab port."""
    import json

    print(f"suijin {_ver()}")
    try:
        with open(os.path.join(_PKG_DIR, "config.json")) as f:
            cfg = json.load(f)
        provider = cfg.get("provider", "deepseek")
        line = f"provider:         {provider} — api key {'set' if _has_any_api_key(_PKG_DIR) else 'NOT set (heuristic mode works)'}"
        if provider == "zai":
            ep = cfg.get("zai_endpoint") or "coding"
            line += f" | endpoint: {ep}"
        print(line)
    except OSError:
        print("provider:         no config.json (heuristic mode works)")

    try:
        from suijin.modules.knowledge.lib.kb import kb_status

        st = kb_status()
        if st:
            age = f", {st['age_days']}d old" if st.get("age_days") is not None else ""
            print(f"knowledge base:   {st['docs']:,} docs / {st['sources']} sources{age}")
        else:
            print("knowledge base:   NOT built — run: suijin pull kb")
    except Exception as e:
        print(f"knowledge base:   {e}")

    try:
        import suijin.modules.platform.lib.workspace as ws

        ws.ensure_workspace_layout()
        inner = ws.PROJECT_DIR / "suijin" / "suijin_agent"
        print(f"workspace:        {ws.WORKSPACE_DIR}" + ("" if inner.is_symlink() else "  (!! symlink missing)"))
    except Exception as e:
        print(f"workspace:        {e}")

    try:
        from suijin.modules.loader import discover_modules, get_module_tools

        discover_modules()
        print(f"modules:          {len(get_module_tools())} module tools loaded")
    except Exception as e:
        print(f"modules:          load failed — {e}")

    print(f"lab port:         5906 {'free' if _port_free(5906) else 'IN USE'}")

    # Efficiency leaderboard + forecast (D28/D30)
    try:
        from rich.console import Console as _RC

        from suijin.modules.ops.lib.metering import forecast, leaderboard, leaderboard_table

        console = _RC()
        console.print()
        recs_exist = leaderboard(limit=8)
        if "No completed engagements" in recs_exist:
            console.print(f"[dim]{recs_exist}[/dim]")
        else:
            console.print(f"[bold]{recs_exist.splitlines()[0]}[/bold]")
            console.print(leaderboard_table(limit=8))
        fc = forecast()
        if fc:
            console.print(f"[dim]forecast: {fc.splitlines()[0]}[/dim]")
    except Exception as e:
        print(f"metering:  {e}")
    return 0


def run_capability() -> int:
    """The no-orphan-code contract: every route cataloged, every catalog
    bullet routed, every pack defines what it declares. CI-enforced."""
    from suijin.modules.tools.lib.capability_audit import audit

    code, report = audit()
    print(report)
    return code


def run_tools_list(manifest: bool = False) -> int:
    """Every callable agent tool, core + module, with availability marks.
    With manifest=True, print the declarative install contract: each
    tool's platforms, prereqs and this host's first install line."""
    from suijin.modules.tools.lib.dispatch import list_route_tools

    core = sorted(list_route_tools())
    print(f"Core tools ({len(core)}):")
    for t in core:
        print(f"  {t}")
    if manifest:
        try:
            from suijin.modules.tools.lib import tool_manifest as tm

            host = tm.host_platform()
            records = tm.manifest()
            print(f"\nTool manifest ({len(records)} tools · this host: {host}):\n")
            print(f"  {'tool':24} {'platforms':20} {'prereq':8} install line ({host})")
            for name in sorted(records):
                rec = records[name]
                plats = ",".join(rec.get("platforms") or [])
                pre = ",".join(rec.get("prereqs") or []) or "-"
                if not tm.platform_supported(rec.get("platforms") or [], host):
                    head = "unsupported here"
                else:
                    chain = tm.install_plan(name, host)
                    head = chain[0] if chain else ("nothing to install" if rec.get("built_in") else "-")
                room = max(0, 78 - 2 - 24 - 20 - 8)
                if len(head) > room:
                    head = head[: max(0, room - 2)] + ".."
                print(f"  {name:24} {plats:20} {pre:8} {head}")
        except Exception as e:  # noqa: BLE001 — listing never crashes doctor-adjacent output
            print(f"\nTool manifest: unavailable — {e}")
        return 0
    try:
        from suijin.modules.loader import discover_modules, get_loaded_modules
        from suijin.modules.tools.lib.availability import missing_binaries

        discover_modules()
        unavail = missing_binaries()
        mods = get_loaded_modules() or {}
        total = shown = 0
        print("\nModule tools:")
        for mod_name in sorted(mods):
            tools = mods[mod_name].get("manifest", {}).get("tools", {})
            for t_name in sorted(tools):
                total += 1
                if t_name in unavail:
                    print(f"  {t_name:24} [missing: {', '.join(unavail[t_name])}]")
                else:
                    shown += 1
                    print(f"  {t_name}")
        print(f"\n{total} module tools ({shown} ready, {total - shown} missing binaries)")
    except Exception as e:
        print(f"\nModule tools: unavailable — {e}")
    return 0


def run_modules_list() -> int:
    """Loaded module packs with tool counts and binary dependencies."""
    from suijin.modules.loader import discover_modules, get_loaded_modules

    discover_modules()
    mods = get_loaded_modules() or {}
    if not mods:
        print("No module packs found (vendored packs live in the package; user packs under ~/.suijin/modules).")
        return 1
    total_tools = 0
    print(f"{len(mods)} module packs:")
    for name in sorted(mods):
        manifest = mods[name].get("manifest", {})
        tools = manifest.get("tools", {})
        deps = manifest.get("dependencies", [])
        total_tools += len(tools)
        line = f"  {name:22} {len(tools)} tool{'s' if len(tools) != 1 else ''}"
        plats = manifest.get("platforms") or []
        if plats:
            line += f"  [{', '.join(plats)}]"
        pre = manifest.get("prereqs") or []
        if pre:
            line += f"  (prereq: {', '.join(pre)})"
        if deps:
            line += f"  (requires: {', '.join(deps)})"
        print(line)
    print(f"\n{total_tools} tools total")
    return 0


def run_skills_list() -> int:
    """Attack/defense skills the agent can edit via the edit_skill tool."""
    from suijin.modules.tools.lib.self_improve import list_available_skills

    out = list_available_skills()
    print(out)
    return 0


# Keys whose VALUES must never reach a terminal. config.json should not hold
# secrets (keys live in .env), but redact defensively anyway.
_SECRET_MARKERS = ("key", "token", "secret", "password", "credential")


def _redact(obj):
    if isinstance(obj, dict):
        return {
            k: ("***redacted***" if any(m in k.lower() for m in _SECRET_MARKERS) and v else _redact(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_redact(x) for x in obj]
    return obj


def _effective_config() -> dict:
    from suijin.modules.redteam.lib.red.config_loader import load_config

    return load_config()


def run_config_show() -> int:
    """Effective red-team config (defaults merged), secrets redacted."""
    import json

    print(json.dumps(_redact(_effective_config()), indent=2, sort_keys=True))
    return 0


def run_config_validate() -> int:
    """Pydantic-validate config.json. Exit 1 on failure."""
    import json

    from suijin.modules.platform.lib.config_models import RedConfig

    ok = True
    checks = (("config.json", RedConfig),)
    # config.json = package-level operator config (API keys; the compose
    # mount point). (blue_config.json validated here once; blue team is
    # discontinued — returns at a later time.)

    for fname, model in checks:
        path = os.path.join(_PKG_DIR, fname)
        if not os.path.exists(path):
            print(f"[--] {fname}: not present (defaults apply)")
            continue
        try:
            with open(path) as f:
                model(**json.load(f))
            print(f"[ok] {fname}: valid")
        except Exception as e:
            ok = False
            print(f"[XX] {fname}: INVALID — {e}")
    return 0 if ok else 1


def _dir_stats(p) -> tuple[int, int]:
    n = s = 0
    for f in p.rglob("*"):
        try:
            if f.is_file():
                n += 1
                s += f.stat().st_size
        except OSError:
            pass
    return n, s


def run_workspace_status() -> int:
    """Canonical workspace layout, per-directory usage, symlink health."""

    from rich.console import Console as _RC
    from rich.table import Table
    from rich.text import Text

    import suijin.modules.platform.lib.workspace as ws

    console = _RC()
    ws.ensure_global_layout()
    console.print(f"[bold white]workspace:[/bold white] [cyan]{ws.WORKSPACE_DIR}[/cyan]")
    eng = ws.engagements_root()
    n_eng = (
        len([d for d in eng.iterdir() if d.is_dir() and d.name != "_default" and not d.name.startswith(".")])
        if eng.is_dir()
        else 0
    )
    import os as _os

    if _os.environ.get("SUIJIN_WORKSPACE"):
        layout = f"[green]custom (SUIJIN_WORKSPACE) — {n_eng} engagement(s) at {eng}[/green]"
    elif ws.WORKSPACE_DIR.name == "config":
        layout = f"[green]v7.2 clean — {n_eng} engagement(s) at {eng}[/green]"
    else:
        layout = f"[yellow]non-standard workspace: {ws.WORKSPACE_DIR}[/yellow]"
    console.print(f"[bold white]layout:[/bold white]     {layout}")
    t = Table(box=None, pad_edge=False, show_header=True, header_style="dim")
    t.add_column("entry", style="white", max_width=28, no_wrap=True, overflow="ellipsis")
    t.add_column("files", justify="right", style="dim", width=6, no_wrap=True)
    t.add_column("size", justify="right", width=10, no_wrap=True)
    total = 0
    rows = 0
    if ws.WORKSPACE_DIR.exists():
        for entry in sorted(ws.WORKSPACE_DIR.iterdir()):
            if rows >= 40:
                t.add_row(f"… (+{rows} more)", "", "", style="dim")
                break
            rows += 1
            if entry.is_dir():
                n, size = _dir_stats(entry)
                total += size
                t.add_row(f"[cyan]{entry.name}/[/cyan]", str(n), f"{size / 1024:.0f} KB")
            else:
                size = entry.stat().st_size
                total += size
                style = "dim" if entry.suffix in (".log",) or entry.name.startswith(".") else None
                t.add_row(Text(entry.name, style=style), "", f"{size / 1024:.0f} KB")
    t.add_row(Text("total", style="bold"), "", f"{total / 1024 / 1024:.1f} MB", style="bold")
    console.print(t)
    return 0


def run_reports_list() -> int:
    """Engagement reports in suijin_agent/reports (newest first, top 30)."""
    from datetime import datetime

    rdir = _ad("reports")
    files = []
    if rdir.exists():
        files = sorted((f for f in rdir.rglob("*") if f.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)[:30]
    if not files:
        print("No reports yet — they land in suijin_agent/reports/ after an engagement.")
        return 0
    print(f"Reports in {rdir} (newest first):")
    for f in files:
        st = f.stat()
        when = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
        print(f"  {when}  {st.st_size / 1024:>8.0f} KB  {f.relative_to(rdir)}")
    return 0


def run_sessions_list() -> int:
    """Saved engagement sessions in suijin_agent/sessions (newest first)."""
    import json
    from datetime import datetime

    sdir = _ad("sessions")
    files = []
    if sdir.exists():
        files = sorted(sdir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        print("No saved sessions — suijin_agent/sessions/ fills up during engagements.")
        return 0
    print(f"{len(files)} saved sessions (newest first):")
    for f in files:
        st = f.stat()
        when = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
        objective = ""
        try:
            with open(f) as fh:
                objective = (json.load(fh).get("objective") or "")[:60]
        except (OSError, ValueError):
            pass
        suffix = f"  {objective}" if objective else ""
        print(f"  {when}  {f.name}{suffix}")
    return 0


def run_export(args) -> int:
    """`suijin export` — chain-of-custody evidence bundle."""
    from suijin.modules.ops.lib.export_bundle import build_bundle, verify_bundle

    verify = getattr(args, "verify", None)
    if verify:
        ok, problems = verify_bundle(Path(verify))
        if ok:
            print(f"[ok] {verify}: all manifest hashes verified")
            return 0
        for p in problems:
            print(f"[XX] {p}")
        return 1
    out = build_bundle(
        out_path=Path(args.out) if getattr(args, "out", None) else None,
        include_credentials=bool(getattr(args, "with_creds", False)),
    )
    ok, problems = verify_bundle(out)
    status = "verified" if ok else f"PROBLEM: {problems}"
    print(f"evidence bundle: {out}")
    print(f"  integrity: {status}")
    print(f"  credentials: {'INCLUDED (sensitive!)' if getattr(args, 'with_creds', False) else 'excluded'}")
    return 0 if ok else 1


def run_replay(args) -> int:
    """`suijin replay` — step through an engagement timeline."""
    from suijin.modules.ops.lib import replay as rp

    if getattr(args, "list_replays", False):
        trails = rp.list_replays()
        if not trails:
            print("No replayable engagements (need iterations in audit_trails).")
            return 1
        for t in trails:
            n = len(t.get("iterations", []))
            print(f"  {t.get('_file', ''):44} {t.get('engagement', '?'):24} {n:>4} steps")
        return 0

    f = getattr(args, "file", None)
    if f:
        path = Path(f)
        trail = None
        if not path.is_absolute():
            cand = _ad("audit_trails") / f
            path = cand if cand.exists() else path
        if path.exists():
            try:
                trail = json.loads(path.read_text())
                trail["_file"] = path.name
            except ValueError:
                print(f"error: {f} is not valid JSON")
                return 1
        if trail is None:
            print(f"error: no such audit trail: {f}")
            return 1
    else:
        trail = rp.pick_engagement()
        if trail is None:
            return 1

    if getattr(args, "export_md", None):
        md = rp.render_markdown(trail)
        out = Path(args.export_md)
        out.write_text(md)
        print(f"transcript exported: {out}")
        return 0

    rp.run_replay(trail)
    return 0


def _run_auth_session(args) -> int:
    """`suijin auth` — named browser sessions per target."""
    from suijin.server.tools.lib.auth_session import run_auth_cmd

    return run_auth_cmd(args)


def run_capture_cmd(action: str, target: str) -> int:
    """`suijin capture start|stop <target>` — the ONE visible browser.

    start opens Playwright's Chromium on a persistent profile for the
    target; stop closes it and AUTO-SAVES the session into the shared
    jar (~/.suijin/browser/sessions/<target>.json). Every engagement
    reads that jar on its next request, so a capture works live.
    """
    from suijin.server import browser_service

    act = str(action or "").strip().lower()
    tgt = str(target or "").strip()
    if not tgt:
        print("usage: suijin capture start|stop <target>")
        return 1
    if act == "start":
        print(browser_service.start_capture(tgt))
        return 0
    if act == "stop":
        msg = browser_service.stop_capture(tgt)
        print(msg)
        return 0 if not msg.startswith("no capture") else 1
    print(f"unknown capture action '{action}' — start | stop")
    return 1


def run_sandbox_cmd(action: str, name: str = "", tail: int = 40, n: int | None = None) -> int:
    """`suijin sandbox …` — the hypervisor verbs."""
    from rich.console import Console

    from suijin.server.box import hypervisor as hv

    console = Console()
    if not hv.engine_available():
        console.print("[red]no container engine — install OrbStack (mac) or docker[/red]")
        return 1

    if action == "ls":
        rows = hv.sandbox_ls()
        pool = hv.pool_members()
        if not rows and not pool:
            console.print("no sandboxes — [cyan]suijin swarm spawn --sandbox N[/cyan]")
            return 0
        if rows:
            console.print("[bold]agent sandboxes:[/bold]")
            for r in rows:
                console.print(f"  {r['name'][:52]:52s} {r['status']}")
        console.print(f"[dim]warm pile: {len(pool)} ready (target {hv.pool_target()})[/dim]")
        return 0

    if action == "logs":
        console.print(hv.sandbox_logs(name, tail))
        return 0

    if action == "stop":
        ok = hv.sandbox_stop(name)
        console.print(f"  {'[green]✓[/green] removed' if ok else '[red]✗ failed[/red]'} {name}")
        console.print("[dim]engagement data survives — it lives on the host[/dim]")
        return 0 if ok else 1

    if action == "gc":
        res = hv.sandbox_gc()
        console.print(f"  [green]✓[/green] removed {res['count']} sandbox(es); warm pile cleared")
        return 0

    if action == "summon":
        # N has its own argument. It used to be passed as "tail" (the log line count) and dropped,
        # so every summon refilled to 4 whatever was asked for.
        hv.pool_refill_to(int(n) if n is not None else 4, on_log=console.print)
        return 0

    if action == "destroy-idle":
        hv.destroy_idle_boxes(on_log=console.print)
        return 0

    if action == "shell":
        return hv.sandbox_shell(name)

    return 1


def run_system_cmd() -> int:
    """`suijin system` — measured system stats (deltas over a real
    interval; honest n/a where the platform can't answer)."""
    from rich.console import Console

    from suijin.server.tools.lib.system_stats import collect, render

    console = Console()
    console.print("[dim]measuring (1s sample)...[/dim]")
    console.print(render(collect(interval=1.0)))
    return 0


def run_complexity_cmd(mode: str = "") -> int:
    """`suijin complexity [basic|advanced]` — the mode switch, no settings
    dive needed."""
    import json as _json
    from pathlib import Path as _P

    from rich.console import Console

    from suijin.modules.platform.lib.workspace import WORKSPACE_DIR

    console = Console()
    cfg_p = _P(WORKSPACE_DIR) / "config.json"
    cfg = {}
    with contextlib.suppress(Exception):
        cfg = _json.loads(cfg_p.read_text())
    cur = str(cfg.get("operator_mode") or "basic")
    m = str(mode or "").strip().lower()
    if m not in ("basic", "advanced", ""):
        console.print(f"[red]unknown mode '{mode}' — basic or advanced[/red]")
        return 1
    if not m:
        console.print(f"  mode: [bold]{cur}[/bold]" + ("  · swarm tooling on" if cur == "advanced" else "  · swarm tooling off (advanced unlocks it)"))
        return 0
    cfg["operator_mode"] = m
    with contextlib.suppress(Exception):
        cfg_p.write_text(_json.dumps(cfg, indent=2))
    console.print(f"  [green]→[/green] {m}" + ("  · swarm tooling unlocked" if m == "advanced" else "  · swarm tooling hidden (basic mode)"))
    return 0


def run_web_cmd(port: int = 8790) -> int:
    """`suijin web` — the web console."""
    from suijin.server.web.server import run_web

    return run_web(port)


def _run_api(port: int) -> int:
    from suijin.server.api.server import run_api

    return run_api(port)


def run_ingest_cmd(port: int = 0, upstream: str = "") -> int:
    """`suijin ingest` — browse → the agent's asset graph. Port and
    upstream read the settings keys when not given on the CLI."""
    with contextlib.suppress(Exception):
        from suijin.modules.platform.lib.config_loader import load_config

        cfg = load_config() or {}
        if not port:
            port = int(cfg.get("ingest_port") or 8080)
        if not upstream:
            upstream = str(cfg.get("ingest_upstream") or "").strip()
    from suijin.server.tools.lib.ingest import run_ingest

    return run_ingest(port, upstream)


def run_ledger_cmd(target: str = "") -> int:
    """`suijin ledger [target]` — the tested book: what's been declared
    dead, where, how long ago; stale verdicts say RETEST (sites change)."""
    from rich.console import Console
    from rich.table import Table

    from suijin.server.tools.lib.dead_regions import _retest_days, ledger_rows

    console = Console()
    rows = ledger_rows(target.strip().lower())
    if not rows:
        console.print(f"  ledger empty{f' for {target}' if target else ''} — mark_dead(region, reason) fills it")
        return 0
    t = Table(title=f"tested ledger (verdicts older than {_retest_days()}d invite retest)")
    t.add_column("target"); t.add_column("region"); t.add_column("age"); t.add_column("verdict")
    t.add_column("reason")
    for r in rows[:30]:
        style = "dim" if r["verdict"].startswith("fresh") else "bold yellow"
        t.add_row(r["target"], r["region"][:46], f"{r['age_days']}d", r["verdict"],
                  r["reason"][:34], style=style)
    console.print(t)
    return 0


def run_browser_cmd(action: str) -> int:
    """`suijin browser daemon …` — process controls + status."""
    from rich.console import Console

    from suijin.server.browser_daemon import _alive, ensure_daemon, read_port, stop_daemon

    console = Console()
    if action == "start":
        port = ensure_daemon()
        console.print(f"  [green]✓[/green] browser daemon on 127.0.0.1:{port}" if port
                      else "[red]daemon failed to start[/red]")
        return 0 if port else 1
    if action == "stop":
        stop_daemon()
        console.print("  [green]✓[/green] stopped")
        return 0
    port = read_port()
    up = bool(port and _alive(port))
    if up:
        from suijin.server.browser_daemon import BrowserClient

        info = BrowserClient(timeout=30).call({"op": "info"})
        console.print(f"  [green]up[/green] on {port} — {info.get('engine', '?')} · "
                      f"{info.get('contexts', 0)} context(s) (max {info.get('max')})")
    else:
        console.print("  down — starts on demand when an agent uses it")
    return 0


def run_box_image_cmd(action: str) -> int:
    """`suijin box image build|status` — the sandbox template."""
    from rich.console import Console

    from suijin.server.box import hypervisor as hv

    console = Console()
    if action == "build":
        try:
            hv.build_image(on_log=console.print)
            # NO auto-refill (operator 2026-11-07: rebuilding the image
            # spawned 4 idle boxes unasked). Summon explicitly:
            # suijin sandbox summon N
            return 0
        except Exception as e:  # noqa: BLE001
            console.print(f"[red]build failed: {e}[/red]")
            return 1
    if action == "status":
        if not hv.engine_available():
            console.print("[red]no container engine[/red]")
            return 1
        tag = hv.image_tag()
        exists = hv.image_exists()
        fresh = hv.image_is_fresh() if exists else False
        console.print(f"  image: {tag}")
        console.print(f"  built: {'yes' if exists else 'no — run: suijin box image build'}")
        console.print(f"  fingerprint: {hv.image_fingerprint()} ({'✓ fresh' if fresh else '⚠ stale — rebuild on next build'})")
        console.print(f"  warm pile: {len(hv.pool_members())} ready (target {hv.pool_target()})")
        return 0
    return 1


def run_authorize_cmd(args) -> int:
    """`suijin authorize` — operator attestation ledger."""
    from suijin.modules.ops.lib import authorizations as auth

    if getattr(args, "list", False):
        rows = auth.list_authorizations()
        if not rows:
            print("no authorizations on file — suijin authorize <domain> --program h1 --id <auth-id>")
            return 0
        print(f"{len(rows)} authorization(s) on file:")
        for r in rows:
            ident = f" id {r['authorization_id']}" if r.get("authorization_id") else ""
            print(f"  {r['target']:32} {r['program']:14}{ident}  expires {r['expires_at']}")
        return 0
    if getattr(args, "remove", ""):
        out = auth.remove_authorization(args.remove)
        if "error" in out:
            print(out["error"])
            return 1
        print(f"removed: {out['removed']}")
        return 0
    if not getattr(args, "target", ""):
        print(
            "usage: suijin authorize <domain> [--program h1] [--id <auth-id>] [--days N] | --list | --remove <domain>"
        )
        return 1
    rec = auth.add_authorization(
        args.target,
        program=getattr(args, "program", ""),
        authorization_id=getattr(args, "authorization_id", ""),
        days=getattr(args, "days", 0) or auth.DEFAULT_DAYS,
        page=getattr(args, "page", ""),
    )
    if "error" in rec:
        print(rec["error"])
        return 1
    ident = f", id {rec['authorization_id']}" if rec["authorization_id"] else ""
    print(f"authorization on file: {rec['target']} ({rec['program']}{ident})")
    print(f"  expires {rec['expires_at']} — engagements against {rec['target']} and its subdomains render VERIFIED")
    return 0


def run_scope_cmd(args) -> int:
    """`suijin bb-scope <bug-bounty-page-url>` — advisory program scope via bugscope."""
    from suijin.modules.ops.lib import authorizations as auth

    url = getattr(args, "url", "") or ""
    if not url:
        print("usage: suijin bb-scope <program-page-url> [--token <platform-token>]")
        print("  e.g. suijin bb-scope https://hackerone.com/deepseek")
        return 1
    parsed = auth.parse_scope_url(url)
    if not parsed:
        print(f"error: not a recognized bug-bounty program page: {url}")
        print("  supported: hackerone.com/<handle>, bugcrowd.com/<handle>,")
        print("             yeswehack.com/programs/<slug>, app.intigriti.com/programs/<handle>,")
        print("             immunefi.com/bug-bounty/<slug>")
        return 1
    platform, handle = parsed
    token = getattr(args, "token", "") or ""
    if not token:
        import getpass

        hint = "user:api_token" if platform == "h1" else "bearer/session token"
        try:
            token = getpass.getpass(f"{platform} token ({hint}, input hidden — never stored): ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\ncancelled")
            return 1
    if not token:
        print("error: token required")
        return 1
    binding = auth.bind_program_scope(platform, handle, token)
    if "error" in binding:
        print(binding["error"])
        return 1
    nin, nout = len(binding["in_scope"]), len(binding["out_of_scope"])
    print(f"scope bound (advisory): {platform}/{handle}")
    print(f"  in scope:       {nin} asset(s)")
    for a in binding["in_scope"][:10]:
        print(f"    + {a}")
    if nin > 10:
        print(f"    ... and {nin - 10} more (agent: scope_search)")
    if nout:
        print(f"  OUT of scope:   {nout} asset(s) — the agent stays off these")
        for a in binding["out_of_scope"][:5]:
            print(f"    - {a}")
    print("  cached at outputs/bugscope/ — the agent can scope_search it live")
    return 0


def run_pack_build_cmd(args) -> int:
    """`suijin pack build <dir>` — seal a pack into a .sjm/.sja/.sjp archive."""
    from suijin.modules.tools.lib import sjpack

    out = sjpack.build(
        getattr(args, "dir", ""),
        note=getattr(args, "note", "") or "",
        out=getattr(args, "out", "") or "",
        author=getattr(args, "author", "") or "",
    )
    if "error" in out:
        print(out["error"])
        return 1
    print(f"built {out['path']}")
    print(f"  kind={out['kind']} id={out['id']} tools={out['tools']}")
    print(f"  sha256 {out['sha256']}")
    print("\nshare the file; recipients install with: suijin install <file>")
    return 0


def run_install_cmd(args) -> int:
    """`suijin install <file.sj?>` — verify, scan, wizard, install."""
    from suijin.modules.tools.lib import sjpack

    path = getattr(args, "path", "") or ""
    if not path:
        print("usage: suijin install <file.sjm|.sja|.sjp> [--yes] [--allow-unsafe]")
        return 1
    out = sjpack.install(
        path,
        yes=bool(getattr(args, "yes", False)),
        allow_unsafe=bool(getattr(args, "allow_unsafe", False)),
    )
    if "error" in out:
        print(f"error: {out['error']}")
        if "scan" in out:
            from suijin.modules.platform.lib.safety.scan import render_findings

            print(render_findings(out["scan"]["findings"]))
        return 1
    print(f"\ninstalled {out['installed']} ({out['kind']}) -> {out['dest']}")
    print("boots on next launch; remove with: suijin module uninstall " + out["installed"])
    return 0


def run_bench_cmd(args) -> int:
    """`suijin bench` — graded lab runs: flags/tools/cost score per release."""
    from suijin.modules.ops.lib.bench import render_history, run_all, run_bench

    if getattr(args, "history", False):
        print(render_history())
        return 0
    live = bool(getattr(args, "live", False))
    lab = getattr(args, "lab", "") or ""
    scores = [run_bench(lab, mock=not live)] if lab else run_all(mock=not live)
    ok = True
    for s in scores:
        if "error" in s:
            ok = False
            print(f"bench error ({s.get('lab', '?')}): {s['error']}")
            continue
        print(
            f"{s['lab']:12} {s['mode']:4} flags {s['flags_captured']}/{s['flags_known']} "
            f"({s['capture_rate']:.0%})  calls {s['tool_calls']}  iters {s['iterations']}  cost ${s['cost_usd']:.4f}"
        )
        if s["flags_detail"]:
            print("  captured: " + ", ".join(s["flags_detail"]))
    print("\nhistory: suijin bench --history")
    return 0 if ok else 1


def _first_docstring(path: str) -> str:
    import re

    try:
        with open(path) as f:
            head = f.read(4000)
        m = re.search(r'"""(.+?)"""', head, re.DOTALL)
        if m:
            return " ".join(m.group(1).split())
    except OSError:
        pass
    return ""


def _lab_port(path: str) -> str:
    """Best-effort port extraction: `port=NNNN` anywhere, else docstring hints."""
    import re

    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        return "?"
    m = re.search(r"port\s*=\s*(\d{4,5})", text)
    if not m:
        # docstring hints like "Port 5906" / "Port: 5700"
        m = re.search(r"[Pp]ort[:\s]+(\d{4,5})", text[:4000])
    return m.group(1) if m else "?"


def run_selftest() -> int:
    """Offline smoke test: imports, KB gating, workspace anchors, sandbox.

    No network, no API keys, no side effects beyond workspace layout repair
    (which runs on every import of the platform runtime anyway).
    """
    from unittest.mock import patch

    checks: list[tuple[str, bool, str]] = []

    def check(name: str, fn):
        try:
            detail = fn()
            checks.append((name, True, detail or "ok"))
        except Exception as e:
            checks.append((name, False, str(e)))

    def _imports():
        import suijin.modules.knowledge.lib.kb  # noqa: F401
        import suijin.modules.tools.lib.dispatch  # noqa: F401 — pulls runtime, workspace, kb

        return "ok"

    def _kb_status():
        from suijin.modules.knowledge.lib.kb import kb_status

        st = kb_status()
        if st:
            return f"built — {st['docs']:,} docs / {st['sources']} sources, search_kb ENABLED"
        return "not built — search_kb DISABLED (run: suijin pull kb)"

    def _catalog_gating():
        import suijin.modules.knowledge.lib.kb as kb_mod
        from suijin.modules.knowledge.lib.kb import DB_PATH as real_db
        from suijin.modules.tools.lib import dispatch

        built = dispatch.get_tool_catalog()
        with patch.object(kb_mod, "DB_PATH", real_db.parent / "_selftest_missing_.sqlite3"):
            missing = dispatch.get_tool_catalog()
        st = kb_mod.kb_status()
        if st:
            assert "**search_kb**" in built, "catalog must advertise search_kb when built"
        else:
            assert "DISABLED" in built, "catalog must list search_kb as DISABLED when not built"
        assert "DISABLED" in missing and "suijin pull kb" in missing
        return "catalog gating consistent (built + disabled states)"

    def _workspace_anchor():
        from suijin.modules.platform.lib.workspace import PROJECT_DIR, WORKSPACE_DIR, ensure_workspace_layout

        ensure_workspace_layout()  # repair if needed, then verify
        if WORKSPACE_DIR == PROJECT_DIR / "suijin_agent":
            # repo checkout: the workspace anchors next to the project and
            # the inner path is a symlink to it
            inner = PROJECT_DIR / "suijin" / "suijin_agent"
            assert inner.is_symlink() or not inner.exists(), (
                f"suijin/suijin_agent must be a symlink to ../suijin_agent (got {inner})"
            )
            return f"{WORKSPACE_DIR} (repo-local anchor, inner symlink ok)"
        # pip-installed package: the durable home IS the correct anchor —
        # the old assertion failed every clean-venv selftest
        from pathlib import Path as _P

        assert _P.home() / ".suijin" / "workspace" == WORKSPACE_DIR, (
            f"workspace must be repo-local or ~/.suijin/config (got {WORKSPACE_DIR})"
        )
        return f"{WORKSPACE_DIR} (durable home — pip install mode)"

    def _sandbox():
        from pathlib import Path

        from suijin.modules.platform.lib.infra import job_runner
        from suijin.modules.platform.lib.workspace import WORKSPACE_DIR

        wd = Path(job_runner.get_sandbox_workdir())
        assert str(wd).startswith(str(WORKSPACE_DIR)), f"sandbox escaped workspace: {wd}"
        assert not job_runner.is_command_allowed("shutdown -h now")
        assert job_runner.is_command_allowed("nmap -sV 127.0.0.1")
        return "sandbox inside workspace, guardrails block system commands"

    def _boundary():
        from suijin.modules.platform.lib.workspace import resolve_workspace_path

        try:
            resolve_workspace_path("/etc/passwd")
        except PermissionError:
            return "writes confined to suijin_agent/ + allowlist"
        raise AssertionError("absolute path outside workspace was not rejected")

    def _modules():
        from suijin.modules.loader import discover_modules, get_module_tools

        discover_modules()
        return f"{len(get_module_tools())} module tools loaded"

    check("core imports", _imports)
    check("kb status", _kb_status)
    check("kb gating", _catalog_gating)
    check("workspace", _workspace_anchor)
    check("sandbox", _sandbox)
    check("boundary", _boundary)
    check("modules", _modules)

    print("Suijin selftest v" + _ver())
    print("-" * 56)
    failed = 0
    for name, ok, detail in checks:
        mark = "ok" if ok else "XX"
        if not ok:
            failed += 1
        print(f"  [{mark}] {name:12} {detail}")
    print("-" * 56)
    if failed:
        print(f"\n{failed} check(s) FAILED.")
        return 1
    print("\nAll checks passed. Offline plumbing is healthy.")
    return 0


# ── v2.10 operator commands ───────────────────────────────────────────


def run_kb_read(args) -> int:
    from suijin.modules.knowledge.lib.kb import read_doc

    try:
        source, path, content = read_doc(args.path, source=getattr(args, "source", None))
    except (FileNotFoundError, ValueError) as e:
        print(f"error: {e}")
        return 1
    print(f"--- [{source}] {path} ({len(content):,} chars) ---")
    print(content)
    return 0


def run_kb_diff(_args) -> int:
    from suijin.modules.knowledge.lib.kb import kb_diff

    d = kb_diff()
    if not d["built"]:
        print("Knowledge base NOT BUILT — run: suijin pull kb")
        return 1
    print(f"built: {str(d['built_at'])[:19]}")
    actions = []
    for name, row in d["sources"].items():
        flag = {"rebuild": "[rebuild]", "pull": "[pull]  ", "cache missing": "[nocach]"}.get(row["action"], "[ok]    ")
        idx = f"{row['indexed_docs']:,} docs" if row["indexed_docs"] is not None else "not indexed"
        newer = " cache-newer" if row["cache_newer_than_build"] else ""
        print(f"  {flag} {name:12} {idx}{newer}")
        if row["action"] in ("rebuild", "pull"):
            actions.append(name)
    if actions:
        print(f"\nstale/missing: {', '.join(actions)} — refresh with: suijin pull kb --sources {' '.join(actions)}")
    else:
        print("\nindex is up to date with cached tarballs.")
    return 0


def run_pull_cve(args) -> int:
    from suijin.modules.knowledge.lib.cve_mirror import kev_status, pull_kev

    if getattr(args, "status", False):
        st = kev_status()
        if not st:
            print("KEV mirror not built — run: suijin pull cve")
            return 1
        print(f"KEV mirror: {st['count']} actively-exploited CVEs (retrieved {str(st['retrieved'])[:19]})")
        return 0
    try:
        data = pull_kev(force=bool(getattr(args, "force", False)))
    except Exception as e:
        print(f"error: {e}")
        return 1
    print(f"KEV catalog mirrored: {data['count']} CVEs (no API key; refresh: suijin pull cve --force)")
    return 0


def run_creds(args) -> int:
    import getpass

    from suijin.modules.ops.lib import credential_vault as vault

    action = getattr(args, "creds_action", "list")

    def _pass(new: bool = False) -> str:
        if new:
            return getpass.getpass("New vault passphrase: ")
        return getpass.getpass("Vault passphrase: ")

    if action == "init":
        print(vault.init_vault(getpass.getpass("Set vault passphrase: ")))
        return 0
    if not vault.vault_exists():
        print("No vault — run: suijin creds init")
        return 1
    if action == "list":
        print(vault.list_credentials(_pass(), reveal=bool(getattr(args, "reveal", False))))
    elif action == "add":
        print(
            vault.add_credential(
                args.service,
                args.type or "password",
                args.value,
                username=args.username or "",
                notes=args.notes or "",
                passphrase=_pass(),
            )
        )
    elif action == "get":
        entries = [c for c in vault.load_vault(_pass()) if args.service in c.get("service", "")]
        for c in entries:
            print(f"{c.get('service')} | {c.get('type')} | {c.get('username', '')} | {c.get('value')}")
        if not entries:
            print(f"No credentials matching '{args.service}'.")
    elif action == "export":
        print(vault.export_credentials(_pass(), redact=not getattr(args, "plain", False)))
    return 0


def run_rules(args) -> int:
    from suijin.modules.ops.lib.governance import RULES_PATH, load_rules, validate_rules

    action = getattr(args, "rules_action", "validate")
    if action == "list":
        rules = load_rules()
        if not rules:
            print(f"No custom rules (create {RULES_PATH.name} — see docs for the schema)")
            return 0
        for r in rules:
            print(
                f"  {r.get('name', '?'):24} {r.get('field', 'body'):8} w{r.get('weight', 3)}  {r.get('pattern', '')[:50]}"
            )
        return 0
    problems = validate_rules()
    if not problems:
        n = len(load_rules())
        print(
            f"[ok] {RULES_PATH.name}: valid ({n} rule(s))"
            if RULES_PATH.exists()
            else "[--] no rules file (none needed)"
        )
        return 0
    for p in problems:
        print(f"[XX] {p}")
    return 1


def run_policy(args) -> int:
    from suijin.modules.ops.lib.governance import POLICY_PATH, load_policy, validate_policy

    action = getattr(args, "policy_action", "check")
    if action == "show":
        print(json.dumps(load_policy(), indent=2))
        return 0
    problems = validate_policy()
    if not POLICY_PATH.exists():
        print(f"[--] no policy file — defaults apply (private scopes only). Create {POLICY_PATH.name} to customize.")
        return 0
    if not problems:
        pol = load_policy()
        print(
            f"[ok] {POLICY_PATH.name}: valid — {len(pol['allowed_target_scopes'])} scopes, "
            f"{len(pol['blocked_tools'])} blocked tools, {len(pol['blocked_arg_patterns'])} arg patterns"
        )
        return 0
    for p in problems:
        print(f"[XX] {p}")
    return 1


def _run_swarm(
    action: str,
    coordinator: str = "",
    identity: str = "",
    agent_id: str = "",
    tui: bool = False,
    count: int = 1,
    sandbox: int = 0,
    force: bool = False,
    intent_text: str = "",
    swarm_name: str = "",
    mission: str = "",
    structured: bool = False,
    workers: int = 2,
    node: str = "host",
) -> int:
    """Dispatch swarm subcommands."""
    import types

    if action == "init":
        from suijin.server.swarm.lifecycle import run_swarm_init

        return run_swarm_init(
            types.SimpleNamespace(text=intent_text.split() if intent_text else [], name=swarm_name or "default")
        )
    if action == "intent":
        from suijin.server.swarm.lifecycle import run_swarm_intent

        return run_swarm_intent(intent_text, swarm_name or "default", force=force)
    if action == "hunt":
        from suijin.server.swarm.lifecycle import run_swarm_hunt

        structured = bool(structured)
        if structured:
            from suijin.server.swarm.structured import start_structured

            t = start_structured(intent_text,
                                 workers_per_cat=int(workers or 2),
                                 node=str(node or "host"))
            if not t.get("ok"):
                from rich.console import Console

                Console().print(f"[red]✗ structured start failed:[/red] {t.get('error')}")
                return 1
            from rich.console import Console

            Console().print(
                f"  [bold]structured swarm:[/bold] {t['title'][:60]}\n"
                f"  leader: [cyan]{t['leader']}[/cyan]\n"
                f"  supervisors: {sum(len(v) for v in t['supervisors'].values())} "
                f"(recon, exploitation, coder)\n"
                f"  workers: {sum(len(v) for v in t['workers'].values())} "
                f"(m3 cascade: {t['tiers']['m3'] or 'm2'})\n"
                f"  tiers: m1={t['tiers']['m1'] or 'unset'} m2={t['tiers']['m2'] or '→m1'} "
                f"m3={t['tiers']['m3'] or '→m2'}")
            return 0
        return run_swarm_hunt(intent_text, host_n=count, boxed_n=sandbox, force=force)
    if action == "tui":
        from suijin.server.swarm.tui_client import run as run_tui_client

        return run_tui_client(agent_id, swarm_name or "_default")
    if action == "control":
        from suijin.server.swarm.lifecycle import run_swarm_control

        return run_swarm_control()
    if action == "console":
        # THE OPERATOR CONSOLE is the swarm console now (operator ruling
        # 2026-11-07) — the hand-rolled curses console is retired.
        from suijin.modules.console.lib.operator_tui import main as _opmain

        return _opmain()
    if action == "say":
        from suijin.server.swarm.lifecycle import run_swarm_say

        return run_swarm_say(types.SimpleNamespace(message=intent_text))
    if action == "spawn":
        from suijin.server.swarm.lifecycle import run_swarm_spawn

        return run_swarm_spawn(types.SimpleNamespace(tui=tui, swarm=swarm_name, count=count, sandbox=sandbox, mission=mission))
    if action == "attach":
        from suijin.server.swarm.lifecycle import run_swarm_attach

        return run_swarm_attach(types.SimpleNamespace(agent_id=agent_id))
    if action == "start":
        from suijin.server.swarm.coordinator import run_swarm_start

        return run_swarm_start()
    if action == "status":
        from suijin.server.swarm.coordinator import run_swarm_status

        return run_swarm_status()
    if action == "pause":
        from suijin.server.swarm.lifecycle import run_swarm_pause

        return run_swarm_pause()
    if action == "resume":
        from suijin.server.swarm.lifecycle import run_swarm_resume

        return run_swarm_resume()
    if action == "stop":
        from suijin.server.swarm.lifecycle import run_swarm_stop_all

        return run_swarm_stop_all()
    if action == "agent":
        from suijin.server.swarm.agent import run_agent

        return run_agent(["--coordinator", coordinator, "--identity", identity])
    print(f"unknown swarm action: {action}")
    return 1


def run_providers(args) -> int:
    # --test flag: the setup wizard's quick check (2026-11-05)
    if getattr(args, "test", False):
        from suijin.modules.console.lib.setup_wizard import run_providers_test

        return run_providers_test()
    # AUDIT 2026-12-03: the bare verb returned None and did nothing — the help
    # line promises a probe, the operator got exit 0 and silence.
    return run_providers_full(args)


def _run_setup() -> int:
    from suijin.modules.console.lib.setup_wizard import run_setup

    return run_setup()


def run_providers_full(args) -> int:

    from suijin.modules.providers.lib import generate
    from suijin.modules.redteam.lib.red.config_loader import load_config

    cfg = load_config()
    if getattr(args, "all", False):
        chain = ["deepseek", "zai", "gemini", "anthropic", "amd", "huggingface"]
        try:
            from suijin.modules.providers.lib.registry import CHINA_KEYS, CLOUD_KEYS, LOCAL_KEYS, WESTERN_KEYS

            chain += CLOUD_KEYS + CHINA_KEYS + WESTERN_KEYS + LOCAL_KEYS
        except Exception:  # noqa: BLE001
            pass
        chain += [f"custom:{e['name']}" for e in (cfg.get("custom_providers") or []) if str(e.get("name", "")).strip()]
    else:
        chain = [cfg.get("provider", "deepseek")] + (cfg.get("fallback_providers") or [])
    ok_count = 0
    _env_map = {
        "zai": "ZAI_API_KEY",
        "deepseek": "DEEPSEEK_API_KEY",
        "gemini": "GEMINI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "amd": "AMD_API_KEY",
        "huggingface": "HF_TOKEN",
    }
    try:
        from suijin.modules.providers.lib.registry import KEY_ENV_BY_PROVIDER

        _env_map.update(KEY_ENV_BY_PROVIDER)
    except Exception:  # noqa: BLE001
        pass
    for provider in dict.fromkeys(chain):
        env = _env_map.get(provider, "")
        if env and not os.environ.get(env):
            print(f"  {provider:12} SKIP (no {env})")
            continue
        test_cfg = {**cfg, "provider": provider}
        t0 = time.time()
        try:
            out = generate(
                [{"role": "user", "content": "Reply with the single word: pong"}], test_cfg, max_tokens=8, retries=1
            )
        except Exception as e:
            out = f"Error: {e}"
        ms = int((time.time() - t0) * 1000)
        if str(out).startswith("Error:"):
            print(f"  {provider:12} FAIL ({ms} ms) — {str(out)[:90]}")
        else:
            ok_count += 1
            print(f"  {provider:12} ok ({ms} ms) — {str(out)[:40]!r}")
    print(f"\n{ok_count}/{len(set(chain))} provider(s) responding")
    return 0 if ok_count else 1


def run_module_manager(args) -> int:
    """`suijin module` — bare opens the Textual manager; verbs call the API."""
    from suijin.modules import manager as mgmt

    action = getattr(args, "module_action", "tui")
    try:
        if action == "tui":
            from suijin.modules.manager_tui import ModuleManager

            ModuleManager().run()
            return 0
        if action == "list":
            for e in mgmt.list_modules():
                mark = "●" if e["enabled"] else "○"
                print(f"  {mark} {e['tier']:12} {e['id']:20} v{e['version']}")
            return 0
        if action == "info":
            info = mgmt.module_info(args.id)
            print(f"{info['id']} v{info['version']} [{info['tier']}] enabled={info['enabled']}")
            print(f"  requires:    {', '.join(info['requires']) or '—'}")
            print(f"  permissions: {', '.join(info['permissions']) or '—'}")
            print(f"  source:      {info['source']}")
            return 0
        if action == "enable":
            print("enabled" if mgmt.set_enabled(args.id, True) else f"error: unknown module '{args.id}'")
            return 0 if mgmt.is_enabled(args.id) else 1
        if action == "disable":
            ok = mgmt.set_enabled(args.id, False)
            print("disabled (next boot)" if ok else f"error: unknown module '{args.id}'")
            return 0 if ok else 1
        if action == "install":
            print(mgmt.install(args.path, with_deps=bool(getattr(args, "with_deps", False))))
            return 0
        if action == "uninstall":
            mgmt.uninstall(args.id)
            print(f"{args.id}: uninstalled")
            return 0
    except mgmt.InstallError as e:
        print(f"error: {e}")
        return 1
    return 1


def run_module(args) -> int:
    from suijin.modules.tools.lib import module_sdk

    action = getattr(args, "module_action", "validate")
    if action == "init":
        try:
            mod_dir = module_sdk.scaffold_module(args.name)
        except (ValueError, FileExistsError) as e:
            print(f"error: {e}")
            return 1
        print(f"scaffolded {mod_dir.name}/ (manifest.json, main.py, skill.md)")
        print("implement main.py, then validate: suijin module validate " + mod_dir.name)
        return 0
    if action == "adopt":
        try:
            dest = module_sdk.adopt_addon(args.name)
        except (FileNotFoundError, FileExistsError, ValueError) as e:
            print(f"error: {e}")
            return 1
        print(f"adopted addon '{args.name}' -> {dest}")
        print("it now boots as a full pack (manifest, entry, skill); delete the addon folder when ready")
        return 0
    ok, problems = module_sdk.validate_module(args.name)
    if ok:
        print(f"[ok] module '{args.name}': manifest + implementation valid")
        return 0
    for p in problems:
        print(f"[XX] {p}")
    return 1


def run_skills_promote() -> int:
    """`suijin skills promote` — G47: critique tactics -> draft skills."""
    from suijin.modules.agent.lib.critique import promote_learnings

    print(promote_learnings(dry_run=True))
    print("\n(re-run programmatically with dry_run=False to write dormant _draft_*.md files)")
    return 0


def run_skills_decay() -> int:
    """`suijin skills decay` — G48: retirement candidates."""
    from suijin.modules.skills.entry import decay_report

    print(decay_report())
    return 0


def run_skills(args) -> int:
    from suijin.modules.tools.lib import self_improve as si

    action = getattr(args, "skills_action", "list")
    if action == "list":
        print(si.list_available_skills())
        return 0
    name = getattr(args, "name", "")
    if not name:
        print("error: skill name required (see: suijin skills)")
        return 1
    if action == "history":
        snaps = si.skill_history(name)
        if not snaps:
            print(f"No version history for '{name}' yet (snapshots are taken on every edit_skill).")
            return 0
        for s in snaps:
            print(f"  {s.name}  ({s.stat().st_size} bytes)")
        return 0
    if action == "diff":
        print(si.skill_diff(name, rev=getattr(args, "rev", None)))
        return 0
    if action == "rollback":
        print(si.skill_rollback(name, rev=getattr(args, "rev", None)))
        return 0
    return 1


def run_gateway_cmd(args) -> int:
    """`suijin gateway` — serve the desktop API. Prints the session token ONCE."""
    from suijin.modules.console.lib.gateway import serve

    serve(
        host=getattr(args, "host", "127.0.0.1"),
        port=int(getattr(args, "port", 7331)),
        token=getattr(args, "token", None),
    )
    return 0


def run_tokens_cmd(args) -> int:
    """`suijin tokens` — the true token tally with source attribution."""
    from suijin.modules.providers.lib import get_usage

    u = get_usage()
    if not u.get("calls"):
        print("no LLM calls recorded this session")
        return 0
    api_n = u.get("api_reported_calls", 0)
    est_n = u.get("estimated_calls", 0)
    print(f"calls: {u['calls']}  ({api_n} API-reported, {est_n} client-estimated)")
    print(f"tokens: {u['input_tokens']:,} in + {u['output_tokens']:,} out = {u['input_tokens'] + u['output_tokens']:,}")
    print(
        f"cost:   ${u['est_cost_usd']:.4f}" + ("" if u.get("priced") else "  (fallback rates — some models unpriced)")
    )
    for prov, d in sorted(u.get("by_provider", {}).items()):
        print(f"  {prov:10} {d['calls']:>4} calls  {d['input']:,} in  {d['output']:,} out  ${d['cost_usd']:.4f}")
    if est_n:
        print(
            "note: estimated calls use a client-side approximation (the API omitted usage); treat their share as +/-20%"
        )
    return 0


def run_kg_graph() -> int:
    """`suijin kg graph` — G49: mermaid export of the knowledge graph."""
    from suijin.modules.redteam.lib.intel.knowledge_graph import export_mermaid

    print(export_mermaid())
    return 0


def run_market_cmd(args) -> int:
    """`suijin market search|install|update|list` — F41-F43."""
    from suijin.modules import marketplace as mp

    action = getattr(args, "action", "list")
    idx = getattr(args, "index", None) or mp.DEFAULT_INDEX
    try:
        if action == "search":
            hits = mp.search(getattr(args, "name", "") or "", idx)
            if not hits:
                print("no matches")
                return 0
            for h in hits[:20]:
                print(f"  {h['id']:24} v{h.get('version', '?'):8} {str(h.get('description', ''))[:60]}")
            return 0
        if action == "install":
            out = mp.install_pack(getattr(args, "name", ""), idx)
        elif action == "update":
            out = mp.update_pack(getattr(args, "name", ""), idx)
        else:
            installed = mp.list_installed()
            if not installed:
                print("no user-installed packs (~/.suijin/modules is empty)")
                return 0
            for i in installed:
                print(f"  {i['id']:24} v{i['version']:8} {i['path']}")
            return 0
        print(out)
        return 1 if out.startswith("Error") else 0
    except (OSError, ValueError) as e:
        print(f"error: {e}")
        return 1


def run_engage_cmd(args) -> int:
    """`suijin engage <template> <target>` — C21 template application."""
    from suijin.modules.ops.lib import engagement_templates as et

    if getattr(args, "list", False):
        print(et.list_templates())
        return 0
    try:
        resolved = et.apply_template(getattr(args, "template", ""), getattr(args, "target", ""))
    except (FileNotFoundError, ValueError) as e:
        print(f"error: {e}")
        return 1
    print(json.dumps(resolved, indent=2))
    print("\nlaunch: suijin (config applied above; recipes: " + ", ".join(resolved.get("recipes", [])) + ")")
    return 0


def run_exploit_cmd(args) -> int:
    """`suijin exploit --yaml <file>` verifies an exploit.yaml; `--demo`
    runs a built-in local fixture. Without either, the legacy instant
    exploitation path runs."""
    from suijin.server.tools.lib.exploit_catalog import verify_exploit_yaml

    if getattr(args, "demo", False):
        return _run_exploit_demo()

    yaml_ref = str(getattr(args, "yaml", "") or "").strip()
    if yaml_ref:
        res = verify_exploit_yaml(
            yaml_ref,
            engagement=getattr(args, "engagement", "") or "default",
        )
        print(res["text"])
        return 0 if res.get("ok") else 1

    target = str(getattr(args, "target", "") or "").strip()
    if not target:
        print("usage: suijin exploit --yaml exploit.yaml   (or --demo to try it)")
        return 2
    from suijin.modules.redteam.lib.redteamer import run_exploit

    return int(run_exploit(target) or 0)


def _run_exploit_demo() -> int:
    """One-command tryout: local fixture + sample exploit.yaml + verdict."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from suijin.modules.platform.lib.workspace import WORKSPACE_DIR
    from suijin.server.tools.lib.exploit_catalog import verify_exploit_yaml

    class _DemoHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 — stdlib handler name
            if self.path.startswith("/api/v2/users/1"):
                body = b'{"id":1,"email":"admin@example.test","role":"admin"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path.startswith("/admin"):
                body = b"SUIJIN{demo_admin_panel}"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, *_args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _DemoHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        tmp = Path(WORKSPACE_DIR) / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        ypath = tmp / "exploit-demo.yaml"
        ypath.write_text(
            "name: Demo — unauthenticated admin record\n"
            "exp_id: EXP-001\n"
            "class: idor\n"
            f"target: http://127.0.0.1:{port}\n"
            "cvss: 7.5\n"
            "description: |\n  GET /api/v2/users/1 without auth returns the admin record. The endpoint trusts the caller and skips the session check.\n  A victim opening the crafted link executes script in the authenticated origin, and the same handler forwards OAuth codes.\n  Impact: admin profile exposure and OAuth code theft for any user who clicks the link.\n"
            "commands:\n"
            f"  - 'curl -s http://127.0.0.1:{port}/api/v2/users/1'\n"
            "Expected_result: '\"role\":\"admin\"'\n",
            encoding="utf-8",
        )
        print(f"[demo] fixture: http://127.0.0.1:{port}/api/v2/users/1")
        print(f"[demo] yaml:    {ypath}\n")
        res = verify_exploit_yaml(str(ypath), engagement="demo")
        print(res["text"])
        return 0 if res.get("ok") else 1
    finally:
        srv.shutdown()
        srv.server_close()


def run_load_cmd(args) -> int:
    """`suijin load [file.sje]` — resume a saved engagement (state restored,
    agent continues with full memory). No argument: pick from the ten
    newest bundles (nobody memorizes timestamped filenames)."""
    from suijin.modules.tools.lib import engagement_bundle as eb

    ref = getattr(args, "bundle", None)
    if not str(ref or "").strip():
        picked = eb.pick_bundle()
        if picked is None:
            return 1
        ref = str(picked)
    try:
        return eb.resume_engagement(ref)
    except ValueError as e:
        print(f"error: {e}")
        return 1


def run_resume_cmd(args) -> int:
    """`suijin resume [slug]` — continue an interrupted engagement from its
    EVENT LOG (events.jsonl), not a bundle. The log is the durable truth;
    no .sje needed. No argument: pick from unfinished engagements.
    `--list`: enumerate them."""
    from suijin.modules.ops.lib.journal_resume import main as _jr_main

    argv = []
    ref = str(getattr(args, "ref", "") or "").strip()
    if ref:
        argv.append(ref)
    if getattr(args, "list_journals", False):
        argv.append("--list")
    return _jr_main(argv)


def _daemon_mod():
    """The daemon module, lazily (boundary rule): spawn/attach/stop/list."""
    from suijin.modules.ops.lib import daemon

    return daemon


def run_daemon_start(args) -> int:
    return _daemon_mod().run_daemon_start(args)


def run_attach_cmd(args) -> int:
    return _daemon_mod().attach_daemon(getattr(args, "id", "") or "")


def run_stop_cmd(args) -> int:
    return _daemon_mod().stop_daemon(getattr(args, "id", "") or "")


def run_ps_cmd(args) -> int:
    return _daemon_mod().list_daemons()


def run_tui_cmd(args) -> int:
    """`suijin tui "<objective>"` — the classic IN-PROCESS engagement: the
    live graph in this terminal (in-process commands work, and closing the
    console kills the run). The daemon is the default; this is the opt-out.
    """
    from suijin.modules.platform.lib.config_loader import load_config
    from suijin.modules.redteam.lib.redteamer import run_red_team

    config = load_config()
    objective = str(getattr(args, "objective", "") or "").strip()
    if not objective:
        if not sys.stdin.isatty():
            print('usage: suijin tui "<objective>"')
            return 2
        try:
            objective = input("\nTarget / Objective  ").strip()
        except (KeyboardInterrupt, EOFError):
            print("cancelled")
            return 130
        if not objective:
            return 2
    run_red_team(config, objective)
    return 0


def run_suijind_run(args) -> int:
    """`suijind run "<objective>"` — start a detached engagement and follow
    it. The daemon is a plain child process: no root, no service, no ports."""
    _d = _daemon_mod()
    objective = str(getattr(args, "objective", "") or "").strip()
    if not objective:
        # bare `suijind` (no verb): ask for the objective, then run it
        if not sys.stdin.isatty():
            print('usage: suijind "<objective>"   (or: suijind run "<objective>")')
            print("       suijind ps | attach <id> | stop <id>")
            return 2
        print()
        try:
            objective = input("Target / Objective  ").strip()
        except (KeyboardInterrupt, EOFError):
            print("cancelled")
            return 130
        if not objective:
            return 2
        return _d.launch_and_attach(objective, resume_ref="", overrides={}, attach=True)
    overrides = {}
    for kv in getattr(args, "set", []) or []:
        if "=" in str(kv):
            k, v = str(kv).split("=", 1)
            if k.strip():
                overrides[k.strip()] = _daemon_mod().coerce_setting(v)
    return _d.launch_and_attach(
        objective,
        resume_ref=str(getattr(args, "resume", "") or "").strip(),
        overrides=overrides,
        attach=bool(getattr(args, "attach", True)),
        wait=float(getattr(args, "wait", 0.0) or 0.0),
    )


def run_suijind(args) -> int:
    """`suijind` with no verb — the same as `suijind run` (asks for the
    objective). Kept separate so the group always has a working default."""
    args = _Namespace_with(**{"objective": "", "attach": True, "set": [], "resume": "", "wait": 0.0})
    return run_suijind_run(args)


class _Namespace_with:
    """Tiny arg shim: the bare `suijind` path builds the same namespace the
    `suijind run` parser would, so one code path serves both."""

    def __init__(self, **kw):
        self.__dict__.update(kw)


def run_daemon_child_cmd(args) -> int:
    """Internal: the DETACHED child entry (spawned by suijin daemon start)."""
    return _daemon_mod().run_daemon_child(getattr(args, "id", "") or "")


def run_prompt_cmd(args) -> int:
    """`suijin prompt [show|reset|diff]` — the operator-editable system prompt."""
    from suijin.modules.agent.lib.prompts import prompt_file as pf

    action = getattr(args, "action", "") or "show"
    p = pf.prompt_path()
    if action == "reset":
        print(f"regenerated (previous backed up): {pf.reset()}")
        return 0
    if action == "diff":
        import difflib

        gen = pf.generated_core().splitlines()
        usr = pf.user_zone().splitlines()
        delta = list(difflib.unified_diff(gen, usr, fromfile="generated", tofile="your prompt", lineterm="", n=1))
        print("\n".join(delta[:80]) if delta else "your prompt matches the generated core")
        return 0
    if not p.is_file():
        print("no prompt.md yet — it is created at the next engagement boot (or: suijin prompt reset)")
        return 0
    text = p.read_text(encoding="utf-8", errors="replace")
    print(f"path: {p}")
    print("edit freely ABOVE the marker line; suijin refreshes only below it.")
    print("overrides: '@suijin override completion-gate | guardrails'\n")
    print(text[:4000] + ("\n… (truncated — open the file to edit)" if len(text) > 4000 else ""))
    return 0


def run_theater_cmd(args) -> int:
    """`suijin theater` — C26 animated session replay."""
    import json as _json

    from suijin.modules.platform.lib.workspace import artifact_dir
    from suijin.modules.tools.lib.theater import render_frames

    sdir = artifact_dir("sessions")
    sessions = sorted(sdir.glob("*.json")) if sdir.is_dir() else []
    if not sessions:
        print("no saved sessions")
        return 1
    data = _json.loads(sessions[-1].read_text())
    print(f"replaying: {data.get('objective', '?')[:60]}")
    for frame in render_frames(data.get("iterations") or []):
        print(frame)
    return 0


def run_wordlist_cmd(action: str, name: str) -> int:
    """`suijin wordlist list|fetch` — F45 hub."""
    from suijin.modules.knowledge.lib import wordlist_hub

    print(wordlist_hub.catalog() if action == "list" else wordlist_hub.fetch(name))
    return 0


def run_plan_cmd(args) -> int:
    """`suijin plan "<objective>"` — ordered subtask decomposition."""
    from suijin.modules.agent.lib.decompose import decompose, render

    cfg = {}
    try:
        with open(os.path.join(_PKG_DIR, "config.json")) as f:
            cfg = json.load(f)
    except OSError:
        pass

    def _gen(messages, config=None, **kw):
        from suijin.modules.providers.lib import generate

        return generate(messages, {**cfg, **(config or {})})

    print(render(decompose(getattr(args, "objective", ""), cfg, _gen)))
    return 0


def run_module_test(args) -> int:
    """`suijin module test <name>` — F44 pack harness."""
    from suijin.modules.tools.lib.module_sdk import test_pack

    ok, lines = test_pack(getattr(args, "name", ""))
    for ln in lines:
        print(ln)
    print(f"\n{'PASS' if ok else 'FAIL'}: {getattr(args, 'name', '?')}")
    return 0 if ok else 1


def run_recipes_cmd(args) -> int:
    """`suijin recipes [list|mine]` — macros + mined proposals."""
    from suijin.modules.tools.lib.recipes import mine_recipes, recipe_list

    action = getattr(args, "action", "list") or "list"
    if action == "mine":
        print(mine_recipes())
    else:
        print(recipe_list())
    return 0


def run_profile_cmd(args) -> int:
    """`suijin profile` — prompt budget profile of the newest saved session."""
    import json

    from suijin.modules.agent.lib.profiler import render
    from suijin.modules.platform.lib.workspace import artifact_dir

    sdir = artifact_dir("sessions")
    sessions = sorted(sdir.glob("*.json")) if sdir.is_dir() else []
    if not sessions:
        print("no saved sessions yet")
        return 1
    data = json.loads(sessions[-1].read_text())
    print(f"session: {data.get('objective', '?')[:60]} ({sessions[-1].name})")
    if not data.get("prompt_profile"):
        print("this session predates the profiler — run a new engagement")
        return 0
    pseudo_state = {
        "_prompt_profile": data.get("prompt_profile"),
        "_prompt_profile_trend": data.get("prompt_profile_trend", []),
    }
    print(render(pseudo_state))
    return 0


def run_operator(demo: bool = False) -> int:
    """The multi-agent command center TUI."""
    from suijin.modules.console.lib.operator_tui import main as _op_main

    return _op_main(demo=demo)


def run_lab(mode: str) -> int:
    """Suijin Lab — the one target. up/down/reset/status/telemetry."""
    import json as _json

    from suijin.lab.northbridge import supervisor

    if mode == "up":
        print(_json.dumps(supervisor.up(reset=True)))
    elif mode == "down":
        supervisor.down()
        print("lab down")
    elif mode == "reset":
        supervisor.down()
        print(_json.dumps(supervisor.up(reset=True)))
    elif mode == "telemetry":
        for rec in supervisor.telemetry():
            print(f"  {rec['t']}  {rec['edge']:22} {rec['detail']}")
    else:
        st = supervisor.status()
        print("Suijin Lab — northbridge")
        for r in st["running"]:
            print(f"  running: {r}")
        for d in st["down"]:
            print(f"  down:    {d}")
        print(f"  telemetry edges: {st['telemetry_edges']}")
    return 0


def run_mesh_port() -> int:
    """One JSON line: a live mesh node on THIS machine (id + wire port).

    `ssh <host> suijin mesh-port` is how a remote /connect discovers the
    port — it reads the REGISTRY (any process can; the node itself may be
    a TUI, a daemon, anything), picking the freshest-beat node that is
    alive and serving."""
    import contextlib as _cl
    import json as _json
    import os as _os
    import time as _time
    from pathlib import Path as _P

    from suijin.modules.agent.lib import mesh

    live = []
    with _cl.suppress(OSError):
        for f in _P(mesh.mesh_dir()).glob("*.json"):
            if f.name.endswith("-state.json") or f.name == "remote-peers.json":
                continue
            try:
                rec = _json.loads(f.read_text())
                pid = int(rec.get("pid") or 0)
                port = int(rec.get("port") or 0)
                beat = float(rec.get("beat") or 0)
            except Exception:  # noqa: BLE001 — foreign/broken files skipped
                continue
            if not pid or not port or _time.time() - beat > mesh.STALE_S:
                continue
            try:
                _os.kill(pid, 0)
            except (ProcessLookupError, PermissionError):
                continue
            live.append({"id": f"node-{pid}", "pid": pid, "port": port, "beat": beat})
    if not live:
        print(_json.dumps({"error": "no live mesh node on this machine"}))
        return 1
    live.sort(key=lambda r: -r["beat"])  # freshest first
    print(_json.dumps({"nodes": live}))
    return 0


def run_clean(args) -> int:
    from suijin.modules.ops.lib.housekeeping import clean_workspace

    print(clean_workspace(apply=bool(getattr(args, "apply", False)), age_days=int(getattr(args, "days", 30))))
    return 0


def run_notify(args) -> int:
    from suijin.modules.ops.lib import notify

    action = getattr(args, "notify_action", "send")
    if action == "test":
        if not notify.load_config():
            print(notify.write_example_config())
            return 0
        for line in notify.send("suijin", "notification test — channel works"):
            print(f"  {line}")
        return 0
    if action == "send":
        msg = " ".join(getattr(args, "message", []) or [])
        if not msg:
            print("error: message required — suijin notify send 'engagement finished'")
            return 1
        for line in notify.send("suijin", msg):
            print(f"  {line}")
        return 0
    return 1


def run_debug(args) -> int:
    """Operator debugging, first-class (2026-10-29): the grep recipes the
    operator ran BY HAND become subcommands. Everything non-interactive
    and scriptable, like the rest of the console."""
    import glob
    import re as _re
    import subprocess as _sp
    from pathlib import Path as _P

    home = _P.home() / ".suijin"
    engs = home / "engagements"

    def _resolve(name: str) -> _P:
        p = _P(name).expanduser()
        if p.is_dir() and (p / "audit_trails").exists():
            return p
        if name == "latest" or not name:
            cands = sorted(c for c in glob.glob(str(engs / "*_*")) if _P(c).name[0].isdigit())
            if not cands:
                raise SystemExit("no engagements found")
            return _P(cands[-1])
        guess = engs / name
        if guess.is_dir():
            return guess
        raise SystemExit(f"not an engagement dir: {name}")

    act = getattr(args, "debug_action", "")
    if act == "job":
        from rich.console import Console as _RC
        from rich.table import Table as _RT

        from suijin.modules.tools.lib.formatters import status_style

        rc = _RC()
        # DEGRADE GRACEFULLY (2026-10-29, read-my-own-output catch): rich
        # keeps UNICODE box borders even when piped — mojibake in logs.
        # Interactive ⇒ colored tables; piped ⇒ clean plain text lines.
        pretty = rc.is_terminal

        def _lines(title: str, rows: list[str]) -> None:
            if pretty:
                t = _RT(title=title, show_lines=False)
                t.add_column(no_wrap=False)
                for r in rows:
                    t.add_row(r)
                rc.print(t)
            else:
                print(f"== {title} ==")
                for r in rows:
                    print(r[:200].encode("ascii", "replace").decode())

        target = _P(args.path).expanduser()
        if target.is_dir():
            jobs = sorted(glob.glob(str(target / "toollogs" / "job_output_*.txt")))
            if not jobs:
                raise SystemExit("no job_output files in that engagement")
            target = _P(jobs[-1])
        if not target.is_file():
            raise SystemExit(f"no such file: {target}")
        text = target.read_text(errors="replace")
        nonprogress = [ln for ln in text.splitlines() if not _re.search(r"::.*::|^\s*$|^\d+/\d+\s*$", ln)]
        status_hits: dict[str, int] = {}
        for m in _re.finditer(r'[" ]status[" :]+(\d{3})', text):
            status_hits[m.group(1)] = status_hits.get(m.group(1), 0) + 1
        urls = sorted(set(_re.findall(r"https?://[^\s\"']+", text)))
        header = f"== {target.name}: {len(text)} bytes, {len(nonprogress)} non-progress lines, {len(urls)} URL(s)"
        if pretty:
            rc.print(f"[bold]{header}[/bold]")
            if status_hits:
                st = _RT(title="status hits", show_header=True, header_style="bold")
                st.add_column("code", justify="right")
                st.add_column("count", justify="right")
                for code in sorted(status_hits):
                    st.add_row(code, str(status_hits[code]), style=status_style(int(code)))
                rc.print(st)
        else:
            print(header)
            if status_hits:
                print("== status hits:", {k: status_hits[k] for k in sorted(status_hits)})
        _lines(f"non-progress lines ({len(nonprogress)})", [ln[:160] for ln in nonprogress[:80]])
        if urls:
            _lines(f"result URLs ({len(urls)})", urls[:40])
        return 0

    if act == "trail":
        from rich.console import Console as _RC
        from rich.table import Table as _RT

        rc = _RC()
        pretty = rc.is_terminal
        eng = _resolve(args.engagement)
        steps_f = eng / "audit_trails" / "agent_steps.jsonl"
        if not steps_f.is_file():
            raise SystemExit(f"no agent_steps.jsonl in {eng}")
        fails: dict[str, list[str]] = {}
        for ln in steps_f.read_text(errors="replace").splitlines():
            try:
                rec = json.loads(ln)
            except Exception:
                continue
            if str(rec.get("outcome", "")).startswith("ok"):
                continue
            key = f"{rec.get('name', '?')} [{rec.get('outcome', '?')}]"
            fails.setdefault(key, []).append(str(rec.get("detail", ""))[:100])
        total = sum(len(v) for v in fails.values())
        if not fails:
            (
                rc.print(f"[green]== {eng.name}: zero failures — clean run[/green]")
                if pretty
                else print(f"== {eng.name}: zero failures — clean run")
            )
            return 0
        if pretty:
            rc.print(f"[bold]== {eng.name}[/bold]: {total} non-ok step(s)")
            ft = _RT(title="failures by tool", show_header=True, header_style="bold")
            ft.add_column("×", justify="right", style="red")
            ft.add_column("tool [outcome]")
            ft.add_column("last detail", overflow="fold")
            for key, details in sorted(fails.items(), key=lambda kv: -len(kv[1])):
                ft.add_row(str(len(details)), key, details[-1])
            rc.print(ft)
        else:
            print(f"== {eng.name}: {total} non-ok step(s)")
            for key, details in sorted(fails.items(), key=lambda kv: -len(kv[1])):
                print(f"  {len(details):>4}x {key}")
                print(f"        last: {details[-1]}")
        return 0

    if act == "logs":
        eng = _resolve(args.engagement)
        log = eng / "log"
        print(f"== {eng.name} log (tail {args.n}) ==")
        if log.is_file():
            _sp.run(["tail", "-n", str(args.n), str(log)])
        else:
            print("(no engagement log file)")
        diag = home / "logs" / "diag.log"
        if diag.is_file():
            print("== diag.log (tail 15) ==")
            _sp.run(["tail", "-n", "15", str(diag)])
        return 0

    print("suijin debug {job|trail|logs} — run with -h for details")
    return 0


def run_panic(args) -> int:
    from suijin.modules.ops.lib.panic import panic

    print(panic(dry_run=bool(getattr(args, "dry_run", False))))
    return 0


def run_compliance(args) -> int:
    from suijin.modules.ops.lib.compliance import load_findings, map_findings, render

    findings = load_findings(getattr(args, "engagement", None))
    if not findings:
        print(
            "No findings recorded for this engagement (findings land in the engagement's audit_trails/ during engagements)."
        )
        return 0
    print(render(map_findings(findings)))
    return 0


_KNOWN_VERBS = frozenset(
    {
        "api",
        "doctor",
        "setup",
        "swarm",
        "agent",
        "debug",
        "selftest",
        "status",
        "version",
        "env",
        "custom",
        "tools",
        "capability",
        "modules",
        "workspace",
        "reports",
        "sessions",
        "clean",
        "wordlist",
        "gateway",
        "tokens",
        "kg",
        "market",
        "engage",
        "exploit",
        "load",
        "resume",
        "prompt",
        "theater",
        "plan",
        "recipes",
        "profile",
        "skills",
        "export",
        "replay",
        "bench",
        "pack",
        "box",
        "container",
        "install",
        "authorize",
        "auth",
        "capture",
        "sandbox",
        "browser",
        "ledger",
        "complexity",
        "system",
        "web",
        "ingest",
        "bb-scope",
        "kb",
        "pull",
        "creds",
        "rules",
        "policy",
        "providers",
        "module",
        "notify",
        "compliance",
        "panic",
        "config",
        "daemon",
        "daemon-run",
        "suijind",
        "ps",
        "attach",
        "stop",
        "tui",
        "mesh-port",
        "operator",
        "lab",
    }
)


def is_known_verb(word: str) -> bool:
    """True when word is a suijin CLI verb (container argv dispatch uses
    this so pytest's argv never gets dispatched to the CLI)."""
    return str(word or "").strip() in _KNOWN_VERBS


def _run_box_cli(argv: list) -> int:
    # `box image …` — the sandbox TEMPLATE (hypervisor), intercepted
    # before the box engine's machine verbs
    vals = [str(v) for v in (argv or [])]
    if vals and vals[0] == "image":
        return run_box_image_cmd(vals[1] if len(vals) > 1 else "status")
    from suijin.server.box.cli import run_box_cli

    return run_box_cli(vals)


def main(argv=None):
    import warnings

    from suijin.modules.platform.lib import runtime as _runtime
    from suijin.modules.platform.lib.config_models import CostCapWarning

    # THE BOOT CONTRACT: the launcher execs this file as a SCRIPT, so the
    # service registry, workspace layout, and module boot semantics never
    # happen unless main() does it (the live-TUI gap: /sessions, /report,
    # /audit all answered 'NoneType is not callable' because nothing
    # registered their services). Idempotent — doctor's own call is a no-op
    # after this.
    _runtime.init_runtime()
    warnings.filterwarnings("ignore", category=CostCapWarning)  # one red line in engagements instead
    warnings.filterwarnings("ignore", message=".*allowed_objects.*")  # any category — langchain uses its own base class

    # FIRST BOOT: no config at all → the wizard runs before anything
    # else (once; config.json existing means bootstrapped). Every real
    # verb needs a provider configured — better asked on first touch.
    with contextlib.suppress(Exception):
        from suijin.modules.platform.lib.workspace import WORKSPACE_DIR as _wsd

        if not (_wsd / "config.json").exists() and not (Path.home() / ".suijin" / "config" / "config.json").exists():
            argv_list = list(argv if argv is not None else sys.argv[1:])
            if not argv_list or argv_list[0] in ("setup", "tui"):
                from suijin.modules.console.lib.setup_wizard import run_setup

                return run_setup()

    parser = argparse.ArgumentParser(
        prog="suijin",
        description="Suijin — autonomous red teaming. Run bare to launch the TUI; subcommands are non-interactive.",
    )
    parser.add_argument("--version", action="version", version=f"suijin {_ver()}")
    sub = parser.add_subparsers(dest="command")

    # Simple offline verbs — every one is scriptable and exits 0 on success.
    SIMPLE_COMMANDS = {
        "doctor": ("verify the environment is ready", run_doctor),
        "selftest": ("offline smoke test — no network, no API keys", run_selftest),
        "status": ("one-page system status summary", run_status),
        "version": ("print version, python, and package details", run_version),
        "env": ("show API key presence (names only, never values)", run_env),
        "custom": ("add an OpenAI-compatible provider — your base URL + API key (anything)", run_custom),
        "capability": ("no-orphan-code audit: routes ↔ catalog parity + pack integrity (CI gate)", run_capability),
        "modules": ("list loaded module packs", run_modules_list),
        "workspace": ("workspace layout, usage, and symlink health", run_workspace_status),
        "reports": ("list engagement reports", run_reports_list),
        "sessions": ("list saved engagement sessions", run_sessions_list),
    }
    for name, (help_text, fn) in SIMPLE_COMMANDS.items():
        p = sub.add_parser(name, help=help_text)
        p.set_defaults(func=lambda _a, _fn=fn: _fn())

    tools_p = sub.add_parser("tools", help="list all agent tools with availability")
    tools_p.add_argument(
        "--manifest",
        action="store_true",
        help="show the declarative install contract: platforms, prereqs, first install line",
    )
    tools_p.set_defaults(func=lambda a: run_tools_list(manifest=a.manifest))

    opp = sub.add_parser("operator", help="multi-agent command center: live dashboard for all running engagements")
    opp.add_argument("--demo", action="store_true", help="render with mock data (no live agents needed)")
    opp.set_defaults(func=lambda a: run_operator(a.demo))

    labp = sub.add_parser("lab", help="Suijin Lab (northbridge): up/down/reset/status/telemetry")
    labp.add_argument("mode", nargs="?", default="status", choices=["up", "down", "reset", "status", "telemetry"])
    labp.set_defaults(func=lambda a: run_lab(a.mode))

    # the box — a sealed linux environment that runs suijin and its tools
    # (orbstack first, docker fallback; `suijin box` with no verb opens
    # the manager tui)
    # the swarm — multi-agent coordination (2026-11-05)
    swarm_cmd = sub.add_parser("swarm", help="multi-agent swarm: init, add work, spawn agents")
    swarm_sub = swarm_cmd.add_subparsers(dest="swarm_action")

    init_p = swarm_sub.add_parser("init", help="start the coordinator (optionally queue an intent)")
    init_p.add_argument("text", nargs="*", help="intent to queue on init")
    init_p.add_argument("--name", default="default", help="swarm name")
    init_p.set_defaults(func=lambda a: _run_swarm("init", intent_text=" ".join(a.text), swarm_name=a.name))

    intent_p = swarm_sub.add_parser("intent", help="add work to the queue (appends, never replaces)")
    intent_p.add_argument("text", nargs="+", help="what the agent should do")
    intent_p.add_argument("--swarm", default="", help="swarm name (default: most recent)")
    intent_p.add_argument("--force", action="store_true", help="skip the prior-work gate (genuinely new work)")
    intent_p.set_defaults(func=lambda a: _run_swarm("intent", intent_text=" ".join(a.text), swarm_name=a.swarm, force=a.force))

    tui_p = swarm_sub.add_parser("tui", aliases=["watch"], help="the engagement TUI on one agent — thought/❯tool/result, live from the bus")
    tui_p.add_argument("agent", help="agent id or any fragment")
    tui_p.add_argument("--engagement", default="_default", help="engagement dir (default _default)")
    tui_p.set_defaults(func=lambda a: _run_swarm("tui", agent_id=a.agent, swarm_name=a.engagement))

    say_p = swarm_sub.add_parser("say", help='message every live agent mid-engagement ("what to say")')
    say_p.add_argument("message", nargs="+", help="the message to interject into agent conversations")
    say_p.set_defaults(func=lambda a: _run_swarm("say", intent_text=" ".join(a.message)))

    hunt_p = swarm_sub.add_parser("hunt", help="start a hunt by TITLE — agents follow it directly (no intents needed)")
    hunt_p.add_argument("title", nargs="+", help="the engagement title; agents work it as their standing mission")
    hunt_p.add_argument("--host", type=int, default=0, metavar="N", help="N host-process agents")
    hunt_p.add_argument("--boxed", type=int, default=0, metavar="N", help="N boxed agents (disposable containers)")
    hunt_p.add_argument("--force", action="store_true", help="override the memory pre-flight guard")
    hunt_p.add_argument("--structured", action="store_true", help="M1 leader → M2 supervisors → M3 workers hierarchy (model_1 required)")
    hunt_p.add_argument("--workers", type=int, default=2, metavar="N", help="structured: M3 workers per category (default 2)")
    hunt_p.add_argument("--node", choices=["host", "box"], default="host", help="structured: single node type (default host)")
    hunt_p.set_defaults(func=lambda a: _run_swarm("hunt", intent_text=" ".join(a.title), count=a.host, sandbox=a.boxed, force=a.force, structured=a.structured, workers=a.workers, node=a.node))

    ctrl_p = swarm_sub.add_parser("control", help="full-screen hub: swarm state + every action")
    ctrl_p.set_defaults(func=lambda a: _run_swarm("control"))

    console_p = swarm_sub.add_parser("console", help="live dashboard: system / agents / intents / findings / details")
    console_p.add_argument("--poll", type=float, default=2.0, help="refresh seconds (default 2)")
    console_p.set_defaults(func=lambda a: _run_swarm("console", count=int(a.poll * 1000)))

    spawn_p = swarm_sub.add_parser("spawn", help="spawn agent(s) — --tui shows in this terminal, -N for multiple, --sandbox N for boxed agents")
    spawn_p.add_argument("--tui", action="store_true", help="full TUI in this terminal")
    spawn_p.add_argument("--swarm", default="", help="swarm name (default: first with open intents)")
    spawn_p.add_argument("--count", "-N", type=int, default=1, help="how many agents (local: share one process)")
    spawn_p.add_argument("--sandbox", type=int, default=0, metavar="N", help="N agents in disposable boxes (hypervisor)")
    spawn_p.add_argument("--mission", default="", metavar="TITLE", help="standing mission (the engagement title) — agents follow it when the queue is dry")
    spawn_p.set_defaults(func=lambda a: _run_swarm("spawn", tui=a.tui, swarm_name=a.swarm, count=a.count, sandbox=a.sandbox, mission=a.mission))

    attach_p = swarm_sub.add_parser("attach", aliases=["view"], help="view a live agent's output")
    attach_p.add_argument("agent_id", nargs="?", default="", help="agent id (default: latest)")
    attach_p.set_defaults(func=lambda a: _run_swarm("attach", agent_id=a.agent_id))

    swarm_sub.add_parser("status", help="all swarms, agents, intents").set_defaults(func=lambda a: _run_swarm("status"))
    swarm_sub.add_parser("pause", help="freeze all agents (resume exactly where they were)").set_defaults(
        func=lambda a: _run_swarm("pause")
    )
    swarm_sub.add_parser("resume", help="wake all paused agents").set_defaults(func=lambda a: _run_swarm("resume"))
    swarm_sub.add_parser("stop", help="kill everything").set_defaults(func=lambda a: _run_swarm("stop"))
    swarm_cmd.set_defaults(func=lambda a: _run_swarm("status"))

    agent_cmd = sub.add_parser("agent", help="headless swarm agent (connects to a coordinator)")
    agent_cmd.add_argument("--coordinator", required=True, help="host:port of the coordinator")
    agent_cmd.add_argument("--identity", default="", help="agent identity")
    agent_cmd.set_defaults(func=lambda a: _run_swarm("agent", coordinator=a.coordinator, identity=a.identity))

    boxp = sub.add_parser(
        "box", aliases=["container"], help="the box: build/start/enter a sealed linux environment for suijin"
    )
    boxp.add_argument(
        "verb",
        nargs="*",
        help="build · start · stop · enter · shell · adopt · unadopt · status · refresh · update · destroy — or nothing for the tui",
    )
    boxp.add_argument("--no-archive", action="store_true", help="destroy without archiving engagements")
    boxp.set_defaults(
        func=lambda a: _run_box_cli(
            (getattr(a, "verb", None) or []) + (["--no-archive"] if getattr(a, "no_archive", False) else [])
        )
    )

    # sandbox: the hypervisor — disposable agent boxes (advanced)
    sbx = sub.add_parser("sandbox", help="agent sandboxes — disposable boxes from the cached template image")
    sbx_sub = sbx.add_subparsers(dest="sbx_action")
    sbx_sub.add_parser("ls", help="every sandbox: name, state, age").set_defaults(func=lambda a: run_sandbox_cmd("ls"))
    logs_p = sbx_sub.add_parser("logs", help="an agent box's recent output")
    logs_p.add_argument("name", help="sandbox name from `sandbox ls`")
    logs_p.add_argument("--tail", type=int, default=40)
    logs_p.set_defaults(func=lambda a: run_sandbox_cmd("logs", a.name, a.tail))
    stop_p = sbx_sub.add_parser("stop", help="remove one sandbox (data survives — it lives on the host)")
    stop_p.add_argument("name")
    stop_p.set_defaults(func=lambda a: run_sandbox_cmd("stop", a.name))
    sbx_sub.add_parser("gc", help="remove ALL sandboxes + the warm pile (engagement data survives)").set_defaults(
        func=lambda a: run_sandbox_cmd("gc")
    )
    summon_p = sbx_sub.add_parser("summon", help="pre-create N idle boxes (no agent, no intent — used by the next engagement)")
    summon_p.add_argument("n", type=int, help="idle boxes to keep in the warm pile")
    summon_p.set_defaults(func=lambda a: run_sandbox_cmd("summon", n=a.n))
    sbx_sub.add_parser("destroy-idle", help="destroy idle boxes (warm pile + stopped; running agents untouched)").set_defaults(
        func=lambda a: run_sandbox_cmd("destroy-idle")
    )
    shell_p = sbx_sub.add_parser("shell", help="shell into a sandbox (interactive)")
    shell_p.add_argument("name")
    shell_p.set_defaults(func=lambda a: run_sandbox_cmd("shell", a.name))
    sbx.set_defaults(func=lambda a: run_sandbox_cmd("ls"))

    sysp = sub.add_parser("system", help="system stats — cpu, memory pressure, ssd load, network (measured)")
    sysp.set_defaults(func=lambda a: run_system_cmd())

    cx = sub.add_parser("complexity", help="switch operator mode (basic · advanced) — gates the swarm tooling")
    cx.add_argument("mode", nargs="?", default="", help="basic | advanced (no arg = show current)")
    cx.set_defaults(func=lambda a: run_complexity_cmd(a.mode))

    web_p = sub.add_parser("web", help="the web console — agents, traffic, findings, graph, mesh chat (localhost)")
    web_p.add_argument("--port", type=int, default=8790)
    web_p.set_defaults(func=lambda a: run_web_cmd(a.port))

    api_p = sub.add_parser("api", help="the keyed read-only API — explicit start, port 8741, key on every route")
    api_sub = api_p.add_subparsers(dest="api_cmd", required=True)
    api_start = api_sub.add_parser("start", help="start the API server")
    api_start.add_argument("--port", type=int, default=8741)
    api_start.add_argument("--show-key", action="store_true", help="print the API key after start")
    api_p.set_defaults(func=lambda a: _run_api(a.port if a.api_cmd == "start" else 8741))

    ing = sub.add_parser("ingest", help="proxy your browsing into the traffic index — human traffic becomes the asset graph")
    ing.add_argument("--port", type=int, default=0, help="proxy port (default: settings ingest_port or 8080)")
    ing.add_argument("--upstream", default="", help="chain through another proxy (host:port — Burp, Caido, corporate)")
    ing.set_defaults(func=lambda a: run_ingest_cmd(a.port, a.upstream))

    led = sub.add_parser("ledger", help="tested ledger — dead regions per target, with age (stale = retest)")
    led.add_argument("target", nargs="?", default="", help="filter by target domain (default: all)")
    led.set_defaults(func=lambda a: run_ledger_cmd(a.target))

    brw = sub.add_parser("browser", help="the shared browser daemon — one chromium, per-agent sessions")
    brw_sub = brw.add_subparsers(dest="brw_action")
    brw_sub.add_parser("start", help="start the daemon in the background").set_defaults(
        func=lambda a: run_browser_cmd("start"))
    brw_sub.add_parser("stop", help="stop the daemon").set_defaults(func=lambda a: run_browser_cmd("stop"))
    brw_sub.add_parser("status", help="is it up? which engine? contexts?").set_defaults(
        func=lambda a: run_browser_cmd("status"))
    brw.set_defaults(func=lambda a: run_browser_cmd("status"))

    mp = sub.add_parser("mesh-port", help="print this session's mesh wire port (used by remote /connect)")
    mp.set_defaults(func=lambda _a: run_mesh_port())

    clean = sub.add_parser("clean", help="workspace cleaner — dry-run by default")
    clean.add_argument("--apply", action="store_true", help="archive stale files then delete")
    clean.add_argument("--days", type=int, default=30, help="staleness threshold (default 30)")
    clean.set_defaults(func=run_clean)

    wl = sub.add_parser("wordlist", help="curated wordlist hub (fetch checksummed SecLists subsets)")
    wl_sub = wl.add_subparsers(dest="wl_action")
    wl_sub.add_parser("list", help="catalog + local state").set_defaults(func=lambda a: run_wordlist_cmd("list", ""))
    fetch_p = wl_sub.add_parser("fetch", help="fetch a curated wordlist")
    fetch_p.add_argument("name", help="catalog name")
    fetch_p.set_defaults(func=lambda a: run_wordlist_cmd("fetch", a.name))
    wl.set_defaults(func=lambda a: run_wordlist_cmd("list", ""))

    gateway_p = sub.add_parser("gateway", help="run the desktop-app gateway (typed API + live event stream)")
    gateway_p.add_argument(
        "--host", default="127.0.0.1", help="bind host (default localhost; remote = explicit opt-in)"
    )
    gateway_p.add_argument("--port", type=int, default=7331)
    gateway_p.add_argument("--token", default=None, help="fixed session token (sidecar mode); default: random per boot")
    gateway_p.set_defaults(func=run_gateway_cmd)

    tokens_p = sub.add_parser("tokens", help="exact token usage: API-reported vs estimated, per provider, cost")
    tokens_p.set_defaults(func=run_tokens_cmd)

    kggraph = sub.add_parser("kg", help="red knowledge graph: graph (mermaid) export")
    kggraph.add_argument("kg_action", nargs="?", default="graph", choices=["graph"], help="export the mermaid graph")
    kggraph.set_defaults(func=lambda _a: run_kg_graph())

    market = sub.add_parser("market", help="pack marketplace: search/install/update from index URLs")
    market.add_argument("action", choices=["search", "install", "update", "list"], help="marketplace action")
    market.add_argument("name", nargs="?", help="pack id (search term for 'search')")
    market.add_argument("--index", default=None, help="index URL (default: the community index)")
    market.set_defaults(func=run_market_cmd)

    engage = sub.add_parser("engage", help="apply an engagement template to a target")
    engage.add_argument("template", nargs="?", help="template name (suijin engage --list)")
    engage.add_argument("target", nargs="?", help="concrete target")
    engage.add_argument("--list", action="store_true", help="list templates")
    engage.set_defaults(func=run_engage_cmd)

    exploit_p = sub.add_parser("exploit", help="instant exploitation — skips recon, uses all known intel; --yaml verifies an exploit.yaml instead")
    exploit_p.add_argument("target", nargs="?", help="IP / hostname / URL (authorization checked)")
    exploit_p.add_argument("--yaml", default="", help="verify an exploit.yaml (commands + Expected_result) and print SUCCESS or NO")
    exploit_p.add_argument("--demo", action="store_true", help="run a built-in local fixture so you can try the cataloguer immediately")
    exploit_p.add_argument("--engagement", default="", help="engagement name for the yaml path (default: default)")
    exploit_p.set_defaults(func=run_exploit_cmd)

    prompt_p = sub.add_parser("prompt", help="the operator-editable system prompt (prompt.md)")
    prompt_p.add_argument("action", nargs="?", default="show", choices=["show", "reset", "diff"])
    prompt_p.set_defaults(func=run_prompt_cmd)
    load_p = sub.add_parser("load", help="resume a saved engagement (.sje bundle)")
    load_p.add_argument(
        "bundle", nargs="?", default=None, help="path or bundle name (omit to pick from the ten newest)"
    )
    load_p.set_defaults(func=run_load_cmd)

    resume_p = sub.add_parser("resume", help="continue an interrupted engagement from its event log")
    resume_p.add_argument(
        "ref", nargs="?", default=None, help="engagement slug, dir, or events.jsonl path (omit to pick)"
    )
    resume_p.add_argument("--list", dest="list_journals", action="store_true", help="list unfinished engagements")
    resume_p.set_defaults(func=run_resume_cmd)

    # daemon split: engagements that outlive the console (detached child,
    # durable control record, live attach via the event journal).
    daemon = sub.add_parser("daemon", help="background engagements (daemon split): start / list")
    daemon_sub = daemon.add_subparsers(dest="daemon_action")
    daemon_start = daemon_sub.add_parser("start", help="launch a detached engagement")
    daemon_start.add_argument("objective", help="the engagement objective")
    daemon_start.add_argument("--resume", default="", help="resume a .sje bundle or journal (engagement slug/path)")
    daemon_start.add_argument("--set", action="append", default=[], help="config override (k=v; repeatable)")
    daemon_start.add_argument(
        "--wait", type=float, default=0.0, help="seconds to wait for the child to boot (fails fast on a dead child)"
    )
    daemon_start.set_defaults(func=run_daemon_start)
    daemon_sub.add_parser("list", help="same as `suijin ps`").set_defaults(func=run_ps_cmd)

    # suijind — the daemon by another name. `suijind "<objective>"` starts a
    # detached run and follows it; control verbs mirror `suijin ps/attach/stop`.
    # No root, no service, no ports: a child process in your own session.
    suijind = sub.add_parser("suijind", help="the daemon: run an engagement detached (no admin needed)")
    suijind.prog = "suijind"  # the standalone launcher, not "suijin suijind"
    suijind_sub = suijind.add_subparsers(dest="suijind_action")
    suijind_run = suijind_sub.add_parser("run", help="start a detached engagement and follow it")
    suijind_run.add_argument("objective", nargs="?", default="", help="the engagement objective")
    suijind_run.add_argument("--resume", default="", help="resume a .sje bundle or journal (engagement slug/path)")
    suijind_run.add_argument("--set", action="append", default=[], help="config override (k=v; repeatable)")
    suijind_run.add_argument("--wait", type=float, default=0.0, help="seconds to wait for the child to boot")
    suijind_run.add_argument(
        "--no-attach", dest="attach", action="store_false", help="start it and return (do not follow)"
    )
    suijind_run.add_argument("--attach", dest="attach", action="store_true", help="follow the run (default)")
    suijind_run.set_defaults(func=run_suijind_run, attach=True)
    suijind_ps = suijind_sub.add_parser("ps", help="list daemon engagements, newest first")
    suijind_ps.set_defaults(func=run_ps_cmd)
    suijind_attach = suijind_sub.add_parser("attach", help="follow a running daemon engagement")
    suijind_attach.add_argument("id", help="daemon id (or unique prefix / objective substring)")
    suijind_attach.set_defaults(func=run_attach_cmd)
    suijind_stop = suijind_sub.add_parser("stop", help="graceful stop of a daemon engagement (full save)")
    suijind_stop.add_argument("id", help="daemon id (or unique prefix / objective substring)")
    suijind_stop.set_defaults(func=run_stop_cmd)
    suijind.set_defaults(func=run_suijind)

    ps_p = sub.add_parser("ps", help="list daemon (background) engagements, newest first")
    ps_p.set_defaults(func=run_ps_cmd)

    tui_p = sub.add_parser(
        "tui", help="run an engagement IN THIS CONSOLE (classic live TUI — the daemon is the default)"
    )
    tui_p.add_argument("objective", nargs="?", default="", help="the engagement objective (prompted when omitted)")
    tui_p.set_defaults(func=run_tui_cmd)

    attach_p = sub.add_parser("attach", help="live-follow a daemon engagement (guidance + /stop)")
    attach_p.add_argument("id", help="daemon id (or unique prefix / objective substring)")
    attach_p.set_defaults(func=run_attach_cmd)

    stop_p = sub.add_parser("stop", help="graceful stop of a daemon engagement (full save)")
    stop_p.add_argument("id", help="daemon id (or unique prefix / objective substring)")
    stop_p.set_defaults(func=run_stop_cmd)

    daemon_run_p = sub.add_parser("daemon-run", help=argparse.SUPPRESS)
    daemon_run_p.add_argument("--id", required=True, help="daemon record id")
    daemon_run_p.add_argument("--config", default="", help="config overrides file (informational; the record wins)")
    daemon_run_p.set_defaults(func=run_daemon_child_cmd)

    theater_p = sub.add_parser("theater", help="animated replay of the latest session")
    theater_p.set_defaults(func=run_theater_cmd)

    plan = sub.add_parser("plan", help="decompose an objective into an ordered subtask plan")
    plan.add_argument("objective", help="the engagement objective")
    plan.set_defaults(func=run_plan_cmd)

    recipes = sub.add_parser("recipes", help="tool recipes: list macros (or mine new ones from history)")
    recipes.add_argument("action", nargs="?", choices=["list", "mine"], default="list")
    recipes.set_defaults(func=run_recipes_cmd)

    profile = sub.add_parser("profile", help="prompt budget profile of the latest session (token breakdown + growth)")
    profile.set_defaults(func=run_profile_cmd)

    # skills: list (default) + history/diff/rollback
    skills = sub.add_parser("skills", help="agent-editable skills: list/history/diff/rollback")
    skills_sub = skills.add_subparsers(dest="skills_action")
    skills_sub.add_parser("list", help="list all skills").set_defaults(func=lambda _a: run_skills_list())
    skills_sub.add_parser("promote", help="draft critique tactics as skills for operator review").set_defaults(
        func=lambda _a: run_skills_promote()
    )
    skills_sub.add_parser("decay", help="flag drop-in skills no engagement ever referenced").set_defaults(
        func=lambda _a: run_skills_decay()
    )
    hist = skills_sub.add_parser("history", help="revision snapshots for a skill")
    hist.add_argument("name", help="skill name")
    hist.set_defaults(func=run_skills)
    diff = skills_sub.add_parser("diff", help="unified diff of a revision vs the live skill")
    diff.add_argument("name", help="skill name")
    diff.add_argument("--rev", help="revision substring (default: latest)")
    diff.set_defaults(func=run_skills)
    rb = skills_sub.add_parser("rollback", help="restore a skill from history")
    rb.add_argument("name", help="skill name")
    rb.add_argument("--rev", help="revision substring (default: latest)")
    rb.set_defaults(func=run_skills)
    skills.set_defaults(func=lambda _a: run_skills_list())

    # labs: list (default) + run campaign
    export = sub.add_parser("export", help="chain-of-custody evidence bundle (zip + SHA-256 manifest)")
    export.add_argument("--out", help="output zip path (default suijin_agent/exports/<ts>.zip)")
    export.add_argument("--with-creds", action="store_true", help="include credentials.json (sensitive)")
    export.add_argument("--verify", metavar="ZIP", help="verify an existing bundle's hashes")
    export.set_defaults(func=run_export)

    replay = sub.add_parser("replay", help="step through an engagement timeline")
    replay.add_argument("--list", dest="list_replays", action="store_true", help="list replayable engagements")
    replay.add_argument("--file", help="audit trail file (interactive picker when omitted)")
    replay.add_argument("--export-md", metavar="OUT", help="write the full transcript to a markdown file")
    replay.set_defaults(func=run_replay)

    # bench: graded lab benchmark (flags/tools/cost) with persisted history
    bench_p = sub.add_parser("bench", help="graded lab benchmark: agent vs lab, flags/tools/cost score")
    bench_p.add_argument("--lab", default="", help="one lab (log4shell, wordpress, oauth); default = all")
    bench_p.add_argument("--live", action="store_true", help="use the configured LLM provider (default: scripted mock)")
    bench_p.add_argument("--history", action="store_true", help="show past bench runs")
    bench_p.set_defaults(func=run_bench_cmd)

    # pack: seal a pack dir into a .sjm/.sja/.sjp archive (person-to-person)
    pack_p = sub.add_parser("pack", help="package toolkit: build sealed .sjm/.sja/.sjp archives")
    pack_sub = pack_p.add_subparsers(dest="pack_action")
    pb = pack_sub.add_parser("build", help="seal a pack dir into a shareable archive")
    pb.add_argument("dir", help="pack source dir (manifest.json | plugin.json | bare main.py)")
    pb.add_argument("--note", default="", help="dev note shown in the install wizard")
    pb.add_argument("--author", default="", help="author name (defaults to manifest author)")
    pb.add_argument("--out", default="", help="output path (default: <dir>/../built/<id>-<ver>.sj?)")
    pb.set_defaults(func=run_pack_build_cmd)
    pack_p.set_defaults(func=lambda a: run_pack_build_cmd(a))

    # install: wizard-driven install of a sealed archive
    inst_p = sub.add_parser("install", help="install a sealed .sjm/.sja/.sjp package (wizard)")
    inst_p.add_argument("path", help="path to the .sjm/.sja/.sjp file")
    inst_p.add_argument("--yes", action="store_true", help="non-interactive confirm (required off-TTY)")
    inst_p.add_argument("--allow-unsafe", action="store_true", help="override CRITICAL scan findings")
    inst_p.set_defaults(func=run_install_cmd)

    # authorize: operator attestation ledger (renders VERIFIED into every engagement order)
    auth_p = sub.add_parser("authorize", help="put bug-bounty authorization on file for a target")
    auth_p.add_argument("target", nargs="?", default="", help="domain to authorize (covers subdomains)")
    auth_p.add_argument("--program", default="", help="program name (h1, bugcrowd, ...)")
    auth_p.add_argument("--id", dest="authorization_id", default="", help="authorization / program-member id")
    auth_p.add_argument("--days", type=int, default=0, help="days until the attestation expires (default 90)")
    auth_p.add_argument(
        "--page", default="", help="bug-bounty program page URL (optional; the agent can fetch it for verification)"
    )
    auth_p.add_argument("--list", action="store_true", help="list ledger entries")
    auth_p.add_argument("--remove", default="", help="remove the entry for this target")
    auth_p.set_defaults(func=run_authorize_cmd)

    # auth: named browser sessions per target (paste cookies or log in
    # through a visible browser; agents attach the session everywhere)
    sess_p = sub.add_parser("auth", help="named browser session for a target (paste cookies or visible-browser login)")
    sess_p.add_argument("target", nargs="?", default="", help="target host (sessions are per-target)")
    sess_p.add_argument("--paste", action="store_true", help="read a cookie string from stdin")
    sess_p.add_argument("--browser", action="store_true", help="open a visible browser; you log in, press Enter")
    sess_p.add_argument("--check", action="store_true", help="heartbeat: is the saved session alive?")
    sess_p.add_argument("--check-url", dest="check_url", default="", help="URL the heartbeat pings (default: https://target/)")
    sess_p.add_argument("--name", default="", help="profile name (second account for differential testing)")
    sess_p.add_argument("--domain", default="", help="cookie domain override (heuristic default: parent domain)")
    sess_p.add_argument("--list", action="store_true", help="list saved sessions")
    sess_p.set_defaults(func=_run_auth_session)

    # capture: the ONE visible browser, persistent profile, auto-save to the
    # shared jar on stop (operator 2026-12-15)
    cap_p = sub.add_parser("capture", help="visible browser capture: log in, stop saves the shared cookie jar")
    cap_p.add_argument("action", choices=["start", "stop"], help="start opens the window; stop saves the jar and closes it")
    cap_p.add_argument("target", help="target host or URL (the jar is per target, shared by every engagement)")
    cap_p.set_defaults(func=lambda a: run_capture_cmd(a.action, a.target))

    # bb-scope: bind a bug-bounty program page's scope (advisory) via bugscope
    # ('scope' is taken by the Burp-style target-scope TUI)
    scope_bb = sub.add_parser("bb-scope", help="bind a bug-bounty program page's scope (advisory)")
    scope_bb.add_argument("url", nargs="?", default="", help="program page URL (hackerone.com/<handle>, ...)")
    scope_bb.add_argument("--token", default="", help="platform token (h1: 'user:api_token'); prompted if omitted")
    scope_bb.set_defaults(func=run_scope_cmd)

    # kb: read full docs + diff build vs cache
    kb = sub.add_parser("kb", help="knowledge base: read full docs / diff build")
    kb_sub = kb.add_subparsers(dest="kb_action")
    kb_read = kb_sub.add_parser("read", help="dump a full (untruncated) KB document")
    kb_read.add_argument("path", help="doc path or unique substring (e.g. _gtfobins/awk)")
    kb_read.add_argument("--source", help="restrict to one KB source")
    kb_read.set_defaults(func=run_kb_read)
    kb_sub.add_parser("diff", help="compare the built index against cached tarballs").set_defaults(func=run_kb_diff)
    kb.set_defaults(func=lambda _a: run_kb_diff())

    pull = sub.add_parser("pull", help="download resources (knowledge bases, ...)")
    pull_sub = pull.add_subparsers(dest="pull_target")
    pull_kb = pull_sub.add_parser("kb", help="download & compile security knowledge bases into suijin/kb.sqlite3")
    pull_kb.add_argument("--force", action="store_true", help="re-download even if a tarball is cached")
    pull_kb.add_argument("--sources", nargs="*", help="subset of sources to pull (default: all)")
    pull_kb.add_argument("--list", dest="list_sources", action="store_true", help="list available sources and exit")
    pull_kb.add_argument("--status", action="store_true", help="show what's indexed (offline) and exit")
    pull_kb.set_defaults(func=run_pull_kb)
    pull_cve = pull_sub.add_parser("cve", help="mirror the CISA KEV catalog (no API key)")
    pull_cve.add_argument("--force", action="store_true", help="refresh even if <24h old")
    pull_cve.add_argument("--status", action="store_true", help="show mirror status (offline)")
    pull_cve.set_defaults(func=run_pull_cve)

    creds = sub.add_parser("creds", help="credential vault (encrypted at rest)")
    creds_sub = creds.add_subparsers(dest="creds_action")
    creds_sub.add_parser("init", help="create the vault (imports legacy credentials.json)").set_defaults(func=run_creds)
    creds_list = creds_sub.add_parser("list", help="list credentials (values hidden)")
    creds_list.add_argument("--reveal", action="store_true", help="show plaintext values")
    creds_list.set_defaults(func=run_creds)
    creds_add = creds_sub.add_parser("add", help="store a credential")
    creds_add.add_argument("--service", required=True)
    creds_add.add_argument("--value", required=True)
    creds_add.add_argument("--type", default="password")
    creds_add.add_argument("--username", default="")
    creds_add.add_argument("--notes", default="")
    creds_add.set_defaults(func=run_creds)
    creds_get = creds_sub.add_parser("get", help="search credentials (revealed)")
    creds_get.add_argument("service", help="service substring")
    creds_get.set_defaults(func=run_creds)
    creds_export = creds_sub.add_parser("export", help="export (redacted by default)")
    creds_export.add_argument("--plain", action="store_true", help="export PLAINTEXT (careful)")
    creds_export.set_defaults(func=run_creds)
    creds.set_defaults(func=lambda _a: run_creds(argparse.Namespace(creds_action="list")))

    rules = sub.add_parser("rules", help="custom detector rules: validate / list")
    rules_sub = rules.add_subparsers(dest="rules_action")
    rules_sub.add_parser("validate", help="lint detector_rules.json").set_defaults(func=run_rules)
    rules_sub.add_parser("list", help="list custom rules").set_defaults(func=run_rules)
    rules.set_defaults(func=lambda _a: run_rules(argparse.Namespace(rules_action="validate")))

    policy = sub.add_parser("policy", help="engagement policy: check / show")
    policy_sub = policy.add_subparsers(dest="policy_action")
    policy_sub.add_parser("check", help="lint policy.json").set_defaults(func=run_policy)
    policy_sub.add_parser("show", help="effective policy").set_defaults(func=run_policy)
    policy.set_defaults(func=lambda _a: run_policy(argparse.Namespace(policy_action="check")))

    providers_cmd = sub.add_parser("providers", help="probe configured providers (tiny live request)")
    providers_cmd.add_argument("--all", action="store_true", help="probe every provider with a key, not just the chain")
    providers_cmd.add_argument("--test", action="store_true", help="quick alive check: one request per configured provider")
    providers_cmd.set_defaults(func=run_providers)

    setup_cmd = sub.add_parser("setup", help="30-second setup wizard: provider, key, model, effort")
    setup_cmd.set_defaults(func=lambda a: _run_setup())

    module = sub.add_parser("module", help="module manager (bare = TUI) + SDK")
    module_sub = module.add_subparsers(dest="module_action")
    module_sub.add_parser("tui", help="open the Textual Module Manager").set_defaults(func=run_module_manager)
    m_list = module_sub.add_parser("list", help="list modules with tiers + state")
    m_list.set_defaults(func=run_module_manager)
    m_info = module_sub.add_parser("info", help="module details")
    m_info.add_argument("id", help="module id")
    m_info.set_defaults(func=run_module_manager)
    m_en = module_sub.add_parser("enable", help="enable a module (next boot)")
    m_en.add_argument("id", help="module id")
    m_en.set_defaults(func=run_module_manager)
    m_dis = module_sub.add_parser("disable", help="disable a module (next boot)")
    m_dis.add_argument("id", help="module id")
    m_dis.set_defaults(func=run_module_manager)
    m_inst = module_sub.add_parser("install", help="install a module from a path")
    m_inst.add_argument("path", help="module directory containing plugin.json")
    m_inst.add_argument(
        "--with-deps", action="store_true", help="also pip-install declared python deps (explicit opt-in)"
    )
    m_inst.set_defaults(func=run_module_manager)
    m_un = module_sub.add_parser("uninstall", help="remove an installed (user-space) module")
    m_un.add_argument("id", help="module id")
    m_un.set_defaults(func=run_module_manager)
    mod_init = module_sub.add_parser("init", help="scaffold a new module pack (SDK)")
    mod_test = module_sub.add_parser("test", help="test a pack end-to-end (author's pre-publish gate)")
    mod_test.add_argument("name", help="pack directory name")
    mod_test.set_defaults(func=lambda a: run_module_test(a))

    mod_adopt = module_sub.add_parser("adopt", help="graduate an addon (suijin/addons/<name>) into a full pack")
    mod_adopt.add_argument("name", help="addon folder name under suijin/addons/")
    mod_init.add_argument("name", help="module name (snake_case)")
    mod_init.set_defaults(func=run_module)
    mod_val = module_sub.add_parser("validate", help="validate a module pack (SDK)")
    mod_val.add_argument("name", help="module directory name under ~/.suijin/modules")
    mod_val.set_defaults(func=run_module)
    module.set_defaults(func=run_module_manager)

    notify = sub.add_parser("notify", help="operator notifications: send / test")
    notify_sub = notify.add_subparsers(dest="notify_action")
    notify_send = notify_sub.add_parser("send", help="send a notification")
    notify_send.add_argument("message", nargs="+", help="message text")
    notify_send.set_defaults(func=run_notify)
    notify_sub.add_parser("test", help="write example config / test channels").set_defaults(func=run_notify)
    notify.set_defaults(func=run_notify)

    compliance = sub.add_parser("compliance", help="map engagement findings to CWE / OWASP / ATT&CK")
    compliance.add_argument("engagement", nargs="?", default=None, help="engagement name (default: newest audit trail)")
    compliance.set_defaults(func=run_compliance)

    panic_cmd = sub.add_parser("panic", help="stop all Suijin processes + clear live state NOW")
    panic_cmd.add_argument("--dry-run", action="store_true", help="report what would happen")
    panic_cmd.set_defaults(func=run_panic)

    config = sub.add_parser("config", help="inspect and validate configuration")
    config_sub = config.add_subparsers(dest="config_action")
    config_show = config_sub.add_parser("show", help="effective config with secrets redacted")
    config_show.set_defaults(func=lambda _a: run_config_show())
    config_validate = config_sub.add_parser("validate", help="Pydantic-validate config.json + blue_config.json")
    config_validate.set_defaults(func=lambda _a: run_config_validate())

    debug = sub.add_parser("debug", help="operator debugging: job output, trail failures, logs")
    debug_sub = debug.add_subparsers(dest="debug_action")
    dbg_job = debug_sub.add_parser(
        "job", help="extract the signal from a job output file (status hits, result URLs, non-progress lines)"
    )
    dbg_job.add_argument("path", help="path to the job_output_*.txt file (or an engagement dir to find the newest)")
    dbg_job.add_argument("--extract-only", action="store_true", help="skip the summary, print the extraction")
    dbg_job.set_defaults(func=run_debug)
    dbg_trail = debug_sub.add_parser(
        "trail", help="digest tool failures + gate refusals from an engagement's audit trail"
    )
    dbg_trail.add_argument("engagement", help="engagement dir (or 'latest')")
    dbg_trail.set_defaults(func=run_debug)
    dbg_logs = debug_sub.add_parser("logs", help="tail engagement + diag logs (latest unless named)")
    dbg_logs.add_argument("engagement", nargs="?", default="latest")
    dbg_logs.add_argument("-n", type=int, default=40, help="lines to show")
    dbg_logs.set_defaults(func=run_debug)
    debug.set_defaults(func=lambda _a: 0)

    args = parser.parse_args(argv)

    # FIRST-RUN WIZARD for every provider-needing variant — not just
    # bare `suijin`. The signal is the explicit .setup-complete MARKER
    # the wizard writes: init_runtime() pre-creates config.json with a
    # DEFAULT provider before this check, so config/provider existence
    # can never detect a true first boot (found during the pip-install
    # field test, 2026-11-06). Local/tooling verbs (doctor, auth, box,
    # sandbox, tokens, providers…) stay out of the way. After the
    # wizard saves, the ORIGINAL command continues — no retyping.
    with contextlib.suppress(Exception):
        from suijin.modules.console.lib.setup_wizard import setup_complete_marker

        _first_boot = not setup_complete_marker().exists()
        if _first_boot and getattr(args, "command", None) in (
            "engage", "exploit", "plan", "think", "tui", "setup", None,
        ):
            from suijin.modules.console.lib.setup_wizard import run_setup

            run_setup()
            if getattr(args, "command", None) in (None, "setup", "tui"):
                return 0  # bare/tui/setup: wizard WAS the command

    # BASIC MODE gate: swarm/sandbox tooling is advanced-mode. The hint
    # tells the operator exactly where the switch is; nothing hidden
    # permanently, nothing surprising.
    if getattr(args, "command", None) in ("swarm", "sandbox"):
        with contextlib.suppress(Exception):
            from suijin.modules.platform.lib.config_loader import load_config

            if str((load_config() or {}).get("operator_mode") or "basic").strip().lower() != "advanced":
                print("basic mode — swarm tooling is switched off.")
                print("  enable it:  suijin settings  →  operator_mode: advanced")
                print("  (or:        suijin auth, sessions, engage — all still work)")
                return 0

    if args.command is None:
        # Default: launch the classic Rich TUI
        from suijin.main import main as tui_main

        try:
            tui_main()
        except KeyboardInterrupt:
            # Ctrl+C anywhere in the TUI: quiet exit (130 = SIGINT),
            # never a traceback
            print("\ncancelled")
            sys.exit(130)
        return

    if getattr(args, "func", None) is None:
        # `suijin pull` / `suijin config` with no action — show help.
        sub.choices[args.command].print_help()
        sys.exit(2)

    _audit_cli_call(args)
    # ONE guarded dispatch for all ~53 verbs — an internal raise is one
    # red line + exit 1, never a traceback wall (corrupt files, races,
    # bad args all land here now)
    try:
        sys.exit(args.func(args))
    except SystemExit:
        raise
    except KeyboardInterrupt:
        print("\ncancelled")
        sys.exit(130)
    except Exception as e:  # noqa: BLE001 — the CLI must die gracefully
        try:
            from suijin.modules.platform.lib.error_handler import classify_and_handle

            info = classify_and_handle(e, context=f"command '{getattr(args, 'command', '?')}'")
            print(f"error: {info['error_type']}: {info['message']}", file=sys.stderr)
            print(f"  {info['guidance']}", file=sys.stderr)
            import logging

            logging.getLogger("suijin").error(f"cli '{getattr(args, 'command', '?')}' failed: {e}\n{info['traceback']}")
        except Exception:  # noqa: BLE001 — even the handler must not traceback
            print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(1)


def _audit_cli_call(args):
    """One audit line per CLI verb invocation (never raises)."""
    try:
        from suijin.kernel.audit import ToolAudit
        from suijin.modules.platform.lib import workspace as _ws

        verb = getattr(args, "command", "") or "?"
        tool_args = {
            k: v
            for k, v in vars(args).items()
            if k not in ("func", "command") and isinstance(v, (str, int, bool, float))
        }
        # v7.2: a CLI verb with no live engagement logs to config/audit —
        # never conjure a _default engagement dir from a read-only verb
        _aud = _ws.audit_dir()
        ToolAudit(_aud, "cli_calls.jsonl", flush_every=1).record(
            surface="cli", name=verb, args=tool_args, outcome="invoked"
        )
    except Exception:  # noqa: BLE001 — audit must never break the CLI
        pass


if __name__ == "__main__":
    main()
