"""suijin web — the web console (the ARTEX-feel surface).

One page, served by FastAPI, fed by the bus + the data layer. What the
terminal console does, in a browser: agent cards with badges, live
traffic, findings board, mesh chat, the engagement TUI stream — plus
the graph ARTEX users expect.

Architecture: binds 127.0.0.1, loopback-only; every request is gated by
the HOST ALLOWLIST below (the one origin control — rule 4, one opinion
per mechanism). The page is the vendored console-ui build.

  suijin web              → http://localhost:8790
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Body, FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse

app = FastAPI(title="suijin web console")


@app.on_event("shutdown")
def _mark_live_chat_turns_dead() -> None:
    """NO SILENT DEATHS (field 2026-12-08): a web restart used to kill running chat
    turns mid-stream with no record — the operator saw the assistant announce work
    and then nothing, ever. On shutdown every live turn gets an error record so the
    console says what happened: the console restarted under it."""
    with contextlib.suppress(Exception):
        from suijin.server.web import console_api as _console

        for session in list(_console._chat_running):
            with contextlib.suppress(Exception):
                _console.record_error_note(session, "the console restarted while this turn ran — send it again")


# ── THE ORIGIN CONTROL: host allowlist (field 2026-12-07, review) ───────────────────────
# ONE check, every request and every websocket, HTTP and WS alike. History:
# the 2026-12-06 guard compared Origin vs Host, which (a) an Origin of
# "null" bypasses (empty netloc passes `if netloc and ...`), (b) does
# nothing against DNS rebinding — a rebinding page IS same-origin from the
# browser's view, so its requests carry no useful Origin at all, and (c)
# existed in three diverging copies. The control that actually holds is
# the HOST header: this console serves loopback only, so a Host that is
# not this machine's loopback forms is not a client of ours — a rebinding
# page's Host is the attacker's domain and is refused before any handler
# runs. Port-agnostic on purpose: the port varies (--port), the host
# cannot. Non-HTTP hosts (e.g. a unix socket client) still pass through
# the explicit loopback names below.
_ALLOWED_HOST_SUFFIXES = ("127.0.0.1", "localhost", "[::1]", "::1")


def _host_allowed(host: str | None) -> bool:
    if not host:
        return True  # HTTP/1.0 and some tooling send no Host — loopback bind is the gate
    host = host.strip().lower()
    if host.startswith("["):  # ipv6 literal form [::1]:8790
        host = host[1:].split("]", 1)[0]
    elif ":" in host and host.count(":") == 1:
        host = host.rsplit(":", 1)[0]  # host:port
    return host in _ALLOWED_HOST_SUFFIXES


@app.middleware("http")
async def _host_allowlist_guard(request, call_next):
    if not _host_allowed(request.headers.get("host")):
        return JSONResponse({"error": "refused: Host is not this console's loopback origin"}, status_code=403)
    response = await call_next(request)
    # NO-CACHE FOR THE WHOLE SITE (operator 2026-12-19): every response says
    # revalidate, so a rebuild (stable filenames) is on screen after one plain
    # reload - the browser never trusts a stale copy of anything again.
    response.headers.setdefault("Cache-Control", "no-cache")
    return response


def _ws_origin_ok(websocket: "WebSocket") -> bool:
    """The WS twin of the allowlist — browsers ALWAYS send Origin on a
    handshake: same-origin matches our allowed hosts and passes; a
    cross-site page does not and is refused before accept."""
    origin = websocket.headers.get("origin")
    if origin:
        netloc = urlparse(origin).netloc
        if netloc and not _host_allowed(netloc):
            return False
    return _host_allowed(websocket.headers.get("host"))

# the console UI: the vendored build (server/web/console-ui/dist). The old
# embedded page stays as fallback when the UI hasn't been built yet.
from suijin.server.web.console_api import router as _console_router
from suijin.server.web.data_api import router as _data_router
from suijin.server.web.ops_api import router as _ops_router

# Every API router is included BEFORE the SPA catch-all below: a route declared after it never
# matches (the catch-all answers any path first), which is how /api/state and /api/swarms were
# dead for weeks — they answered the catch-all's 404.
app.include_router(_console_router)

@app.post("/api/devconsole")
def _dev_console_route(body: dict = Body(default={})):
    """THE DEV CONSOLE ENDPOINT (operator 2026-12-09, dev-only): direct backend
    commands from the hidden overlay. No AI, no cost — the machinery itself."""
    cmd = str((body or {}).get("command") or "")
    from suijin.server.web.console_api import devconsole_command

    return {"result": devconsole_command(cmd)}
app.include_router(_ops_router)
app.include_router(_data_router)

_UI_DIST = Path(__file__).resolve().parents[3] / "server" / "web" / "console-ui" / "dist"

from suijin.server.web.console_page import CONSOLE_HTML as _PAGE_HTML
from suijin.server.platform.lib.swallow import best_effort

PAGE = None  # marker; index() serves the built UI (fallback: _PAGE_HTML)


_state_cache: dict = {"at": 0.0, "value": None}
_STATE_TTL_S = 10.0


@app.get("/api/state")
def state():
    """One pull: the whole board (the data layer's ``all``). It shells out to docker, so it is
    served from a short cache — the fallback page polls it."""
    now = time.time()
    if _state_cache["value"] is None or now - _state_cache["at"] > _STATE_TTL_S:
        from suijin.server.data import query

        _state_cache.update(value=query("all"), at=now)
    return JSONResponse(_state_cache["value"])


@app.get("/api/ops/bus/stats")
def bus_stats():
    """The broker's real counters (published / delivered / dropped /
    connected clients) — swarm observability without inventing numbers."""
    from suijin.server.mesh.bus import discover_bus, fetch_broker_stats

    addr = discover_bus()
    if not addr:
        return JSONResponse({"error": "bus not running"}, status_code=503)
    stats = fetch_broker_stats(addr[0], addr[1])
    if stats is None:
        return JSONResponse({"error": "bus not answering"}, status_code=503)
    return JSONResponse({"bus": f"{addr[0]}:{addr[1]}", **stats})


@app.get("/api/swarms")
def swarms():
    # SYNC ON PURPOSE (field 2026-12-06): this opens sqlite on the coordinator-contended
    # swarm.db — as an async def it ran on the event loop and froze every concurrent
    # request and both WS pumps for up to the connection timeout. FastAPI runs sync
    # routes on the threadpool instead.
    from suijin.server.data import query

    return JSONResponse(query("swarms"))


#: (caching is one middleware's opinion — see _host_allowlist_guard)


@app.get("/")
async def index():
    idx = _UI_DIST / "index.html"
    if idx.exists():
        return HTMLResponse(idx.read_text())
    return HTMLResponse(_PAGE_HTML)


@app.get("/{spa_path:path}")
async def spa(spa_path: str):
    """SPA catch-all — client routes (/chats, /settings…) serve the shell."""
    if spa_path.startswith("api/") or spa_path.startswith("ws"):
        return JSONResponse({"error": "not found"}, status_code=404)
    # TRAVERSAL GUARD (field 2026-12-06): uvicorn percent-decodes the path before routing,
    # so `GET /..%2f..%2fetc%2fpasswd` landed here with `..` segments and the raw join
    # resolved them — arbitrary file read off an unauthenticated port. The candidate must
    # resolve INSIDE the dist tree or it does not exist.
    try:
        candidate = (_UI_DIST / spa_path).resolve()
        candidate.relative_to(_UI_DIST.resolve())
    except (ValueError, OSError):
        return JSONResponse({"error": "not found"}, status_code=404)
    if candidate.is_file():
        from fastapi.responses import FileResponse

        return FileResponse(candidate)
    idx = _UI_DIST / "index.html"
    if idx.exists():
        return HTMLResponse(idx.read_text())
    return HTMLResponse(_PAGE_HTML)

# ── state: bus listener feeds a broadcast list ───────────────────

_listeners: list = []
_lock = threading.Lock()


def _stats_publisher():
    """System stats → /system/stats every 5s (the web console's system
    pane renders cpu/memory/disk without pulling)."""
    # FIELD 2026-12-06 (review): the suppress wrapped the whole loop — one
    # transient failure killed the pane's feed for the life of the process.
    # Suppress is per-iteration now.
    from suijin.server.mesh.bus import BusClient, discover_bus

    while True:
        try:
            addr = discover_bus()
            if addr:
                from suijin.server.tools.lib.system_stats import collect

                d = collect(interval=0.5)
                bc = BusClient()
                if bc.connect(addr[0], addr[1], "web-stats"):
                    bc.publish("/system/stats", d)
                    bc.close()
        except Exception:  # noqa: BLE001 — one bad cycle never kills the pane
            pass
        time.sleep(5)


def _bus_listener():
    """Subscribe to everything; forward to WS listeners."""
    # FIELD 2026-12-06 (review): the suppress used to wrap the WHOLE while
    # True — one transient bus exception (a broker restart, a socket reset)
    # killed this thread silently and the console live feed never recovered
    # until a server restart. The suppress is per-iteration now: a bad
    # cycle logs nothing and retries; the loop survives everything.
    from suijin.server.mesh.bus import BusClient, discover_bus

    while True:
        try:
            addr = discover_bus()
            if not addr:
                time.sleep(2)
                continue
            bc = BusClient()
            if not bc.connect(addr[0], addr[1], "web-console"):
                time.sleep(2)
                continue
            bc.subscribe("/engagement/**")  # events, findings, usage, ledger, dead
            bc.subscribe("/swarm/**")       # heartbeats, control
            bc.subscribe("/mesh/**")
            bc.subscribe("/system/**")        # chat
            while True:
                try:
                    for msg in bc.drain(50):
                        with _lock:
                            dead = []
                            for i, (ws, q) in enumerate(_listeners):
                                try:
                                    q.append(msg)
                                    # BOUNDED FAN-OUT (field 2026-12-06): a stalled tab used to
                                    # grow its queue without limit — the /ws twin of the 200-cap
                                    # the data stream already has. Oldest dropped past the cap.
                                    while len(q) > 200:
                                        q.pop(0)
                                except Exception:
                                    dead.append(i)
                            for i in reversed(dead):
                                _listeners.pop(i)
                    time.sleep(0.2)
                except Exception:  # noqa: BLE001 — one bad cycle never kills the feed
                    time.sleep(1)
        except Exception:  # noqa: BLE001 — reconnect on the next cycle
            time.sleep(2)


threading.Thread(target=_bus_listener, daemon=True, name="web-bus").start()
threading.Thread(target=_stats_publisher, daemon=True, name="web-stats").start()


def _parent_pid(pid: int) -> int:
    import subprocess

    with contextlib.suppress(Exception):
        out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
        return int(out) if out else -1
    return -1


def _cleanup_orphan_agents():
    """At web boot, sweep what a crash left behind (operator ruling 2026-11-17: no orphans).

    An orphan is a tracked agent that is still alive, has been re-parented to launchd (its parent
    died) AND has no coordinator to answer to any more. Agents whose coordinator is still up are
    not orphans: they keep working and this console simply picks them up again. Until 2026-11-27
    this function imported a name that did not exist inside a suppress, so it never ran."""
    import signal

    with best_effort('server.py:292 os.kill(pid, 0)'):
        from suijin.server.mesh.bus import discover_bus
        from suijin.server.web.console_api import _ws

        time.sleep(3)                       # let the bus settle before judging it
        p = _ws() / "swarm" / "console-agents.pids"
        if not p.exists():
            return
        pids = [int(x) for x in p.read_text().split() if x.strip().isdigit()]
        coordinator_up = bool(discover_bus(verify=True))
        alive, killed = [], 0
        for pid in pids:
            try:
                os.kill(pid, 0)
            except OSError:
                continue                    # already gone
            if not coordinator_up and _parent_pid(pid) == 1:
                with best_effort('server.py:309 os.kill(pid, signal.SIGKILL)'):
                    os.kill(pid, signal.SIGKILL)
                    killed += 1
            else:
                alive.append(pid)
        p.write_text(" ".join(str(x) for x in alive))
        if killed:
            print(f"  [console] swept {killed} orphaned agent(s) left by a crash")


def _resume_structured():
    """Re-arm structured-mode watchdogs after a server restart."""
    time.sleep(6)
    with contextlib.suppress(Exception):
        from suijin.server.swarm.structured import resume_watchdogs

        resume_watchdogs()


threading.Thread(target=_resume_structured, daemon=True, name="web-structured").start()
threading.Thread(target=_cleanup_orphan_agents, daemon=True, name="web-orphan-cleanup").start()


@app.post("/api/say")
async def say(body: dict):
    """Mesh speech from the web console — same delivery as the terminal:
    gc.log + the bus /cmd/steer."""
    msg = str(body.get("msg") or "").strip()
    if not msg:
        return JSONResponse({"ok": False, "error": "msg required"})
    delivered = False
    with best_effort('server.py:340 f.write(f"{_t.strftime(\'%m-%d %H:%M:%S\')}|{os.getpid()}|oper'):
        import time as _t

        from suijin.server.agent.lib.mesh import mesh_dir

        d = mesh_dir()
        d.mkdir(parents=True, exist_ok=True)
        with (d / "gc.log").open("a") as f:
            f.write(f"{_t.strftime('%m-%d %H:%M:%S')}|{os.getpid()}|operator|{msg[:400]}\n")
        delivered = True
    steered = False
    with contextlib.suppress(Exception):
        from suijin.server.mesh.bus import BusClient, discover_bus

        addr = discover_bus()
        if addr:
            bc = BusClient()
            if bc.connect(addr[0], addr[1], "web-say"):
                bc.publish("/cmd/steer", {"message": msg[:500]})
                bc.close()
                steered = True
    return JSONResponse({"ok": True, "mesh": delivered, "swarm": steered})


@app.post("/api/ingest")
async def start_ingest():
    """Start the ingest proxy from the web console (background thread)."""
    import threading

    from suijin.server.tools.lib.ingest import run_ingest

    threading.Thread(target=run_ingest, kwargs={"port": 8080}, daemon=True).start()
    return JSONResponse({"ok": True, "port": 8080, "hint": "browser proxy → localhost:8080"})


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    # THE ONE ORIGIN CONTROL (field 2026-12-07): the host allowlist above,
    # WS twin. WebSockets are not gated by CORS — without this any page the
    # operator browses could open the socket and read the whole engagement
    # feed. A browser ALWAYS sends Origin on a handshake; a DNS-rebinding
    # page's Host fails the allowlist even when it sends no Origin.
    if not _ws_origin_ok(websocket):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    q: list = []
    with _lock:
        _listeners.append((websocket, q))
    try:
        while True:
            while q:
                msg = q.pop(0)
                await websocket.send_text(json.dumps({
                    "topic": msg.get("topic", ""),
                    "payload": msg.get("payload", {}),
                }))
            import asyncio

            await asyncio.sleep(0.2)
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        with _lock, best_effort('server.py:403 _listeners.remove((websocket, q))'):
            _listeners.remove((websocket, q))


def run_web(port: int = 8790) -> int:
    from suijin.server.platform.lib.memory_guard import start_guard as _memory_guard

    # monitor-only: an over-limit console is logged loudly, never killed mid-window
    _memory_guard("web", enforce=False)
    import uvicorn

    print(f"  suijin web console → http://localhost:{port}")
    print("  Ctrl+C to stop")
    with contextlib.suppress(KeyboardInterrupt):
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    return 0
