"""Confinement — every command an agent runs lives inside its own folder.

The agent's folder is its engagement folder under ``~/.suijin`` (today
``engagements/<stamp>_<slug>/``; the home userland is ``home/`` inside
it). Confinement has three layers, each one enforced where it can be
honest:

v0 (environment): every process the agent spawns gets ``HOME`` and
``TMPDIR`` pointed INTO its own folder (``home/`` and ``home/tmp/``) and
runs with its cwd inside it. Always applied, jail or no jail.

v1 (tool-layer): every agent-supplied FILESYSTEM WRITE destination is
mapped by :func:`jail_path` — absolute paths outside the folder mirror
into ``home/``, relative paths resolve against ``home/``.

v2 (executor-stage): shell-level redirection (``curl -o /etc/x``) is
closed at the PROCESS layer, not by parsing strings. When the OS sandbox
is present and ``executor_sandbox`` is on (the default), the command is
executed under ``sandbox-exec`` with a profile that DENIES file writes
everywhere except the agent's own folder + ``/tmp`` scratch. Children
inherit the sandbox, so the ``/bin/sh -c`` wrapper of a redirect-laden
one-liner is confined too.

HONESTY IS THE CONTRACT: the layers report what they actually did.
:func:`wrap_exec` returns ``jailed``; :func:`confinement_status` says
whether the jail ran and why not. A ``jailed=False`` is always visible
in the tool's own output (the terminal result's first line, the shell
session banner), never a silent pretend.

LOCAL ACCESS (operator ruling 2026-10-30): ``local_access`` (default
ON) is about the TOOL layer's write targets and reads on the real
filesystem; it is NOT an exemption from the process jail. The jail and
the HOME/TMPDIR scoping apply in both modes. Said plainly (2026-12-19):
under local_access the tool-layer jail is a FLOOR-GUARD + relative
mapper, not containment - an absolute non-system path passes through
REAL, by the ruling. Containment comes from the process jail (v2) and,
on an untrusted machine, from the container the box provides.

THE PROCESS JAIL IS PER PLATFORM, ONE CONTRACT: macOS uses
``sandbox-exec``; Linux uses Landlock through
:mod:`suijin.server.confinement_landlock` (unprivileged, works inside a
container too). Where neither is available the run degrades to env-only
and SAYS SO - never a silent pretend.

Honest scope:
- READs are unrestricted; NETWORK is unrestricted (the agent probes
  targets for a living); only file WRITEs are denied outside the folder
  + /tmp scratch.
- macOS ``sandbox-exec`` is deprecated-but-functional; where it is
  missing, the env-level confinement still applies and the output says
  the jail is not running.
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

#: the floor is per platform (a macOS-only tuple left Linux system dirs writable)
_SYSTEM_FLOOR_DARWIN = (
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
    "/dev",
    "/Volumes",
    "/Applications",
    "/private/var/root",
)
_SYSTEM_FLOOR_LINUX = (
    "/boot",
    "/proc",
    "/sys",
    "/dev",
    "/run",
    "/lib",
    "/lib64",
    "/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/root",
    "/snap",
    "/media",
    "/mnt",
    "/srv",
    "/opt",
    "/var/lib",
)
#: safety floors are deliberately hardcoded, never config (standing ruling)
_SYSTEM_FLOOR = _SYSTEM_FLOOR_DARWIN if sys.platform == "darwin" else _SYSTEM_FLOOR_LINUX


def is_system_path(p) -> bool:
    """The non-negotiable floor: OS/machine internals are never writable
    regardless of any ruling — this protects the box itself."""
    rp = str(Path(str(p)).expanduser().resolve())
    return any(rp == f or rp.startswith(f + "/") for f in _SYSTEM_FLOOR)


def local_access_enabled() -> bool:
    """Operator ruling (2026-10-30, default ON): the agent works on the
    REAL local filesystem at the TOOL layer — absolute write targets pass
    through to real paths and reads are free. Set local_access=false in
    config for the old contained-mirror behavior (hermetic/CI/paranoid
    hosts).

    This never disables the PROCESS confinement: HOME/TMPDIR stay inside
    the agent's folder and the OS jail still runs when available
    (see :func:`confinement_status`)."""
    try:
        from suijin.server.platform.lib.config_loader import load_config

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
            from suijin.server.platform.lib.workspace import WORKSPACE_DIR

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
    from suijin.server.platform.lib.workspace import engagement_dir

    return engagement_dir()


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


def landlock_available() -> bool:
    """True when Linux Landlock (>= 5.13) can jail this process - no privileges,
    no user namespace, so it works on a host AND inside a container."""
    if sys.platform != "linux":
        return False
    from suijin.server.confinement_landlock import abi_version

    return abi_version() > 0


def jail_backend() -> str:
    """Which process jail this host can actually run: sandbox-exec, landlock or none."""
    if sandbox_exec_available():
        return "sandbox-exec"
    if landlock_available():
        return "landlock"
    return ""


def _real(path) -> str:
    # strict=False: HOME/TMPDIR may not exist yet when the profile is
    # rendered (the tmp dir is created moments later) and resolve() on a
    # missing tail still canonicalizes the existing prefix (/tmp ->
    # /private/tmp) without raising
    return str(Path(path).expanduser().resolve(strict=False))


def _strict() -> bool:
    """executor_sandbox config — ON by default, off only when the operator
    pins the key to false in config.json (file value wins)."""
    try:
        from suijin.server.platform.lib.config_loader import load_config

        return bool(load_config().get("executor_sandbox", True))
    except Exception:  # noqa: BLE001 — a config hiccup never weakens to off
        return True


def agent_folder(root: Path | None = None) -> Path:
    """The agent's own folder: its engagement folder, or ``root`` when a
    caller pins one (tests, the box path)."""
    return Path(root) if root is not None else Path(_engagement_root())


def executor_env(root: Path | None = None) -> dict:
    """Confined process environment: HOME + TMPDIR point INTO the
    agent's own folder (``home/`` and ``home/tmp/``) so shells, ssh,
    compilers and caches never touch the real user dirs. Always applied,
    in both access modes, jail or no jail.

    PLAYWRIGHT_BROWSERS_PATH is the exception that proves the confinement:
    browsers are a ~550MB MACHINE-level asset. Left on the default (HOME-
    relative), the agent's own `playwright install` self-heal downloaded a
    fresh chromium INTO the engagement home mid-run (2026-09-30) — disk
    churn so heavy the operator couldn't type, and the tree stays behind
    as garbage. One shared cache inside the workspace serves every
    engagement; the sandbox profile already allows writes there."""
    env = os.environ.copy()
    home = agent_folder(root) / "home"
    tmp = home / "tmp"
    with contextlib.suppress(OSError):
        tmp.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(home)
    env["TMPDIR"] = str(tmp)
    with contextlib.suppress(Exception):
        from suijin.server.platform.lib.workspace import caches_dir

        browsers = caches_dir() / "ms-playwright"
        browsers.mkdir(parents=True, exist_ok=True)
        env.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(browsers))
    return env


def _sandbox_profile(root: Path | None = None, workspace=None) -> str:
    """Darwin sandbox-exec profile (one line): allow default, deny every
    file write, then re-allow the agent's own folder, the workspace and
    /tmp scratch (canonical /private/tmp — /tmp itself resolves through
    the symlink so a literal subpath misses) plus the device nodes.

    Paths are passed RESOLVED: on macOS /tmp is a symlink to
    /private/tmp, and a subpath rule written against the symlinked
    spelling matches nothing (the jail then denies the agent's own
    HOME writes too)."""
    from suijin.server.platform.lib.workspace import WORKSPACE_DIR

    root = Path(root) if root else _engagement_root()
    ws = Path(workspace) if workspace else WORKSPACE_DIR
    parts = ["(version 1)", "(allow default)", "(deny file-write*)"]
    # the agent's folder comes FIRST and always: its HOME/TMPDIR must be
    # writable even when the workspace lives somewhere else entirely
    for sub in (_real(root), _real(Path(root) / "home"), _real(ws), "/private/tmp"):
        parts.append(f'(allow file-write* (subpath "{sub}"))')
    for dev in _DEVICE_LITERALS:
        parts.append(f'(allow file-write* (literal "{dev}"))')
    return " ".join(parts)


def wrap_exec(cmd: list, root: Path | None = None, workspace=None, strict: bool | None = None) -> tuple[list, bool]:
    """Prefix ``cmd`` (argv list) with the OS sandbox when it is installed
    and executor jailing is in force. Returns (argv, jailed) — ``jailed``
    is what actually happened, and callers surface it.

    The jail is independent of ``local_access``: that ruling is about the
    tool layer's real-path targets, while the jail keeps a shell's writes
    inside the agent's own folder + /tmp scratch in every mode. Any
    deprecation/absence degrades to env-level confinement, never a lie."""
    if strict is None:
        strict = _strict()
    if not strict:
        return list(cmd), False
    if sandbox_exec_available():
        profile = _sandbox_profile(root=root, workspace=workspace)
        return [_SANDBOX_EXEC, "-p", profile, *cmd], True
    if landlock_available():
        # the same allowed paths as the darwin profile, applied by the helper
        from suijin.server.platform.lib.workspace import WORKSPACE_DIR

        agent = Path(root) if root else _engagement_root()
        ws = Path(workspace) if workspace else WORKSPACE_DIR
        allow = [str(agent), str(agent / "home"), str(ws), "/tmp"]
        argv = [sys.executable, "-m", "suijin.server.confinement_landlock"]
        for directory in allow:
            argv += ["--allow", _real(directory)]
        return [*argv, "--", *cmd], True
    return list(cmd), False


def confinement_status(root: Path | None = None) -> dict:
    """What confinement is ACTUALLY in force for a command right now.

    ``env_home``/``env_tmpdir``: where the process's HOME/TMPDIR land
    (always inside the agent's folder). ``jailed``: whether the OS jail
    runs. ``reason``: the honest sentence for why not, empty when jailed.
    One opinion for every surface that reports confinement (the terminal
    result line, the shell session banner, the agent prompt).
    """
    folder = _real(agent_folder(root))
    env_home = _real(Path(folder) / "home")
    env_tmp = _real(Path(folder) / "home" / "tmp")
    strict = _strict()
    backend = jail_backend() if strict else ""
    if backend:
        return {"jailed": True, "reason": "", "backend": backend, "env_home": env_home, "env_tmpdir": env_tmp, "folder": folder}
    if not strict:
        reason = "executor_sandbox is off in config"
    else:
        reason = "no OS sandbox on this host (no sandbox-exec and the kernel has no Landlock)"
    return {"jailed": False, "reason": reason, "backend": "", "env_home": env_home, "env_tmpdir": env_tmp, "folder": folder}
