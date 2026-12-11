"""Write confinement — nothing the agent writes lands outside its
engagement folder.

v1 (tool-layer): every agent-supplied FILESYSTEM WRITE destination is
jailed — absolute paths outside the engagement mirror into ``home/``,
relative paths resolve against ``home/``. Host shell READS stay free.

v2 (executor-stage): shell-level redirection (``curl -o /etc/x``) is
closed at the PROCESS layer, not by parsing strings. Every shell the
agent drives runs with ``HOME``/``TMPDIR`` pointed INTO the engagement
home, and (when the OS sandbox is present and ``executor_sandbox`` is
on — the default) the command is executed under ``sandbox-exec`` with a
profile that DENIES file writes everywhere except the workspace +
``/tmp`` scratch. Children inherit the sandbox, so the ``/bin/sh -c``
wrapper of a redirect-laden one-liner is confined too.

Honest scope:
- READs are unrestricted; NETWORK is unrestricted (the agent probes
  targets for a living); only file WRITEs are denied outside the
  workspace + /tmp scratch.
- macOS ``sandbox-exec`` is deprecated-but-functional; on systems where
  it is missing the env-level confinement (HOME/TMPDIR) still applies —
  the tool output is the source of truth, never rely on it silently.
- write_file jail (v1) and this executor jail (v2) are separate layers;
  a tool-path that never reaches the OS shell is covered by v1 only.
"""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

#: operator-owned surfaces the agent may legitimately write (by design,
#: not engagement work product)
_ALLOWLIST_SUBPATHS = (
    ("skills",),  # edit_skill — the self-improvement library
    ("prompts",),  # prompt.md machinery
)

#: device paths every sandboxed command needs, even on a watchdog read
_DEVICE_LITERALS = (
    "/dev/null",
    "/dev/zero",
    "/dev/random",
    "/dev/urandom",
    "/dev/stdin",
    "/dev/stdout",
    "/dev/stderr",
    "/dev/tty",
    "/dev/fd",
)

# ── LOCAL ACCESS (2026-10-30, operator ruling: local tasks are real work) ──
# The operator's machine is a first-class work surface: read/write REAL
# paths, interact with the actual OS, box or not. The old blanket mirror
# made every outside write land in a fake engagement copy — 'the
# directorying is a mess'. Capability-gated by config, with a HARD
# system floor nothing crosses.

_SYSTEM_FLOOR = (
    "/System",
    "/private/System",
    "/Library",
    "/private/Library",
    "/etc",
    "/private/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/var/db",
    "/private/var/db",
)


def is_system_path(p) -> bool:
    """The non-negotiable floor: OS/machine internals are never writable
    regardless of any ruling — this protects the box itself."""
    rp = str(Path(str(p)).expanduser().resolve())
    return any(rp == f or rp.startswith(f + "/") for f in _SYSTEM_FLOOR)


def local_access_enabled() -> bool:
    """Operator ruling (2026-10-30, default ON): the agent works on the
    REAL local filesystem — reads land at real paths, writes at real
    paths, HOME is the real home. Set local_access=false in config for
    the old contained-mirror behavior (hermetic/CI/paranoid hosts)."""
    try:
        from suijin.modules.platform.lib.config_loader import load_config

        return bool(load_config().get("local_access", True))
    except Exception:  # noqa: BLE001 — a config hiccup never weakens the floor
        return True


def jail_path(raw, root: Path | None = None) -> Path:
    """Map an agent write target INSIDE the engagement.

    - local_access (default): absolute non-system paths pass through REAL
      — local tasks write where they say they write
    - already inside the engagement → unchanged
    - absolute outside (contained mode) → mirrored under home/ (``/etc/x``
      → ``home/etc/x`` — the write succeeds, harmlessly contained)
    - relative → under home/ (the agent's userland cwd)
    - operator allowlisted surfaces (skills/, prompts/) → unchanged
    """
    p = Path(str(raw)).expanduser()
    root = Path(root) if root else _engagement_root()
    home = root / "home"

    def _scrub(parts) -> tuple:
        """Drop dot segments AND the absolute-root slash so a mirrored path
        can never climb or reset out of home/ (field 2026-12-06, review:
        "/../x" mirrored to home/../x, and Path.parts of an absolute path
        starts with "/" — joinpath with that part resets to the fs root)."""
        return tuple(
            part.replace(":", "_") for part in parts if part not in ("..", ".", "/")
        )

    if p.is_absolute():
        if local_access_enabled() and not is_system_path(p):
            return p  # REAL local path — the operator's ruling
        try:
            p.relative_to(root)
            # RESOLVE CHECK (field 2026-12-06, review): relative_to is
            # lexical — "<root>/a/../../outside" passed it and landed
            # outside the engagement when the file was opened, and a
            # symlinked directory inside the engagement resolves the same
            # way. The RESOLVED path must stay inside the root too.
            p.resolve().relative_to(root.resolve())
        except ValueError:
            # outside: check the operator-surface allowlist (workspace paths)
            from suijin.modules.platform.lib.workspace import WORKSPACE_DIR

            try:
                rel = p.relative_to(WORKSPACE_DIR)
                if rel.parts and rel.parts[0] in {a[0] for a in _ALLOWLIST_SUBPATHS}:
                    return p  # sanctioned surface
            except ValueError:
                pass
            # mirror under home/, dot segments scrubbed
            return home.joinpath(*_scrub(Path(str(p)).parts))
        return p  # already inside the engagement
    return home.joinpath(*_scrub(p.parts))  # relative: scrubbed against home/


_SANDBOX_EXEC = "/usr/bin/sandbox-exec"


def _engagement_root():
    from suijin.modules.platform.lib.workspace import engagement_dir

    return engagement_dir()


def _home():
    from suijin.modules.platform.lib.workspace import home_dir

    return home_dir()


def is_confined(path, root: Path | None = None) -> bool:
    """True when the path sits inside the engagement folder."""
    root = Path(root) if root else _engagement_root()
    try:
        Path(path).resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


# ── v2: executor-stage process jail ────────────────────────────────────────


def sandbox_exec_available() -> bool:
    """True when the OS process sandbox is usable on this host."""
    return sys.platform == "darwin" and Path(_SANDBOX_EXEC).is_file()


def _real(path) -> str:
    return str(Path(path).expanduser().resolve())


def _strict() -> bool:
    """executor_sandbox config — ON by default, off only when the operator
    pins the key to false in config.json (file value wins)."""
    try:
        from suijin.modules.platform.lib.config_loader import load_config

        return bool(load_config().get("executor_sandbox", True))
    except Exception:  # noqa: BLE001 — a config hiccup never weakens to off
        return True


def executor_env(root: Path | None = None) -> dict:
    """Confined process environment: HOME + TMPDIR point INTO the
    engagement home so shells, ssh, compilers and caches never touch the
    real user dirs. Always applied (sandbox or not).

    LOCAL ACCESS (2026-10-30, operator ruling): with local_access=true
    (default) the REAL HOME/TMPDIR ride through — local tasks must see
    the actual userland, box or not.

    PLAYWRIGHT_BROWSERS_PATH is the exception that proves the confinement:
    browsers are a ~550MB MACHINE-level asset. Left on the default (HOME-
    relative), the agent's own `playwright install` self-heal downloaded a
    fresh chromium INTO the engagement home mid-run (2026-09-30) — disk
    churn so heavy the operator couldn't type, and the tree stays behind
    as garbage. One shared cache inside the workspace serves every
    engagement; the sandbox profile already allows writes there."""
    from suijin.modules.platform.lib.workspace import home_dir

    env = os.environ.copy()
    if local_access_enabled():
        pass  # REAL HOME/TMPDIR — local tasks are real work (the ruling)
    else:
        home = Path(home_dir()) if root is None else Path(root) / "home"
        tmp = home / "tmp"
        with contextlib.suppress(OSError):
            tmp.mkdir(parents=True, exist_ok=True)
        env["HOME"] = str(home)
        env["TMPDIR"] = str(tmp)
    with contextlib.suppress(Exception):
        from suijin.modules.platform.lib.workspace import caches_dir

        browsers = caches_dir() / "ms-playwright"
        browsers.mkdir(parents=True, exist_ok=True)
        env.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(browsers))
    return env


def _sandbox_profile(root: Path | None = None, workspace=None) -> str:
    """Darwin sandbox-exec profile (one line): allow default, deny every
    file write, then re-allow the workspace, the engagement and /tmp
    scratch (canonical /private/tmp — /tmp itself resolves through the
    symlink so a literal subpath misses) plus the device nodes."""
    from suijin.modules.platform.lib.workspace import WORKSPACE_DIR

    root = Path(root) if root else _engagement_root()
    ws = Path(workspace) if workspace else WORKSPACE_DIR
    parts = ["(version 1)", "(allow default)", "(deny file-write*)"]
    for sub in (_real(root), _real(ws), "/private/tmp"):
        parts.append(f'(allow file-write* (subpath "{sub}"))')
    for dev in _DEVICE_LITERALS:
        parts.append(f'(allow file-write* (literal "{dev}"))')
    return " ".join(parts)


def wrap_exec(cmd: list, root: Path | None = None, workspace=None, strict: bool | None = None) -> tuple[list, bool]:
    """Prefix ``cmd`` (argv list) with the OS sandbox when it is installed
    and strict jailing is in force. Returns (argv, jailing_active). Any
    deprecation/absence degrades to env-level confinement, never a lie.

    LOCAL ACCESS (2026-10-30): with the ruling active the process jail
    would contradict the policy at the OS level (every real-path write
    denied by sandbox-exec) — the jail only runs in contained mode; the
    system floor still applies at the tool layer (is_system_path)."""
    if local_access_enabled():
        return list(cmd), False
    if strict is None:
        strict = _strict()
    if not (strict and sandbox_exec_available()):
        return list(cmd), False
    profile = _sandbox_profile(root=root, workspace=workspace)
    return [_SANDBOX_EXEC, "-p", profile, *cmd], True
