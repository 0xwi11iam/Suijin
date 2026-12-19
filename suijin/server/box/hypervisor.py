"""Suijin hypervisor — on-demand agent sandboxes, like a hypervisor.

Measured on OrbStack (2026-11-06): container start from a cached image
0.32s; start of a pre-created container 0.07s. The ONLY slow path is
building the template image — which happens once per suijin change,
never on the engagement path.

Design (plan: agent-vault/plans/2026-11-06-hypervisor.md):
  image     linux + python + suijin + tools  (baked, rare rebuilds)
  mounts    config/credentials/sessions/engagements  (live, never
            rebuilt — settings edits on the mac are visible to every
            box instantly because it's the SAME file through a window)

Mount layout inside the box (HOME=/root, so the stock config loader
resolves everything with ZERO path translation):
  /root/.suijin/config        ← ~/.suijin/config          (ro)
  /root/.suijin/swarm         ← ~/.suijin/swarm           (rw, shared db)
  /root/.suijin/engagements   ← ~/.suijin/engagements     (rw, the data)

Networking: containers are not localhost — agents get the coordinator
at host.docker.internal:<port> (OrbStack/docker-desktop) or the docker
bridge gateway IP (raw linux docker), probed at spawn, never guessed.

Engine selection goes through the box engine (orb first on macOS,
docker everywhere else) — capability checks, no platform guesses.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from suijin.server.platform.lib.swallow import best_effort

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
DOCKERFILE = REPO_ROOT / "suijin" / "server" / "box" / "sandbox.Dockerfile"

IMAGE_NAME = "suijin/sandbox-base"
POOL_PREFIX = "suijin-sbx-pool"
SBX_PREFIX = "suijin-sbx"

# ── engine passthrough (the box engine owns detection) ──────────


def _engine_bin() -> str:
    """Containers speak DOCKER; OrbStack IS a docker daemon.

    The box engine's 'orb' binary drives OrbStack MACHINES (a different
    model, used by `suijin box`). For containers the docker CLI is the
    interface — OrbStack's daemon answers on the orbstack context. Probe
    docker first (works for OrbStack AND Docker AND raw linux), fall
    back to the box engine's pick."""
    with contextlib.suppress(FileNotFoundError):
        r = subprocess.run(["docker", "ps"],
                           capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        if r.returncode == 0:
            return "docker"
    from suijin.server.box.engine import _engine_binary, detect_engine

    return _engine_binary(detect_engine(interactive=False))


def _live_unix_socket(path: str, timeout: float = 0.5) -> bool:
    """Is something LISTENING at this unix socket? A socket file outlives the engine that made it
    (Docker Desktop leaves one behind), so existence proves nothing; a connection does."""
    import socket as _socket

    if not path or not os.path.exists(path):
        return False
    client = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    client.settimeout(timeout)
    try:
        client.connect(path)
        return True
    except OSError:
        return False
    finally:
        client.close()


def docker_endpoint() -> str:
    """The unix socket the docker CLI would talk to: DOCKER_HOST, else the current context's
    endpoint, else the default. Empty when it is not a local unix socket."""
    import json as _json
    from pathlib import Path as _Path

    env = os.environ.get("DOCKER_HOST", "").strip()
    if env:
        return env[len("unix://"):] if env.startswith("unix://") else ""
    home = _Path.home()
    with contextlib.suppress(OSError, ValueError):
        config = _json.loads((home / ".docker" / "config.json").read_text())
        name = str(config.get("currentContext") or "")
        if name and name != "default":
            for meta in (home / ".docker" / "contexts" / "meta").glob("*/meta.json"):
                data = _json.loads(meta.read_text())
                if str(data.get("Name") or "") == name:
                    host = str(((data.get("Endpoints") or {}).get("docker") or {}).get("Host") or "")
                    return host[len("unix://"):] if host.startswith("unix://") else ""
            return ""                       # a context that does not resolve: nothing to talk to
    return "/var/run/docker.sock"


def engine_socket() -> str:
    """The docker endpoint, if an engine is ALREADY listening on it — found by files and one
    socket connect, never by running docker. On macOS the docker CLI starts OrbStack whenever it
    runs, so every background path (the web console, the data layer, ``swarm stop``) asks this
    first and reports "no engine" instead of waking one (operator 2026-11-28).

    It must be the endpoint docker would actually use: a machine can hold a stale socket file
    from another engine (Docker Desktop's) while its current context — OrbStack's — is down."""
    endpoint = docker_endpoint()
    return endpoint if endpoint and _live_unix_socket(endpoint) else ""


def _docker(*args: str, timeout: int = 900, check: bool = False, wake: bool = True) -> tuple[int, str]:
    """Run one docker command. ``wake=False`` is for background callers: with no engine already
    listening it answers at once instead of starting one."""
    if not wake and not engine_socket():
        return 1, "no container engine is running"
    if _engine_bin() == "docker":
        from suijin.server.box.engine import docker_cli

        cmd = docker_cli(*args)
    else:
        cmd = [_engine_bin(), *args]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        out = (r.stdout or "") + (r.stderr or "")
        if check and r.returncode != 0:
            raise RuntimeError(f"{cmd} failed: {out[:300]}")
        return r.returncode, out.strip()
    except subprocess.TimeoutExpired:
        return 124, f"timeout: {cmd}"


def engine_available(wake: bool = True) -> bool:
    """Is a container engine answering? ``wake=False`` never starts one to find out."""
    rc, _ = _docker("ps", timeout=10, wake=wake)
    return rc == 0


# ── image fingerprint: what legitimately invalidates the cache ──


def _pyproject_version() -> str:
    with contextlib.suppress(Exception):
        import importlib.metadata as _md

        return _md.version("suijin")
    with contextlib.suppress(Exception):
        txt = (REPO_ROOT / "pyproject.toml").read_text()
        m = re.search(r'^version\s*=\s*"([^"]+)"', txt, re.M)
        if m:
            return m.group(1)
    return "0"


DOCKERFILE_TEXT = """# GENERATED by suijin/server/box/hypervisor.py — works from BOTH the
# repo tree and a pip install (the context is self-assembled: the
# installed suijin package + a generated pyproject with real deps).
# KALI base with the full toolchain (matches the box provisioner).
FROM kalilinux/kali-rolling
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 HOME=/root GOBIN=/usr/local/bin
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-pip python3-venv ca-certificates curl wget git jq unzip xz-utils sudo \
        dnsutils iputils-ping net-tools sqlite3 libsqlite3-0 \
        nmap sqlmap nuclei httpx-toolkit subfinder katana ffuf whatweb nikto \
        masscan dirb gobuster whois exploitdb openssh-client \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY . /app
RUN pip3 install --break-system-packages .
ENTRYPOINT ["python3", "-u", "-m", "suijin.server.swarm.agent"]
"""


def _build_context_dir() -> Path:
    """Assemble the docker build context from the INSTALLED package —
    repo layout and site-packages layout both work (the first field
    version COPYied the whole repo/syste-packages as context)."""
    import importlib.metadata as _md
    import shutil
    import tempfile

    pkg_dir = Path(__file__).resolve().parent.parent.parent.parent / "suijin"
    ctx = Path(tempfile.mkdtemp(prefix="suijin-sbx-build-"))
    shutil.copytree(
        pkg_dir, ctx / "suijin",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "tests", "*.log"),
    )
    deps: list = []
    with contextlib.suppress(Exception):
        deps = [d for d in (_md.requires("suijin") or []) if ";" not in d or "extra" not in d]
    deps_str = "\n".join(f'  "{d}",' for d in deps) or '  "requests",'
    version = _pyproject_version()
    (ctx / "pyproject.toml").write_text(
        f'''[build-system]
requires = ["setuptools>=61"]
build-backend = "setuptools.build_meta"

[project]
name = "suijin"
version = "{version}"
dependencies = [
{deps_str}
]

[tool.setuptools.packages.find]
include = ["suijin*"]
'''
    )
    (ctx / "Dockerfile").write_text(DOCKERFILE_TEXT)
    (ctx / ".dockerignore").write_text("suijin/tests\n**/__pycache__\n*.pyc\n")
    return ctx


def image_fingerprint() -> str:
    """Hash of everything baked into the image: version, Dockerfile,
    requirements, and the python source tree. Two builds with the same
    fingerprint are interchangeable — no rebuild. Settings/credentials
    are NOT part of this (they're mounted, not baked)."""
    h = hashlib.sha256()
    h.update(_pyproject_version().encode())
    for p in (DOCKERFILE, REPO_ROOT / "suijin" / "requirements.txt"):
        with contextlib.suppress(Exception):
            h.update(p.read_bytes())
    src = REPO_ROOT / "suijin"
    for f in sorted(src.rglob("*.py")):
        h.update(str(f.relative_to(REPO_ROOT)).encode())
        h.update(f.read_bytes())
    return h.hexdigest()[:16]


def image_tag() -> str:
    return f"{IMAGE_NAME}:v{_pyproject_version()}"


def image_labels(tag: str | None = None) -> dict:
    rc, out = _docker("image", "inspect", tag or image_tag(), "--format", "{{json .Config.Labels}}", timeout=15)
    if rc != 0:
        return {}
    with contextlib.suppress(Exception):
        return json.loads(out) or {}
    return {}


def image_exists(tag: str | None = None) -> bool:
    rc, _ = _docker("image", "inspect", tag or image_tag(), timeout=15)
    return rc == 0


def image_is_fresh() -> bool:
    """True when the local image matches what the current tree would
    build (fingerprint label matches). Stale → rebuild in background,
    running boxes keep running, new spawns get the new image."""
    return image_labels().get("suijin.fingerprint") == image_fingerprint()


def build_image(force: bool = False, on_log=print) -> str:
    """Build the template image. Slow ONCE; identical fingerprints skip
    instantly unless forced. The context is SELF-ASSEMBLED from the
    installed package — repo and pip installs build identically."""
    tag = image_tag()
    fp = image_fingerprint()
    if not force and image_labels().get("suijin.fingerprint") == fp:
        on_log(f"  ✓ {tag} already built and fresh (fingerprint {fp}) — nothing to do")
        return tag
    ctx = _build_context_dir()
    try:
        on_log(f"  building {tag} (fingerprint {fp})… one-time, cached afterwards")
        rc, out = _docker(
            "build",
            "-f", str(ctx / "Dockerfile"),
            "-t", tag,
            "--label", f"suijin.fingerprint={fp}",
            "--label", f"suijin.built_at={int(time.time())}",
            str(ctx),
            timeout=1800,
        )
    finally:
        with best_effort('hypervisor.py:288 _sh.rmtree(ctx, ignore_errors=True)'):
            import shutil as _sh

            _sh.rmtree(ctx, ignore_errors=True)
    if rc != 0:
        raise RuntimeError(f"image build failed: {out[-500:]}")
    on_log(f"  ✓ {tag} built")
    return tag


# ── host-side paths the boxes see ───────────────────────────────


def _mac_home_suijin() -> Path:
    from suijin.server.platform.lib.workspace import base_dir

    return base_dir()  # ~/.suijin


def _box_workspace(box_id: str) -> Path:
    """The box's own workspace on the host (its isolated world inside the box)."""
    path = _mac_home_suijin() / "boxes" / box_id / "box"
    for sub in ("engagements", "config"):
        (path / sub).mkdir(parents=True, exist_ok=True)
    return path


def sandbox_spec(name: str, coordinator: str, identity: str, engagement: str = "default", mission: str = "", box_id: str = "") -> dict:
    """Everything needed to `docker create` one agent sandbox.

    ISOLATION (operator 2026-12-16: "everything the agent runs and does is
    isolated to its own folder"): with a box_id the agent's workspace is the
    BOX's own folder mounted at /box (SUIJIN_WORKSPACE), so nothing it writes
    lands in the operator's real tree; only the swarm db is shared, because the
    coordinator and every agent coordinate through it. Without a box_id the old
    layout is kept for adopted containers."""
    home = _mac_home_suijin()
    (home / "engagements").mkdir(parents=True, exist_ok=True)
    env = {
        "SUIJIN_COORDINATOR": coordinator,
        "SUIJIN_IDENTITY": identity,
        "SUIJIN_ENGAGEMENT": engagement,
        # config loader resolves ~/.suijin/config; HOME=/root in image
        "HOME": "/root",
    }
    if box_id:
        env["SUIJIN_WORKSPACE"] = "/box"
    # THE SWARM ID REACHES THE AGENT (operator 2026-12-15): without it the
    # boxed agent runs as swarm "default" and its mesh mail, mission and
    # journal rows land outside the swarm that spawned it.
    argv = ["--coordinator", coordinator, "--identity", identity, "--swarm", engagement]
    if mission:
        env["SUIJIN_MISSION"] = mission  # the engagement title — followed when the queue runs dry
        argv += ["--mission", mission]
    if box_id:
        mounts = [
            f"{_box_workspace(box_id) / 'config'}:/root/.suijin/config:ro",
            # shared swarm db (coordinator on the host + every agent coordinate through it)
            f"{home / 'swarm'}:/root/.suijin/swarm:rw",
            # the box's OWN workspace - every write stays inside it (no window on the real tree)
            f"{_box_workspace(box_id)}:/box:rw",
        ]
    else:
        mounts = [
            # config ro — credentials/sessions/settings live-update by
            # construction (same file through a window; no sync step)
            f"{home / 'config'}:/root/.suijin/config:ro",
            # shared swarm db (coordinator on the host + every agent)
            f"{home / 'swarm'}:/root/.suijin/swarm:rw",
            # the engagements ROOT, not one slug — agents derive their
            # own engagement dir (e.g. _default) and every write must
            # land on the host regardless of slug. First field run
            # mounted a single slug, agent wrote to _default, data died
            # with the box (2026-11-06).
            f"{home / 'engagements'}:/root/.suijin/engagements:rw",
        ]
    return {
        "name": name,
        "image": image_tag(),
        "mounts": mounts,
        "env": env,
        "args": argv,
    }


def _host_gateway_addr() -> str:
    """Where a container finds the host's coordinator.

    Capability check on the DAEMON (not the OS): OrbStack and Docker
    Desktop proxy host.docker.internal into the host network namespace
    — even services bound to 127.0.0.1 are reachable (proven by the
    connectivity matrix, 2026-11-06; the bus keeps its loopback bind
    and stays LAN-invisible). Raw linux docker usually lacks the alias
    — fall back to the bridge gateway there (requires the bus to bind
    it; see SUIJIN_BUS_BIND)."""
    rc, out = _docker("context", "show", timeout=10)
    ctx = (out or "").strip().lower()
    if rc == 0 and ("orbstack" in ctx or "desktop" in ctx):
        return "host.docker.internal"
    rc, out = _docker(
        "run", "--rm", "--entrypoint", "python3", image_tag(), "-c",
        "import socket;\n"
        "try:\n"
        "    socket.gethostbyname('host.docker.internal'); print('YES')\n"
        "except Exception:\n"
        "    print('NO')",
        timeout=60,
    )
    if rc == 0 and out.strip().endswith("YES"):
        return "host.docker.internal"
    rc, out = _docker("network", "inspect", "bridge", "--format", "{{(index .IPAM.Config 0).Gateway}}", timeout=15)
    if rc == 0 and re.match(r"\d+\.\d+\.\d+\.\d+", out.strip()):
        return out.strip()
    return "host.docker.internal"


def coordinator_addr_for_boxes(port: int) -> str:
    return f"{_host_gateway_addr()}:{port}"


# ── warm pool: pre-CREATED (sleeping) containers ────────────────


def pool_target() -> int:
    """The warm-pile size. DEFAULT ZERO (operator 2026-11-07: 'why is
    there fucking 4 pool agents running, I didn't ask for 4 idle') —
    idle boxes exist ONLY when summoned (sandbox summon N) or configured
    (sandbox_pool_size). Spawns create what they need on demand."""
    with contextlib.suppress(Exception):
        from suijin.server.platform.lib.config_loader import load_config

        cfg = load_config() or {}
        return max(0, int(cfg.get("sandbox_pool_size", cfg.get("sandbox", {}).get("pool_size", 0))))
    return 0


def pool_members() -> list[str]:
    rc, out = _docker("ps", "-a", "--filter", f"name={POOL_PREFIX}", "--format", "{{.Names}}", timeout=15)
    return out.split() if rc == 0 else []


def pool_refill(on_log=None, coordinator: str = "", engagement: str = "default") -> int:
    """Top the pile back up (called after every spawn — no daemon)."""
    created = 0
    need = pool_target() - len(pool_members())
    for i in range(max(0, need)):
        name = f"{POOL_PREFIX}-{int(time.time())}-{os.urandom(2).hex()}"
        if create_sandbox(name, coordinator or "127.0.0.1:1", "pooled", engagement):
            created += 1
    if created and on_log:
        on_log(f"  pool refilled: +{created} (target {pool_target()})")
    return created


def pool_refill_to(n: int, on_log=print, engagement: str = "default") -> int:
    """SUMMON idle boxes into the warm pile — no intent, no agent, just
    pre-created containers sleeping until the next engagement needs
    them (operator design: 'summoned and used in the next engagement
    if required')."""
    created, _ready = pool_summon(n, on_log=on_log, engagement=engagement)
    return created


def pool_summon(n: int, on_log=print, engagement: str = "default") -> tuple[int, list[dict]]:
    """Summon boxes and hand back ones READY to use (the Starting Box contract).

    The old summon only CREATEd containers, so a summoned box was never
    actually running and the UI polled forever. Now each pooled container is
    started as it is created, and the result reports every member's REAL
    engine state: a box is "running" only when docker says running.
    Returns (created, [{name, status, running}]).
    """
    n = max(0, min(32, int(n)))
    have = len(pool_members())
    created = 0
    for _ in range(n - have):
        name = f"{POOL_PREFIX}-{int(time.time())}-{os.urandom(2).hex()}"
        if create_sandbox(name, "127.0.0.1:1", "pooled", engagement, sleeping=True):
            rc, _out = _docker("start", name, timeout=60)
            if rc == 0:
                created += 1
    members = pool_members()
    states = [{"name": name, **sandbox_state(name)} for name in members]
    on_log(f"  ✓ warm pile: {have} → {len(members)} idle box(es) (target {n}), {created} started now")
    return created, states


def sandbox_state(name: str) -> dict:
    """One sandbox's REAL engine state: running only when docker says so."""
    rc, out = _docker("inspect", "-f", "{{.State.Running}}", name, timeout=15)
    running = rc == 0 and "true" in out.lower()
    return {"status": "running" if running else "stopped", "running": running}


def destroy_idle_boxes(on_log=print) -> int:
    """DESTROY idle boxes — the warm pile and any stopped sandbox, never
    a running agent box. The opposite of summon."""
    doomed = pool_members() + [b["name"] for b in sandbox_ls() if "up" not in b["status"].lower()]
    n = 0
    for name in doomed:
        if sandbox_stop(name):
            n += 1
    on_log(f"  ✓ destroyed {n} idle box(es) — running agents untouched")
    return n


def create_sandbox(name: str, coordinator: str, identity: str, engagement: str = "default", mission: str = "", sleeping: bool = False, box_id: str = "") -> bool:
    spec = sandbox_spec(name, coordinator, identity, engagement, mission=mission, box_id=box_id)
    if not image_exists():
        return False
    # --rm: the box DESTROYS ITSELF the moment its agent exits — engaged
    # boxes are temporary by contract (operator directive: destroyed on
    # stop, never kept/paused). Data survives: the engagement dir is
    # mounted on the host.
    argv = ["create", "--rm", "--name", name]
    for m in spec["mounts"]:
        argv += ["-v", m]
    for k, v in spec["env"].items():
        argv += ["-e", f"{k}={v}"]
    if sleeping:
        # A POOLED BOX MUST ACTUALLY HOLD (2026-12-16, the Starting Box timeout):
        # the image's entrypoint is the agent, which exits at once with no
        # coordinator to talk to — and --rm then deleted the "idle" box. A pool
        # member is a warm sleeping container, so its entrypoint is sleep.
        argv += ["--entrypoint", "sleep", spec["image"], "infinity"]
    else:
        argv += [spec["image"]] + spec["args"]
    rc, out = _docker(*argv, timeout=60)
    return rc == 0


def spawn_sandbox_agent(coordinator: str, identity: str, engagement: str = "default", on_log=print, mission: str = "", box_id: str = "") -> str | None:
    """One agent in a box, sub-second: pop a pooled (pre-created)
    container or create fresh, re-point it, start it. mission = the
    engagement title (title-following when the queue runs dry)."""
    name = f"{SBX_PREFIX}-{engagement}-{identity}"
    pooled = pool_members()
    if pooled:
        # take one, re-create under its real name with the real env
        _docker("rm", "-f", pooled[0], timeout=30)
    if not create_sandbox(name, coordinator, identity, engagement, mission=mission, box_id=box_id):
        on_log(f"  ✗ cannot create {name} (image missing? run: suijin box image build)")
        return None
    rc, out = _docker("start", name, timeout=60)
    if rc != 0:
        # THE FAILED START TAKES ITS CONTAINER WITH IT (field 2026-12-06,
        # review): --rm only fires on a STARTED container's exit, so a
        # failed start left the container behind — and the name poisoned:
        # every future spawn for this identity died on "name already in
        # use" until someone ran docker rm by hand. Same rule as the stop
        # sweep: an engagement never leaves a box behind.
        on_log(f"  ✗ start failed: {out[:150]} — removing the dead container")
        _docker("rm", "-f", name, timeout=30)
        return None
    # THE SPAWNED SWARM FILES UNDER ITS BOX (operator 2026-12-18: a made box shows in
    # the dropdown and gets its folder in the sidebar). The registry's members are
    # SESSION ids - file the engagement session there; a registry hiccup never fails
    # a live spawn.
    if box_id:
        with contextlib.suppress(Exception):
            from suijin.server.box import box_registry as _reg

            _reg.file_session(engagement, box_id)
    # refill lazily in the background — spawn stays sub-second
    threading.Thread(target=pool_refill, kwargs={"coordinator": coordinator}, daemon=True).start()
    return name


# ── verbs ───────────────────────────────────────────────────────


def sandbox_ls() -> list[dict]:
    rc, out = _docker(
        "ps", "-a", "--filter", f"name={SBX_PREFIX}",
        "--format", "{{.Names}}\t{{.Status}}\t{{.RunningFor}}", timeout=15,
    )
    rows = []
    if rc == 0:
        from suijin.server.web.box_status import classify

        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                rows.append(
                    {
                        "name": parts[0],
                        "status": parts[1],
                        "age": parts[2] if len(parts) > 2 else "",
                        # the owning swarm id as a FIELD (operator 2026-12-15):
                        # consumers filter on it instead of string-matching the name
                        "swarm": classify(parts[0])["swarm"],
                    }
                )
    return rows


def sandbox_logs(name: str, tail: int = 40) -> str:
    rc, out = _docker("logs", "--tail", str(tail), name, timeout=30)
    return out if rc == 0 else f"(no logs: {out[:120]})"


def sandbox_stop(name: str) -> bool:
    return _docker("rm", "-f", name, timeout=60)[0] == 0


def sandbox_start(name: str) -> tuple[bool, str]:
    """Start a STOPPED sandbox again (the inverse of a bare ``docker stop``).

    ``sandbox_stop`` deletes (it is ``rm -f``), so a restartable box is one
    that was stopped by the engine itself or by another tool; this verb is
    honest when there is nothing to start: an already-running box is a
    success, a missing one is a failure with the reason.

    A ``--rm`` sandbox keeps its container after a plain ``docker stop``
    only until it is started again; once started it is removed on exit, so
    restart is for inspecting/injecting into a stopped box, not for a
    long-lived one."""
    rc, out = _docker("inspect", "-f", "{{.State.Running}}", name, timeout=15)
    if rc != 0:
        return False, f"no such box: {name}"
    if "true" in out.lower():
        return True, "already running"
    rc, out = _docker("start", name, timeout=60)
    return rc == 0, out[-200:]


def sandbox_gc() -> dict:
    """Remove every sandbox (named + pool). Engagement data survives —
    it lives on the host by construction."""
    removed = []
    for name in pool_members() + [r["name"] for r in sandbox_ls()]:
        if sandbox_stop(name):
            removed.append(name)
    return {"removed": removed, "count": len(removed)}


def sandbox_shell(name: str) -> int:
    """Interactive shell — must inherit the terminal, so this one runs
    in the foreground on purpose (everything else never does)."""
    return subprocess.call([_engine_bin(), "exec", "-it", name, "bash"], stdin=None)
