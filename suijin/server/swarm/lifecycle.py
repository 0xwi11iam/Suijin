"""Swarm lifecycle — init with intents, named swarms, spawn/attach (2026-11-05).

suijin swarm init                    → start; if old intents exist, ask before wiping
suijin swarm init "test X for Y"    → start + queue this intent immediately
suijin swarm intent "do X"           → append to the intent list (never replaces)
suijin swarm spawn [--swarm name]    → spawn an agent; --tui shows it in this terminal
                                       (same agent either way — --tui is just a view)
suijin swarm spawn --tui             → same but with the full TUI in this terminal
suijin swarm status                  → all swarms, all agents, all intents
suijin swarm stop                    → stop everything
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile

# THE AGENT PID LEDGER (field 2026-12-07): a spawn writes
# <dir>/suijin-agent-<identity>.pid, and every killer reads pids from HERE —
# the roster table has no pid column (checked live: id, identity, joined_at,
# last_heartbeat, current_intent, status, swarm, kind), so any "kill by pid"
# that reads the roster silently no-ops on a real install. Tests point
# PID_DIR at a tmp dir; production uses the system tempdir.
PID_DIR: Path | None = None


def _pid_dir() -> Path:
    return PID_DIR if PID_DIR is not None else Path(tempfile.gettempdir())


def agent_pid_file(identity: str) -> Path:
    clean = re.sub(r"[^A-Za-z0-9_.-]", "_", str(identity or ""))[:100] or "unknown"
    return _pid_dir() / f"suijin-agent-{clean}.pid"


def agent_pid(identity: str) -> int | None:
    """The OS pid of a spawned agent, or None when the file is absent/garbage.
    The caller decides TERM vs KILL — this only finds the process."""
    try:
        value = int(agent_pid_file(identity).read_text().strip())
    except (OSError, ValueError):
        return None
    return value if value > 1 else None


def kill_agent(identity: str, sig: int = 15) -> bool:
    """Signal one agent by its pid file. Returns whether a signal was sent —
    an absent file means the agent was not spawned by this lifecycle."""
    pid = agent_pid(identity)
    if pid is None:
        return False
    try:
        os.kill(pid, sig)
        return True
    except (ProcessLookupError, PermissionError, OSError):
        return False

import time
from pathlib import Path
from suijin.server.platform.lib.swallow import best_effort

_log = logging.getLogger(__name__)


def _swarm_db():
    from suijin.server.swarm.coordinator import swarm_db_path

    return swarm_db_path()


def _bus_addr() -> tuple[str, int] | None:
    from suijin.server.mesh.bus import discover_bus

    return discover_bus()


def _db():
    """Open the swarm database."""
    db = sqlite3.connect(str(_swarm_db()), timeout=5)
    db.execute("PRAGMA busy_timeout=5000")
    # ensure the swarm column exists (migration for old databases)
    with contextlib.suppress(sqlite3.Error):
        db.execute("ALTER TABLE intents ADD COLUMN swarm TEXT DEFAULT 'default'")
    with contextlib.suppress(sqlite3.Error):
        db.execute("ALTER TABLE agents ADD COLUMN swarm TEXT DEFAULT 'default'")
    db.commit()
    return db


def _add_intent(text: str, swarm: str = "default") -> str:
    """Add an intent to a swarm's queue. Returns (intent id, how many are now open in it)."""
    iid = "in_" + hashlib.sha1(f"{swarm}:{text}".encode()).hexdigest()[:12]
    db = _db()
    db.execute(
        "INSERT OR IGNORE INTO intents (id, text, state, engagement, created_at, swarm) VALUES (?, ?, 'open', ?, ?, ?)",
        (iid, text, swarm, time.time(), swarm),
    )
    db.commit()
    count = db.execute("SELECT COUNT(*) FROM intents WHERE state = 'open' AND swarm = ?", (swarm,)).fetchone()[0]
    db.close()
    return iid, count


def _coordinator_log() -> Path:
    """The coordinator's log lives inside the runtime root, with every other Suijin log."""
    return Path(_swarm_db()).parent.parent / "logs" / "swarm-coordinator.log"


def _open_and_forget(path: Path):
    """Open a log file for a child's stdout. The caller closes it right
    after Popen (field 2026-12-06, review): the child keeps its own
    descriptor; the parent kept one per spawn until GC, leaking fds on a
    long-running coordinator."""
    return open(path, "w")


def _pid_is_suijin_agent(pid: int) -> bool:
    """True when the pid is alive AND still a suijin agent (field
    2026-12-06, review): stop used to SIGTERM whatever sat in a stale pid
    file — a pid the OS had since recycled to an unrelated process. ps
    reads the command line on host and Linux alike; a dead pid (ESRCH) or
    a foreign owner (EPERM — not signalable by us anyway) both refuse."""
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        out = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            capture_output=True, text=True, timeout=3, check=False,
        ).stdout
        return "suijin.server.swarm.agent" in out
    except Exception as error:  # noqa: BLE001 — refuse, but SAY why (a silent
        # False meant stop reported success while stopping nothing)
        _log.debug("pid liveness check failed for %s: %s", pid, error)
        return False


def start_coordinator() -> bool:
    """Start the swarm coordinator from THIS interpreter's tree and wait until it is ready.

    Never the ``suijin`` launcher on PATH: that can be a stale installed copy, so a hunt started
    from a development tree would run its coordinator on different code than the console. The
    coordinator module has no ``__main__`` block (``python -m`` would import it and exit), so it
    is started by calling its entry point, as ``swarm init`` always has.

    Returns True only once the bus answers AND the database schema exists.
    """
    log = _coordinator_log()
    log.parent.mkdir(parents=True, exist_ok=True)
    # the child keeps its own descriptor; open only for the spawn, then close
    with open(log, "a") as log_fh:
        subprocess.Popen(
            [sys.executable, "-c", "from suijin.server.swarm.coordinator import run_swarm_start; run_swarm_start()"],
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    for _ in range(20):
        time.sleep(0.5)
        if _bus_addr():
            break
    return bool(_bus_addr()) and _wait_for_schema()


def _drop_unclaimed_intent(text: str, swarm: str = "default") -> int:
    """Remove an intent nobody has picked up yet. Returns the number of rows removed."""
    db = _db()
    cur = db.execute(
        "DELETE FROM intents WHERE swarm = ? AND text = ? AND state = 'open' AND agent_id IS NULL",
        (swarm, str(text)[:400]),
    )
    db.commit()
    removed = cur.rowcount if cur.rowcount is not None else 0
    db.close()
    return max(0, removed)


def _list_swarms() -> list[dict]:
    """All named swarms with their intent counts."""
    db = _db()
    rows = db.execute(
        "SELECT swarm, COUNT(*) as total, SUM(CASE WHEN state = 'open' THEN 1 ELSE 0 END) as open_count "
        "FROM intents GROUP BY swarm ORDER BY swarm"
    ).fetchall()
    agents = db.execute("SELECT swarm, COUNT(*) FROM agents WHERE status = 'active' GROUP BY swarm").fetchall()
    agent_map = {r[0]: r[1] for r in agents}
    db.close()
    return [{"name": r[0], "intents_total": r[1], "intents_open": r[2], "agents": agent_map.get(r[0], 0)} for r in rows]


def _first_swarm() -> str | None:
    """The first swarm with open intents, or None."""
    db = _db()
    row = db.execute("SELECT swarm FROM intents WHERE state = 'open' ORDER BY created_at LIMIT 1").fetchone()
    db.close()
    return row[0] if row else None


# ── init ──────────────────────────────────────────────────────────────


def _wait_for_schema(timeout: float = 15.0) -> bool:
    """The coordinator creates the db schema shortly after the bus port
    appears — proceeding before it is the 'no such table: intents' race
    (field run, 2026-11-06). Poll until the intents table exists.

    swarm_db_path is imported LAZILY: it is not a module-level name
    here, and the bare reference NameError'd every poll — suppressed,
    the wait 'timed out' while the schema sat ready (the cold-hunt
    failure, found by instrumenting the INSTALLED copy)."""
    import sqlite3

    from suijin.server.swarm.coordinator import swarm_db_path

    deadline = time.time() + timeout
    _dbg = os.environ.get("SUIJIN_SCHEMA_DEBUG")
    attempt = 0
    while time.time() < deadline:
        try:
            db = sqlite3.connect(str(swarm_db_path()), timeout=3)
            db.execute("SELECT COUNT(*) FROM intents").fetchone()
            db.close()
            return True
        except Exception as e:
            if _dbg and attempt < 5:
                print(
                    f"[schema-wait] {attempt}: {e.__class__.__name__}: {str(e)[:80]} path={swarm_db_path()}", flush=True
                )
            attempt += 1
        time.sleep(0.3)
    return False


def run_swarm_init(args=None) -> int:
    """`suijin swarm init [intent text]` — start the coordinator.

    With no args: if old intents exist, ask before wiping.
    With text: start + queue that intent immediately.
    With --name: create a named swarm.
    """
    from rich.console import Console
    from rich.panel import Panel
    from rich.prompt import Confirm

    console = Console()
    intent_text = " ".join(getattr(args, "text", []) or []).strip()
    swarm_name = str(getattr(args, "name", "") or "default").strip() or "default"

    # check if already running
    addr = _bus_addr()
    already_running = addr is not None

    if not already_running:
        console.print("[bold]starting swarm coordinator…[/bold]")
        if not start_coordinator():
            console.print(f"[red]coordinator failed — check {_coordinator_log()}[/red]")
            return 1
    if not _wait_for_schema():
        console.print("[red]coordinator up but the database never became ready[/red]")
        return 1

    # check for existing intents (only wipe if operator confirms)
    db = _db()
    existing = db.execute("SELECT COUNT(*) FROM intents WHERE state IN ('open', 'running')").fetchone()[0]
    db.close()

    if existing > 0 and not intent_text:
        console.print(f"\n[yellow]{existing} intent(s) already in the queue:[/yellow]")
        db = _db()
        for r in db.execute(
            "SELECT text, state, swarm FROM intents WHERE state IN ('open','running') LIMIT 5"
        ).fetchall():
            console.print(f"  [{r[1]}] {r[0][:60]}  [dim]({r[2]})[/dim]")
        db.close()
        if not Confirm.ask("  Wipe them and start fresh?", default=False):
            console.print("[green]kept — adding to the existing queue[/green]")
        else:
            db = _db()
            db.execute("DELETE FROM intents")
            db.execute("DELETE FROM agents")
            db.commit()
            db.close()
            console.print("[green]wiped — clean slate[/green]")

    # queue the intent if provided
    if intent_text:
        _, count = _add_intent(intent_text, swarm_name)
        console.print(f"  [green]✓[/green] intent queued: {intent_text[:70]}")
        console.print(f"  {count} intent(s) in '{swarm_name}' queue")

    # print the summary
    swarms = _list_swarms()
    swarm_lines = (
        "\n".join(
            f"    {s['name']:<12} {s['intents_open']} open / {s['intents_total']} total · {s['agents']} agents"
            for s in swarms
        )
        or '    (empty — add work: suijin swarm intent "...")'
    )

    console.print(
        Panel(
            f"[green]swarm coordinator running[/green] on port {addr[1]}\n\n"
            f"[bold]swarms:[/bold]\n{swarm_lines}\n\n"
            f"[bold]spawn agents:[/bold]\n"
            f"  [cyan]suijin swarm spawn[/cyan]            ← run an agent (view it: swarm view)\n"
            f"  [cyan]suijin swarm spawn --tui[/cyan]      ← same agent, shown in this terminal\n"
            f"  [cyan]suijin swarm spawn --swarm name[/cyan] ← specific swarm\n\n"
            f"[bold]add work:[/bold]\n"
            f'  [cyan]suijin swarm intent "test X for Y"[/cyan]\n\n'
            f"[bold]other:[/bold]\n"
            f"  [cyan]suijin swarm status[/cyan]  ·  [cyan]suijin swarm stop[/cyan]",
            title=" swarm ready ",
            border_style="green",
        )
    )
    return 0


# ── intent ────────────────────────────────────────────────────────────


def run_swarm_intent(text: str, swarm: str = "default", force: bool = False) -> int:
    """`suijin swarm intent "do X"` — append to the queue (never replaces).
    Broadcasts on the bus so idle agents pick it up immediately."""
    from rich.console import Console

    console = Console()
    text = str(text or "").strip()
    if not text:
        console.print("[red]intent text required[/red]")
        console.print('  example: suijin swarm intent "test http://127.0.0.1:6000 for injection"')
        return 1

    # PRIOR-WORK GATE: refuse intents that re-derive buried findings
    # (the 2026-11-05 corpse class). --force overrides with a note.
    with contextlib.suppress(Exception):
        from suijin.server.swarm.prior_work import gate_intent

        allowed, note = gate_intent(text, swarm, force=force)
        if not allowed:
            console.print(f"[red]{note}[/red]")
            return 1
        if note:
            console.print(f"[yellow]{note}[/yellow]")

    _, count = _add_intent(text, swarm)

    # broadcast on the bus — idle agents see it instantly
    addr = _bus_addr()
    if addr:
        from suijin.server.mesh.bus import BusClient

        bc = BusClient()
        if bc.connect(addr[0], addr[1], "intent-broadcaster"):
            bc.publish(f"/engagement/{swarm}/work", {"event": "new_intent", "text": text, "swarm": swarm})
            bc.close()

    console.print(f"  [green]✓[/green] queued ({swarm}): {text[:70]}")
    console.print(f"  {count} intent(s) waiting — idle agents pick up automatically")
    return 0


# ── spawn ─────────────────────────────────────────────────────────────


def _spawn_agent(
    port: int,
    mission: str = "",
    swarm: str = "",
    model: str = "",
    mode: str = "",
    permissions: str = "",
    agent_kind: str = "engagement",
    role: str = "host",
) -> tuple[str, int]:
    """Spawn one agent as a background HOST process. Returns (identity, pid).
    mission = the engagement title: worked when the queue runs dry
    (title-following — agents just follow the title, no intents needed).
    role: "host" or "box" — a registry swarm's agent claims its pre-created
    folder identity (agent-0001-host / agent-0002-box), first pending wins."""
    identity = f"agent-{int(time.time()) % 10000}-{os.urandom(2).hex()}"
    # SWARMS ARE FOLDERS (operator 2026-11-30): a registry swarm's agent TAKES the
    # name of its pre-created folder — agent-0001-host, agent-0002-box — first
    # pending wins. Engagement sessions keep generated identities.
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _registry

        if _registry.load(swarm or ""):
            claimed = _registry.claim_agent_folder(swarm, role)
            if claimed:
                identity = claimed
    log_file = Path(tempfile.gettempdir()) / f"suijin-agent-{identity}.log"
    pid_file = agent_pid_file(identity)
    argv = [
        sys.executable,
        "-u",
        "-m",
        "suijin.server.swarm.agent",
        "--coordinator",
        f"127.0.0.1:{port}",
        "--identity",
        identity,
    ]
    if mission:
        argv += ["--mission", mission]
    if swarm:
        argv += ["--swarm", swarm]
    # SANDBOX HOME (2026-11-17: agents wrote files all over the operator's
    # home because $HOME pointed to the real home). Override HOME to the
    # engagement sandbox so cd ~/tmp, npm install, etc. stay contained.

    # PER-ENGAGEMENT SANDBOX (field 2026-11-17 night): every agent used
    # `_default/home`, so three concurrent engagements shared one
    # workspace — one engagement found another target's source clone and
    # started reviewing the wrong target. The session id is the home.
    sandbox = swarm or "_default"
    from suijin.server.platform.lib.workspace import engagements_root as _eng_root

    # SWARMS ARE FOLDERS (operator 2026-11-30: "immediately it will show a folder …
    # with agent-9832-3293 inside and the first thing is the leader homes itself"):
    # a REGISTRY swarm's agents live INSIDE the swarm folder — agents/<identity>/ —
    # so the folder shows its population at a glance. Engagement sessions keep the
    # engagements/<id>/home layout (their folder IS the workspace).
    registry_dir = None
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _registry

        _swarm_def = _registry.load(sandbox)
        registry_dir = _registry.swarm_dir(str(_swarm_def.get("target") or "general"), sandbox) if _swarm_def else None
    if registry_dir is not None:
        agent_home = registry_dir / "agents" / identity / "home"
    else:
        agent_home = _eng_root() / sandbox / "home"
    agent_home.mkdir(parents=True, exist_ok=True)
    (agent_home / "tmp").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["HOME"] = str(agent_home)
    env["TMPDIR"] = str(agent_home / "tmp")
    # The config loader resolves ~/.suijin/config via Path.home() — with the
    # sandbox HOME it would miss the operator's real config and silently boot
    # on the PACKAGE defaults (field 2026-11-17: agents called OpenRouter's
    # aion-labs/aion-3.0 with 403s because provider=zai never loaded).
    # Pin the real config/env paths explicitly (loader honors SUIJIN_CONFIG /
    # SUIJIN_ENV), computed from the PARENT's env before the HOME override.
    _real_home = os.environ.get("HOME") or str(Path.home())
    _real_cfg = Path(_real_home) / ".suijin" / "config"
    if (_real_cfg / "config.json").is_file():
        env["SUIJIN_CONFIG"] = str(_real_cfg / "config.json")
    if (_real_cfg / ".env").is_file():
        env["SUIJIN_ENV"] = str(_real_cfg / ".env")
    # Same class of bug via workspace.py: Path.home()-resolved WORKSPACE_DIR
    # landed the agents' tool events inside the sandbox (console never saw
    # them). Pin the real workspace — boxed agents (no pin) keep their jail.
    # The workspace pin is the RUNTIME ROOT (~/.suijin), not the config dir:
    # SUIJIN_WORKSPACE is the self-contained BASE when set — pinning it to
    # config/ made spawned agents build config/engagements/_default inside
    # the real root (the split-brain homes seen on the 2026-11-29 recording,
    # three engagements sharing _default). The config loader is pinned
    # separately above via SUIJIN_CONFIG / SUIJIN_ENV.
    real_base = Path(_real_home) / ".suijin"
    if real_base.is_dir() and not os.environ.get("SUIJIN_WORKSPACE"):
        # an explicit workspace (tests, boxes) wins — only the unpinned spawn
        # (the server's own child) gets the runtime root
        env["SUIJIN_WORKSPACE"] = str(real_base)
    # the named target is the authorisation (a named target blocked by a global
    # allowlist nobody configured, 2026-11-29)
    if swarm:
        with contextlib.suppress(Exception):
            from suijin.server.swarm.registry import _scope_for, swarm_target
            scope = _scope_for(swarm_target(swarm) or swarm)
            if scope:
                env["SUIJIN_SCOPE_HOSTS"] = ",".join(scope)
    # THE SPAWNED AGENT MUST IMPORT THIS REPO — never an installed snapshot (found live
    # 2026-11-29: with the sandbox HOME the user-site editable path vanishes and a stale
    # `suijin/` snapshot in the framework site-packages shadows the repo, so `-m
    # suijin.server.swarm.agent` died before logging anything). PYTHONPATH pins the tree
    # the SAME way the server itself imports it.
    repo_root = str(Path(__file__).resolve().parents[3])  # …/suijin/server/swarm/lifecycle.py → the repo root
    env["PYTHONPATH"] = repo_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    if model:
        if str(model).lower() in {"m1", "m2", "m3"}:
            # TIER DYNAMIC (operator 2026-11-29: "swarms respect m1 m2 m3"):
            # a swarm whose brain names a tier resolves the CURRENT tier model
            # live at every call — repointing model_1 in settings moves the
            # swarm without touching the definition.
            env["SUIJIN_TIER"] = str(model).lower()
        else:
            env["SUIJIN_TIER_MODEL"] = model
            # AND the tier: without SUIJIN_TIER the worker loop resolves task
            # "worker" straight from the routing table — deepseek on numes — and
            # never reads the override (the walk's agent ran the wrong model
            # with the right env, 2026-11-29)
            env.setdefault("SUIJIN_TIER", "worker")
    # ENGAGEMENT SETTINGS RIDE THE ENV (operator 2026-11-29: "did the modes
    # really apply?"): mode/permissions stop being mission prose and become
    # enforcement inputs — the transport guard reads permissions, the worker
    # doctrine reads mode (worker_loop._mode_doctrine).
    if mode:
        env["SUIJIN_ENGAGEMENT_MODE"] = str(mode).lower()
    if permissions:
        env["SUIJIN_ENGAGEMENT_PERMISSIONS"] = str(permissions).lower()
    # THE TWO WORLDS (operator 2026-11-29: "swarms and engagements are entirely
    # separate but share certain things; engagements and chats don't take on
    # swarm work"): the kind rides the announce and decides what this agent
    # may claim (coordinator.claim_next_intent).
    env["SUIJIN_AGENT_KIND"] = agent_kind
    # the swarm folder's id — the leader names the folder through it (2026-11-30)
    if registry_dir is not None:
        env["SUIJIN_SWARM_ID"] = sandbox

    # FD CEILING GUARD (2026-12-07, efficiency round): a spawn storm dies
    # at the process fd limit as a bare OSError mid-spawn. Refuse LOUDLY
    # before the fork when the table is near-full (Linux exact; macOS has
    # no /proc — the EMFILE from Popen itself is the loud path there).
    try:
        fd_dir = Path("/proc/self/fd")
        if fd_dir.is_dir():
            soft = __import__("resource").getrlimit(__import__("resource").RLIMIT_NOFILE)[0]
            used = len(list(fd_dir.iterdir()))
            if soft > 0 and used > soft * 0.85:
                print(
                    f"  ✗ cannot spawn {identity}: {used}/{soft} fds open — "
                    "the process is near its descriptor ceiling; reap or restart the coordinator",
                    flush=True,
                )
                return None
    except Exception:  # noqa: BLE001 — the guard is best-effort, never a spawn blocker
        pass

    log_fh = _open_and_forget(log_file)
    proc = subprocess.Popen(
        argv,
        cwd=repo_root,
        stdout=log_fh,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        env=env,
    )
    log_fh.close()  # the child holds its own descriptor (fd-leak fix)
    pid_file.write_text(str(proc.pid))
    # track for the console's orphan cleanup (web restart leaves PPID-1 agents)
    with contextlib.suppress(OSError):
        from suijin.server.swarm.structured import _track_hunt_pid

        _track_hunt_pid(proc.pid)
    # the folder shows its population: one status file per agent, inside the swarm
    with best_effort("lifecycle.py:560 (agent_home.parent / 'status.json').write_text(json.dumps({'"):
        (agent_home.parent / "status.json").write_text(json.dumps({
            "identity": identity, "pid": proc.pid, "kind": agent_kind,
            "model": model, "tier": str(model).lower() if str(model).lower() in {"m1", "m2", "m3"} else "",
            "mode": mode, "permissions": permissions,
            "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }, indent=2))
    return identity, proc.pid


def run_swarm_spawn(args=None) -> int:
    """`suijin swarm spawn [-N count]` — spawn agents.
    count=1: one background process. count>1: lightweight asyncio agents
    inside the coordinator's process (share one Python interpreter —
    15 agents = ~200MB total, not 15 × 250MB = 3.75GB)."""
    from rich.console import Console

    console = Console()
    addr = _bus_addr()
    if not addr:
        console.print("[red]no coordinator — run [cyan]suijin swarm init[/cyan] first[/red]")
        return 1

    swarm_name = str(getattr(args, "swarm", "") or "").strip()
    use_tui = bool(getattr(args, "tui", False))
    count = max(1, int(getattr(args, "count", 1) or 1))
    sandbox_n = max(0, int(getattr(args, "sandbox", 0) or 0))

    if use_tui:
        return _spawn_tui(addr, swarm_name, console)

    if sandbox_n:
        # agents IN BOXES — the hypervisor path. Everything configured
        # on the mac (auth, settings, model) is mounted in: same files,
        # live. Sub-second per agent from the warm pile.
        from suijin.server.box import hypervisor as hv

        if not hv.engine_available():
            console.print("[red]no container engine — sandbox spawn needs orbstack or docker[/red]")
            return 1
        if not hv.image_exists():
            console.print("[yellow]sandbox image missing — building it now (one-time)…[/yellow]")
            hv.build_image(on_log=console.print)
        box_addr = hv.coordinator_addr_for_boxes(addr[1])
        # ONE BOX PER SWARM (operator 2026-12-16): the same swarm-box the web spawn
        # uses, so the one-box rule holds on every path - the runner included.
        from suijin.server.box import box_registry as _box_reg

        # THE BOX THE OPERATOR PICKED IS THE BOX (operator 2026-12-18): the session's
        # location (hero selector / sidebar) names an existing registry row - use it.
        # "swarm-box" stays the fallback only when no box was named.
        _wanted = str(getattr(args, "box", "") or "").strip()
        _swarm_box = next((row for row in _box_reg.listing() if _wanted and row.get("name") == _wanted), None) \
            or next((row for row in _box_reg.listing() if row.get("name") == "swarm-box"), None) \
            or _box_reg.create(_wanted or "swarm-box")
        with contextlib.suppress(Exception):  # a box hiccup never fails the spawn
            if _swarm_box.get("state") != "running":
                _swarm_box = _box_reg.start(str(_swarm_box["id"]))
            _box_reg.touch_box(str(_swarm_box["id"]))
        names = []
        for _ in range(sandbox_n):
            identity = f"agent-{int(time.time()) % 10000}-{os.urandom(2).hex()}-sbx"
            _mission = str(getattr(args, "mission", "") or "")
            name = hv.spawn_sandbox_agent(
                box_addr, identity, swarm_name or "default", on_log=console.print, mission=_mission,
                box_id=str(_swarm_box["id"]),
            )
            if name:
                names.append(name)
                console.print(f"  [green]✓[/green] {identity} in box [cyan]{name}[/cyan]")
        console.print(f"  [green]{len(names)}/{sandbox_n}[/green] boxed agent(s) live at {box_addr}")
        if names:
            console.print("  [cyan]suijin sandbox ls[/cyan] · [cyan]suijin swarm status[/cyan]")
            # no post-spawn refill: pool target defaults to 0 (summon to
            # keep idle boxes warm; spawns create on demand in ~0.3s)
        return 0 if names else 1

    if count > 1:
        # multiple: tell the COORDINATOR to spawn N work loops as asyncio
        # tasks inside its process — one interpreter, one import of suijin,
        # N independent agent loops each with full tool access
        spawned = []
        for i in range(count):
            identity = f"agent-{int(time.time()) % 10000}-{os.urandom(2).hex()}-{i}"
            # REGISTRATION IS THE HANDLER'S JOB (field 2026-12-06, review):
            # this used to INSERT an intent whose text was `auto-agent-<id>`
            # as a "register in db" hack — any polling agent claimed it and
            # went hunting "auto-agent-1234" as an objective. The
            # spawn_agents handler below registers every identity properly.
            spawned.append(identity)

        # ask the coordinator to run them (via a bus control message)
        from suijin.server.mesh.bus import BusClient

        bc = BusClient()
        if bc.connect(addr[0], addr[1], "spawner"):
            bc.publish(
                "/swarm/status",
                {
                    "event": "spawn_agents",
                    "count": count,
                    "swarm": swarm_name or "default",
                    "identities": spawned,
                    "agent_kind": str(getattr(args, "agent_kind", "") or "engagement"),
                },
            )
            bc.close()

        console.print(f"  [green]✓[/green] {len(spawned)} agent(s) requested (shared process, full tools)")
        console.print(f"  memory: ~{15 * len(spawned)}MB total (one interpreter)")
        console.print("  [cyan]suijin swarm status[/cyan] to see them")
    elif count == 1:
        # single: spawn as a host process (same as before)
        identity, pid = _spawn_agent(
            addr[1],
            model=str(getattr(args, "model", "") or ""),
            mission=str(getattr(args, "mission", "") or ""),
            swarm=swarm_name,
            mode=str(getattr(args, "mode", "") or ""),
            permissions=str(getattr(args, "permissions", "") or ""),
            agent_kind=str(getattr(args, "agent_kind", "") or "engagement"),
        )
        console.print(f"  [green]✓[/green] {identity} (pid {pid}) → '{swarm_name}' (background)")
    else:
        # multiple: spawn as asyncio tasks in the coordinator's process
        # — they share one interpreter, memory stays flat
        from suijin.server.mesh.bus import BusClient

        spawned = []
        for i in range(count):
            identity = f"agent-{int(time.time()) % 10000}-{os.urandom(2).hex()}-{i}"
            bc = BusClient()
            if bc.connect(addr[0], addr[1], identity):
                bc.publish("/swarm/status", {"event": "agent_joined", "agent": identity, "pid": -1})
                spawned.append(identity)
                bc.close()
            time.sleep(0.05)

        # write the pid file pointing at the coordinator's process
        pid_file = Path(tempfile.gettempdir()) / "suijin-swarm-agents.pid"
        pid_file.write_text(",".join(spawned))

        console.print(f"  [green]✓[/green] {len(spawned)} agent(s) spawned (shared process)")
        console.print(f"  memory: ~{10 * len(spawned)}MB total (shared interpreter)")
        console.print("  [cyan]suijin swarm status[/cyan] to see them all")
    return 0


def _spawn_tui(addr: tuple[str, int], swarm_name: str, console) -> int:
    """Spawn with the full TUI — claims an intent and launches."""
    identity = f"agent-{int(time.time()) % 10000}-{os.urandom(2).hex()}"

    intent = _claim_intent_for(identity, swarm_name)
    if not intent:
        # No open intents — but maybe one is RUNNING. Multiple agents on
        # the same target is the whole point of a swarm. Create a parallel
        # lane on the same work instead of erroring out.
        intent = _parallel_lane(identity, swarm_name, console)
        if not intent:
            console.print("[yellow]no work in the queue[/yellow]")
            console.print('  add work: [cyan]suijin swarm intent "test X for Y"[/cyan]')
            return 1

    console.print(f"[cyan]{identity}[/cyan] → {intent['text'][:70]}")
    console.print("  launching…\n")

    from suijin.server.mesh.bus import BusClient

    bus = BusClient()
    if not bus.connect(addr[0], addr[1], identity):
        console.print("[red]cannot connect[/red]")
        return 1
    bus.publish("/swarm/status", {"event": "agent_joined", "agent": identity, "pid": os.getpid()})

    import threading

    def _hb():
        while True:
            bus.publish("/swarm/status", {"event": "heartbeat", "agent": identity})
            time.sleep(5)

    threading.Thread(target=_hb, daemon=True).start()

    try:
        import asyncio

        # LOAD THE OPERATOR'S ACTUAL CONFIG — the old bare dict fell back
        # to deepseek (the code default) instead of the operator's provider
        from suijin.server.platform.lib.config_loader import load_config
        from suijin.server.redteam.lib.redteamer import run_red_team_async

        config = load_config()
        config["objective"] = intent["text"]
        config["target"] = intent.get("engagement", swarm_name)
        asyncio.run(run_red_team_async(config, intent["text"]))
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        bus.close()


def _parallel_lane(agent_id: str, swarm: str, console) -> dict | None:
    """No open intents but some are RUNNING — create a parallel lane on
    the same target. Multiple agents working the same target from
    different angles IS the swarm. The operator's complaint: 'why are
    they hogging, they can share if there's nothing.'"""
    with contextlib.suppress(Exception):
        db = _db()
        # find the most recent running intent in this swarm
        if swarm:
            row = db.execute(
                "SELECT id, text, engagement FROM intents WHERE state = 'running' AND swarm = ? ORDER BY claimed_at DESC LIMIT 1",
                (swarm,),
            ).fetchone()
        else:
            row = db.execute(
                "SELECT id, text, engagement FROM intents WHERE state = 'running' ORDER BY claimed_at DESC LIMIT 1"
            ).fetchone()

        if not row:
            db.close()
            return None

        orig_id, orig_text, engagement = row
        # create a parallel lane: same target, this agent's own copy
        lane_text = f"{orig_text} (parallel lane — {agent_id})"
        lane_id = "in_" + hashlib.sha1(f"{agent_id}:{orig_text}".encode()).hexdigest()[:12]
        db.execute(
            "INSERT OR IGNORE INTO intents (id, text, state, engagement, created_at, swarm, agent_id, claimed_at) "
            "VALUES (?, ?, 'running', ?, ?, ?, ?, ?)",
            (lane_id, lane_text, engagement, time.time(), swarm or "default", agent_id, time.time()),
        )
        db.commit()
        db.close()
        console.print(f"  [dim]joining running work: {orig_text[:50]}[/dim]")
        return {"id": lane_id, "text": orig_text, "engagement": engagement}
    return None


def _claim_intent_for(agent_id: str, swarm: str = "") -> dict | None:
    """Claim the next open intent, optionally filtered by swarm."""
    with contextlib.suppress(Exception):
        db = _db()
        if swarm:
            row = db.execute(
                "SELECT id, text, engagement FROM intents WHERE state = 'open' AND swarm = ? ORDER BY created_at LIMIT 1",
                (swarm,),
            ).fetchone()
        else:
            row = db.execute(
                "SELECT id, text, engagement FROM intents WHERE state = 'open' ORDER BY created_at LIMIT 1"
            ).fetchone()
        if not row:
            db.close()
            return None
        iid, text, engagement = row
        db.execute(
            "UPDATE intents SET state = 'running', agent_id = ?, claimed_at = ? WHERE id = ? AND state = 'open'",
            (agent_id, time.time(), iid),
        )
        db.commit()
        db.close()
        return {"id": iid, "text": text, "engagement": engagement}
    return None


# ── attach / stop / status ────────────────────────────────────────────


def _resolve_agent_fragment(fragment: str) -> tuple[str, str] | None:
    """Any natural fragment → ('host', agent-id) or ('box', box-name).

    Accepts: full agent id, agent fragment ('5476-f85a'), box name
    ('suijin-sbx-default-agent-5476-f85a-sbx'), box fragment. Host
    agents resolve via pid files; boxed agents via docker ps."""
    frag = str(fragment or "").strip().lower()
    if not frag:
        return None

    # host agents: pid files
    for pf in sorted(
        Path(tempfile.gettempdir()).glob("suijin-agent-*.pid"), key=lambda p: p.stat().st_mtime, reverse=True
    ):
        aid = pf.stem.replace("suijin-agent-", "")
        if frag in aid.lower():
            with best_effort('lifecycle.py:846 os.kill(int(pf.read_text().strip()), 0)'):
                os.kill(int(pf.read_text().strip()), 0)  # alive check
                return ("host", aid)

    # boxed agents: docker containers
    with contextlib.suppress(Exception):
        r = subprocess.run(
            ["docker", "ps", "--filter", "name=suijin-sbx", "--format", "{{.Names}}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        for name in (r.stdout or "").split():
            if frag in name.lower():
                return ("box", name)

    # bare fragment like '5476-f85a' → try as agent-<frag> against boxes
    with contextlib.suppress(Exception):
        r = subprocess.run(
            ["docker", "ps", "--filter", "name=suijin-sbx", "--format", "{{.Names}}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        for name in (r.stdout or "").split():
            if "agent-" + frag in name:
                return ("box", name)
    return None


def run_swarm_attach(args=None) -> int:
    """`suijin swarm attach <anything>` — watch a live agent.

    Accepts any natural fragment: full agent id, '5476-f85a', or a box
    name from `sandbox ls`. Host agents follow their log file; boxed
    agents follow `docker logs -f` (the first cut only knew host files —
    boxed agents were unviewable, the 'kind of broken' report)."""
    from rich.console import Console

    console = Console()
    frag = str(getattr(args, "agent_id", "") or "").strip()

    hit = _resolve_agent_fragment(frag) if frag else None
    if not hit:
        # nothing matched (or nothing given) — list every watchable agent
        console.print("[yellow]watchable agents (any fragment works):[/yellow]")
        for pf in sorted(
            Path(tempfile.gettempdir()).glob("suijin-agent-*.pid"), key=lambda p: p.stat().st_mtime, reverse=True
        )[:10]:
            aid = pf.stem.replace("suijin-agent-", "")
            alive = "  "
            with best_effort('lifecycle.py:897 os.kill(int(pf.read_text().strip()), 0)'):
                os.kill(int(pf.read_text().strip()), 0)
                alive = "●"
            console.print(f"  host {alive} {aid}")
        with contextlib.suppress(Exception):
            r = subprocess.run(
                ["docker", "ps", "--filter", "name=suijin-sbx", "--format", "{{.Names}}"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            for name in (r.stdout or "").split():
                if "pool" not in name:
                    console.print(f"  box  ● {name}")
        return 1

    kind, ref = hit
    console.print(f"[bold]viewing {ref}[/bold] ({kind}) — Ctrl+C to detach\n")
    try:
        if kind == "host":
            log_file = Path(tempfile.gettempdir()) / f"suijin-agent-{ref}.log"
            proc = subprocess.Popen(["tail", "-n", "40", "-f", str(log_file)], stdin=subprocess.DEVNULL)
        else:
            proc = subprocess.Popen(["docker", "logs", "-f", "--tail", "40", ref], stdin=subprocess.DEVNULL)
        proc.wait()
    except KeyboardInterrupt:
        with best_effort('lifecycle.py:923 proc.terminate()'):
            proc.terminate()
        console.print("\n[dim]detached[/dim]")
    return 0


def run_swarm_pause(args=None) -> int:
    """`suijin swarm pause` — graceful pause: the agent's CURRENT tool call /
    iteration finishes, then it holds. Not a SIGSTOP mid-stream (which
    breaks TCP connections and loses in-flight LLM tokens).
    Resume: suijin swarm resume — agents continue from the pause point."""
    from rich.console import Console

    console = Console()

    # write a pause flag to the mesh dir — agents' run loops check it
    # before starting the next iteration (same mechanism as the
    # engagement console's ESC ESC pause)
    from suijin.server.mesh.bus import bus_port_file

    flag = bus_port_file().parent / "pause-swarm"
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.write_text(str(time.time()))
    console.print("[yellow]pause flag set[/yellow] — agents finish their current step, then hold")
    console.print("  [cyan]suijin swarm resume[/cyan] to continue")
    return 0


def run_swarm_resume(args=None) -> int:
    """`suijin swarm resume` — clear the pause flag; agents continue."""
    from rich.console import Console

    from suijin.server.mesh.bus import bus_port_file

    console = Console()
    flag = bus_port_file().parent / "pause-swarm"
    with best_effort('lifecycle.py:959 flag.unlink(missing_ok=True)'):
        flag.unlink(missing_ok=True)
    # broadcast resume on the bus
    addr = _bus_addr()
    if addr:
        from suijin.server.mesh.bus import BusClient

        bc = BusClient()
        if bc.connect(addr[0], addr[1], "resume-broadcaster"):
            bc.publish("/swarm/status", {"event": "resume"})
            bc.close()
    console.print("[green]resumed — agents continue from where they held[/green]")
    return 0


HOST_AGENT_MB = 220  # measured: a host agent's python + tool tree
BOX_AGENT_MB = 160  # measured: a boxed agent container


def spawn_capacity_check(host_n: int, boxed_n: int) -> tuple[bool, str]:
    """Pre-flight: does this spawn plan fit in memory?

    The 50-agent field run: 25 host + 25 boxed ≈ 9.5GB on a machine
    already using 8 of 16 → silent system-wide OOM, everything died at
    load 16. This guard refuses plans that exceed 85% of RAM and names
    the largest safe count."""
    with contextlib.suppress(Exception):
        import psutil

        vm = psutil.virtual_memory()
        need_mb = host_n * HOST_AGENT_MB + boxed_n * BOX_AGENT_MB
        budget_mb = vm.total / 1e6 * 0.85 - (vm.total - vm.available) / 1e6
        if need_mb > budget_mb:
            # largest safe combo preserving the host:boxed ratio
            per_pair = HOST_AGENT_MB + BOX_AGENT_MB
            if host_n and boxed_n:
                pairs = max(0, int(budget_mb // per_pair))
                suggestion = f"~{pairs} host + {pairs} boxed"
            elif host_n:
                suggestion = f"~{max(0, int(budget_mb // HOST_AGENT_MB))} host"
            else:
                suggestion = f"~{max(0, int(budget_mb // BOX_AGENT_MB))} boxed"
            return False, (
                f"this plan needs ~{need_mb:.0f}MB of memory.\n"
                f"    your machine: {vm.total / 1e9:.0f}GB total · {(vm.total - vm.available) / 1e9:.1f}GB "
                f"already in use · 0.85 safety ceiling\n"
                f"    → ~{budget_mb:.0f}MB left for agents ≈ {suggestion}.\n"
                "    free memory (close apps / stop other swarms) or override with --force."
            )
    return True, ""


def run_swarm_hunt(
    title: str = "",
    host_n: int = 0,
    boxed_n: int = 0,
    force: bool = False,
    swarm: str = "",
    model: str = "",
    mode: str = "",
    permissions: str = "",
    agent_kind: str = "engagement",
    box_name: str = "",
) -> int:
    """`suijin swarm hunt "<title>"` — start a hunt by TITLE.

    The title IS the work (operator design, 2026-11-06): the swarm is
    named for the engagement title and agents follow it directly as
    their standing mission — no intents required. Intents can still be
    queued later for specific lanes; they take priority when present.
    swarm: explicit swarm name — the console passes its (uniquified)
    session id here; the default re-slugs the title. Field 2026-11-17:
    when the session uniquifier appended -2, agents registered under the
    BASE slug while the console read the -2 session — the session looked
    idle forever, no stop button, no steering.
    CLI twin of the TUI new-hunt flow."""
    # A FRESH SPAWN IS AN ORDER TO RUN (operator 2026-11-30, "random pausing"): a stale
    # fleet pause flag from an earlier session froze every engagement at its first turn
    # for an hour and a half. Spawning clears it; Stop writes it, Start clears it.
    with best_effort("lifecycle.py:1038 bus_port_file().parent.joinpath('pause-swarm').unlink(missin"):
        from suijin.server.mesh.bus import bus_port_file

        bus_port_file().parent.joinpath("pause-swarm").unlink(missing_ok=True)
    """`suijin swarm hunt "<title>"` — start a hunt by TITLE.

    The title IS the work (operator design, 2026-11-06): the swarm is
    named for the engagement title and agents follow it directly as
    their standing mission — no intents required. Intents can still be
    queued later for specific lanes; they take priority when present.
    CLI twin of the TUI new-hunt flow."""
    from rich.console import Console

    console = Console()
    title = str(title or "").strip()
    if not title:
        console.print('[red]usage: suijin swarm hunt "what to hunt" --host N --boxed N[/red]')
        return 1
    addr = _bus_addr()
    if not addr:
        console.print("[yellow]no coordinator — starting one…[/yellow]")
        if not start_coordinator():
            console.print("[red]could not start the swarm[/red]")
            return 1
        # `init <title>` also queues the title into the DEFAULT swarm's intent queue, but a hunt
        # named for its own swarm follows the title directly. Left in place the intent outlives
        # its session as orphaned work — and one open intent anywhere pauses the idle autopilot.
        if swarm:
            _drop_unclaimed_intent(title, "default")
    host_n = max(0, int(host_n or 0))
    boxed_n = max(0, int(boxed_n or 0))
    if not host_n and not boxed_n:
        host_n = 4  # sensible default: 4 host agents
    ok, why = spawn_capacity_check(host_n, boxed_n)
    if not ok and not force:
        console.print(f"[red]✗ too many agents for this host:[/red] {why}")
        return 1
    # the swarm name follows the title slug — the console maps sessions
    # (chats) to swarms by this name, so stop/delete/list stay coherent
    from suijin.server.swarm.structured import _slug as _title_slug

    swarm_name = str(swarm).strip() or _title_slug(title)
    console.print(f"  hunt: [bold]{title[:70]}[/bold]")
    console.print(f"  agents: {host_n} host + {boxed_n} boxed — the title is their standing mission")
    rc = 0
    if boxed_n:
        import types as _types

        r = run_swarm_spawn(
            _types.SimpleNamespace(tui=False, swarm=swarm_name, count=0, sandbox=boxed_n, mission=title, model=model, mode=mode, permissions=permissions, agent_kind=agent_kind, box=box_name)
        )
        rc = rc or r
    for _ in range(host_n):
        import types as _types

        r = run_swarm_spawn(_types.SimpleNamespace(tui=False, swarm=swarm_name, count=1, sandbox=0, mission=title, model=model, mode=mode, permissions=permissions, agent_kind=agent_kind))
        rc = rc or r
    console.print("  [cyan]suijin swarm console[/cyan] to watch · [cyan]suijin swarm say[/cyan] to steer")
    return rc


def run_swarm_control() -> int:
    """`suijin swarm control` — the full-screen hub (state + actions)."""
    from suijin.server.swarm.control import run_hub_cmd

    return run_hub_cmd()


def run_swarm_say(args=None) -> int:
    """`suijin swarm say "message"` — message every live agent.

    The message lands as an OPERATOR INTERJECTION inside each agent's
    current conversation at the next turn boundary (not just a log
    line) — steer the swarm mid-engagement.
    """
    from rich.console import Console

    console = Console()
    message = str(getattr(args, "message", "") or "").strip()
    if not message:
        console.print('[red]usage: suijin swarm say "what to say"[/red]')
        return 1
    swarm_filter = str(getattr(args, "swarm", "") or "").strip()
    addr = _bus_addr()
    if not addr:
        console.print("[red]no swarm — run [cyan]suijin swarm init[/cyan] first[/red]")
        return 1

    # live agents: heartbeat in the last 30s; --swarm scopes it (S2: say used to text
    # every live agent on the MACHINE — a real defect against parallel swarms)
    import sqlite3

    from suijin.server.swarm.coordinator import swarm_db_path

    agents = []
    with contextlib.suppress(Exception):
        db = sqlite3.connect(str(swarm_db_path()), timeout=5)
        cutoff = time.time() - 30
        if swarm_filter:
            agents = [
                r[0]
                for r in db.execute(
                    "SELECT id FROM agents WHERE last_heartbeat > ? AND swarm = ? ORDER BY id", (cutoff, swarm_filter)
                ).fetchall()
            ]
        else:
            agents = [
                r[0]
                for r in db.execute("SELECT id FROM agents WHERE last_heartbeat > ? ORDER BY id", (cutoff,)).fetchall()
            ]
        db.close()

    if not agents:
        console.print("[yellow]no live agents to message[/yellow]")
        return 1

    from suijin.server.mesh.bus import BusClient

    bc = BusClient()
    if not bc.connect(addr[0], addr[1], f"operator-{os.urandom(2).hex()}"):
        console.print("[red]cannot reach the swarm bus[/red]")
        return 1
    for identity in agents:
        bc.publish(f"/agent/{identity}/steer", {"message": message})
    bc.close()

    console.print(f"[green]✓ messaged {len(agents)} agent(s):[/green] {message}")
    console.print("[dim]agents receive it as an operator interjection on their next turn[/dim]")
    return 0


def run_swarm_stop_all(args=None) -> int:
    """`suijin swarm stop` — GRACEFUL shutdown: broadcast a stop event on
    the bus, agents see it before their next step and exit clean (their
    current tool call finishes), THEN kill stragglers, THEN stop the
    coordinator. One command, no error messages."""
    from rich.console import Console

    console = Console()

    # 1. broadcast graceful stop — agents exit their loops cleanly.
    # FIELD 2026-12-06 (review): this published to /swarm/status, which
    # agents never subscribe to — the exact bug the comment at agent.py's
    # /cmd/** subscription says was fixed. The command bus is the topic:
    # its handler matches the topic TAIL, so /cmd/graceful_stop lands.
    addr = _bus_addr()
    if addr:
        from suijin.server.mesh.bus import BusClient

        bc = BusClient()
        if bc.connect(addr[0], addr[1], "stop-broadcaster"):
            bc.publish("/cmd/graceful_stop", {"event": "graceful_stop"})
            bc.close()
        else:
            # NO BROADCAST, NO THEATER (rule 2): a dead bus used to skip the
            # graceful phase silently — stop then read as "graceful" while
            # everything actually died by SIGTERM.
            _log.warning("graceful stop: bus unreachable at %s:%s — falling through to SIGTERM", *addr)
            console.print("[red]bus unreachable — no graceful broadcast; killing stragglers directly[/red]")
        console.print("[yellow]stop broadcast — agents finishing their current step…[/yellow]")
        time.sleep(2)  # let them land

    # 2. SIGTERM any stragglers (they should have exited in step 1).
    # PID-REUSE GUARD (field 2026-12-06, review): a pid file outlives its
    # agent — an agent that died on its own never cleans it up, and the OS
    # hands that pid to an unrelated process. Verify the pid is alive AND
    # still a suijin agent before signalling; a stale file is just removed.
    pid_files = list(Path(tempfile.gettempdir()).glob("suijin-agent-*.pid"))
    stopped = 0
    for pf in pid_files:
        try:
            pid = int(pf.read_text().strip())
            if _pid_is_suijin_agent(pid):
                os.kill(pid, signal.SIGTERM)
                stopped += 1
            else:
                _log.debug("stop: stale pid file %s (pid %s not a live agent) — removed", pf.name, pid)
            pf.unlink(missing_ok=True)
        except Exception as error:  # noqa: BLE001 — one bad pid file never stops the sweep
            _log.debug("stop: pid file %s unreadable: %s", pf.name, error)
    if stopped:
        console.print(f"[yellow]{stopped} agent(s) terminated[/yellow]")

    # 3. stop the coordinator last (it hosts the bus)
    from suijin.server.mesh.bus import bus_port_file

    with best_effort('lifecycle.py:1224 bus_port_file().unlink(missing_ok=True)'):
        bus_port_file().unlink(missing_ok=True)
    with contextlib.suppress(Exception):
        subprocess.run(["pkill", "-f", "suijin.server.swarm.coordinator"], capture_output=True, timeout=5)
    # 4. remove engagement boxes — their agents exited via /cmd/stop;
    # the containers themselves die here (data survives: mounted).
    # The 5-of-10 field bug: pid files only ever knew host agents.
    # Sandboxes exist only when an engine is listening; with none up there is nothing to remove —
    # and running docker would start OrbStack (operator 2026-11-28).
    from suijin.server.box.hypervisor import engine_socket as _engine_socket

    if _engine_socket():
        _stop_sandboxes(console)
    console.print("[green]swarm stopped — clean[/green]")
    return 0


def _stop_sandboxes(console) -> None:
    """``swarm stop``'s box half: remove every agent sandbox and the warm pile."""
    with contextlib.suppress(Exception):
        from suijin.server.box import hypervisor as _hv

        removed = 0
        for box in _hv.sandbox_ls():
            if _hv.sandbox_stop(box["name"]):  # agent boxes AND the pile — stop means everything dies
                removed += 1
        for name in _hv.pool_members():
            if _hv.sandbox_stop(name):
                removed += 1
        if removed:
            console.print(f"[yellow]{removed} box(es) removed[/yellow]")
    with contextlib.suppress(Exception):
        subprocess.run(
            ["docker", "rm", "-f"]
            + [
                n
                for n in subprocess.run(
                    ["docker", "ps", "-aq", "--filter", "name=suijin-sbx"], capture_output=True, text=True, timeout=15
                ).stdout.split()
            ],
            capture_output=True,
            timeout=60,
        )
