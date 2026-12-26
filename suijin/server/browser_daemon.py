"""browser daemon — ONE chromium, N agent contexts, over TCP.

Why: 15 agents each launching a browser = 15 × ~400MB = dead laptop.
One chromium (~400MB) + N contexts (~30MB each) = fits, and everyone
shares the same engine.

Protocol: JSON lines over TCP on 127.0.0.1 (loopback only — boxes
reach it via host.docker.internal like the bus). Each request:
  {"agent": "<identity>", "op": "goto"|"eval"|"requests"|"cookies"
              |"storage_state", "url": ..., "js": ..., "session": ...}
  → one JSON-line reply.

Contexts: one browser CONTEXT per agent identity (isolated cookies),
LRU-evicted past browser.max_contexts (default 8). A context is born
with the operator's saved session for its target when one exists
(suijin auth sessions — the cookie jar follows the agent).

Engine: patchright → playwright (capability check), chrome channel →
bundled chromium (the auth ladder, reused).

Start:  suijin browser daemon        (background, port file written)
Stop:   suijin browser daemon stop
Status: suijin browser daemon status
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path
from suijin.server.platform.lib.swallow import best_effort

PORT_FILE_NAME = "browser-daemon.port"

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent


def port_file() -> Path:
    from suijin.server.platform.lib.workspace import WORKSPACE_DIR

    d = Path(WORKSPACE_DIR)
    d.mkdir(parents=True, exist_ok=True)
    return d / PORT_FILE_NAME


def read_port() -> int | None:
    with contextlib.suppress(Exception):
        return int(port_file().read_text().strip())
    return None


def _max_contexts() -> int:
    with contextlib.suppress(Exception):
        from suijin.server.platform.lib.config_loader import load_config

        return max(1, int((load_config() or {}).get("browser", {}).get("max_contexts", 8)))
    return 8


class BrowserCore:
    """ONE worker thread owns ALL playwright usage (sync objects are
    single-thread — the field crash: contexts created in client threads
    died with TargetClosedError). Clients submit closures via queue;
    results come back through a condition variable."""

    def __init__(self):
        self._queue: "queue.Queue" = queue.Queue()
        self._results: "OrderedDict[int, dict]" = OrderedDict()
        self._cv = threading.Condition()
        self._seq = 0
        self.engine = "starting"
        self._contexts: "OrderedDict[str, object]" = OrderedDict()
        self._net: "OrderedDict[str, list]" = OrderedDict()
        self._browser = None
        self._pw = None
        threading.Thread(target=self._loop, daemon=True, name="browser-core").start()

    # LEAK CAPS (field 2026-12-06, review — the 22GB class): a long-lived
    # daemon used to grow two structures forever — _net[key] appended every
    # browser request with no trim, and _results kept every timed-out op's
    # result (the worker stores it after the client gave up; nobody popped).
    _NET_CAP = 2000
    _RESULTS_CAP = 256

    def _loop(self):
        from suijin.server import browser_service

        try:
            sync_playwright, stack = browser_service._stealth()
        except Exception:  # noqa: BLE001
            stack = "none"
        if stack == "none":
            # fail LOUD and idle forever instead of NameError-ing this
            # thread into silence — clients then get a clean "no browser
            # stack" error instead of a 70s timeout each
            self.engine = "unavailable (no patchright/playwright)"
            print(f"[browser-daemon] {self.engine}", flush=True)
            while True:
                seq, _fn = self._queue.get()
                with self._cv:
                    self._results[seq] = {"ok": False, "error": "browser stack not installed (patchright or playwright required)"}
                    self._results_cap()
                    self._cv.notify_all()
        self._pw = sync_playwright().start()
        # HEADLESS always (operator 2026-12-15): the daemon is agent browsing,
        # never a visible window. The engine ladder is the browser service's.
        try:
            self._browser = self._pw.chromium.launch(channel="chrome", headless=True, args=list(browser_service._LAUNCH_ARGS))
            self.engine = f"chrome via {stack}"
        except Exception:  # noqa: BLE001 — no real chrome on this host
            self._browser = self._pw.chromium.launch(headless=True, args=list(browser_service._LAUNCH_ARGS))
            self.engine = f"chromium via {stack}"
        print(f"[browser-daemon] engine ready: {self.engine}", flush=True)
        while True:
            seq, fn = self._queue.get()
            try:
                out = {"ok": True, "result": fn()}
            except Exception as e:  # noqa: BLE001
                out = {"ok": False, "error": f"{e.__class__.__name__}: {str(e)[:200]}"}
            with self._cv:
                self._results[seq] = out
                self._results_cap()
                self._cv.notify_all()

    def _results_cap(self) -> None:
        """Called with _cv held: forget the OLDEST results past the cap.
        Entries belong to ops whose client already timed out — nobody is
        coming to pop them."""
        while len(self._results) > self._RESULTS_CAP:
            self._results.popitem(last=False)

    def submit(self, fn, timeout: float = 60) -> dict:
        with self._cv:
            self._seq += 1
            seq = self._seq
        self._queue.put((seq, fn))
        deadline = time.time() + timeout
        with self._cv:
            while seq not in self._results and time.time() < deadline:
                self._cv.wait(0.3)
        return self._results.pop(seq, {"ok": False, "error": "browser op timed out"})

    def _context_for(self, agent: str, session: str = ""):
        key = f"{agent}@{session or 'default'}"
        if key in self._contexts:
            self._contexts.move_to_end(key)
            return self._contexts[key]
        while len(self._contexts) >= _max_contexts():
            old_key, old_ctx = next(iter(self._contexts.items()))
            with contextlib.suppress(Exception):
                old_ctx.close()
            self._contexts.pop(old_key, None)
            self._net.pop(old_key, None)
        kwargs = {"viewport": {"width": 1280, "height": 800}}
        ctx = self._browser.new_context(**kwargs)
        # THE SHARED JAR, read per context (never cached): a capture saved a
        # moment ago authenticates the NEXT context with no restart. The old
        # path here (<home>/.suijin/config/sessions/) was a folder nothing
        # writes — every daemon context was born signed out.
        with contextlib.suppress(Exception):
            from suijin.server import browser_service

            jar = (browser_service.load_jar_for(session or "default").get("cookies")) or []
            if jar:
                ctx.add_cookies(jar)
        self._contexts[key] = ctx
        self._net[key] = []
        page = ctx.new_page()
        page.on("request", lambda r: self._net_log(key, r))
        return ctx

    def _net_log(self, key: str, r) -> None:
        """One browser request into the context's traffic log. The list is
        CAPPED — an agent context living for hours used to append every
        request forever (the leak class). The `requests` op reads the last
        50, so keeping the most recent window is the whole contract."""
        lst = self._net.get(key)
        if lst is None:
            return
        lst.append({"url": r.url, "method": r.method, "ts": time.time()})
        if len(lst) > self._NET_CAP:
            del lst[: len(lst) - self._NET_CAP]

    def handle(self, req: dict) -> dict:
        agent = str(req.get("agent") or "anon")[:40]
        op = str(req.get("op") or "")
        session = str(req.get("session") or "")
        key = f"{agent}@{session or 'default'}"

        def work():
            ctx = self._context_for(agent, session)
            pages = ctx.pages
            page = pages[0] if pages else ctx.new_page()
            if op == "goto":
                page.goto(str(req.get("url") or ""), timeout=25000)
                return {"url": page.url, "title": page.title()}
            if op == "eval":
                return {"result": str(page.evaluate(str(req.get("js") or "1")))[:1500]}
            if op == "requests":
                return {"requests": self._net.get(key, [])[-50:]}
            if op == "cookies":
                return {"cookies": [{"name": c["name"], "domain": c.get("domain", "")}
                                    for c in ctx.cookies()][:60]}
            if op == "storage_state":
                st = ctx.storage_state()
                return {"n_cookies": len(st.get("cookies", []))}
            return {}

        if op == "ping":
            return {"ok": True}
        if op == "info":
            return {"ok": True, "engine": self.engine, "contexts": len(self._contexts),
                    "max": _max_contexts()}
        if not op:
            return {"ok": False, "error": "op required"}
        out = self.submit(work, timeout=70)
        return out


def serve(host: str = "127.0.0.1", poll: float = 0.05) -> None:
    import socket

    core = BrowserCore()
    srv = socket.socket(socket.AF_INET)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, 0))
    port = srv.getsockname()[1]
    port_file().write_text(str(port))
    srv.listen(8)
    print(f"browser daemon on 127.0.0.1:{port} (port file: {port_file()})", flush=True)
    stop = {"flag": False}

    def _sig(_s, _f):
        stop["flag"] = True
        with best_effort('browser_daemon.py:243 port_file().unlink()'):
            port_file().unlink()

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)

    srv.settimeout(0.25)
    workers: list[threading.Thread] = []

    def _serve_client(conn):
        try:
            buf = b""
            conn.settimeout(60)
            # TOKEN GATE (field 2026-12-07, opt-in like the bus): when
            # SUIJIN_BROWSER_TOKEN is set, the FIRST line must be an auth
            # request carrying it; anything else from an unauthenticated
            # socket is dropped without an answer.
            required = os.environ.get("SUIJIN_BROWSER_TOKEN", "").strip()
            if required:
                chunk = conn.recv(4096)
                ok = False
                with contextlib.suppress(Exception):
                    first = json.loads(chunk.decode(errors="replace"))
                    ok = isinstance(first, dict) and first.get("op") == "auth" and str(first.get("token") or "") == required
                if not ok:
                    conn.sendall((json.dumps({"ok": False, "error": "auth required"}) + "\n").encode())
                    conn.close()
                    return
                conn.sendall((json.dumps({"ok": True, "authed": True}) + "\n").encode())
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buf += chunk
                if b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    req = json.loads(line.decode(errors="replace"))
                    try:
                        resp = core.handle(req)
                    except Exception as e:  # noqa: BLE001 — one bad op never kills the daemon
                        resp = {"ok": False, "error": f"{e.__class__.__name__}: {str(e)[:200]}"}
                    conn.sendall((json.dumps(resp) + "\n").encode())
        except Exception:  # noqa: BLE001 — client hangup etc.
            pass
        finally:
            with contextlib.suppress(Exception):
                conn.close()

    while not stop["flag"]:
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        t = threading.Thread(target=_serve_client, args=(conn,), daemon=True)
        t.start()
        workers.append(t)
    with best_effort('browser_daemon.py:301 port_file().unlink(missing_ok=True)'):
        port_file().unlink(missing_ok=True)


# ── process management (start/stop/status from the CLI) ─────────


def daemon_process() -> subprocess.Popen | None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    p = subprocess.Popen(
        [sys.executable, "-c",
         "from suijin.server.browser_daemon import serve; serve()"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL, start_new_session=True, env=env,
    )
    return p


def ensure_daemon(wait: float = 15.0) -> int | None:
    port = read_port()
    if port and _alive(port):
        return port
    port_file().unlink(missing_ok=True)
    daemon_process()
    deadline = time.time() + wait
    while time.time() < deadline:
        port = read_port()
        if port and _alive(port):
            return port
        time.sleep(0.3)
    return None


def _alive(port: int) -> bool:
    import socket

    with contextlib.suppress(Exception):
        s = socket.create_connection(("127.0.0.1", port), timeout=3)
        s.sendall((json.dumps({"op": "ping"}) + "\n").encode())
        s.settimeout(30)
        data = s.recv(4096)
        s.close()
        return b'"ok"' in data
    return False


def stop_daemon() -> bool:
    port = read_port()
    if not port:
        return True
    # KILL ONLY SUijin's OWN DAEMON (field 2026-12-06, review): pgrep -f
    # matched ANY process whose command line contained the module name —
    # an editor with the file open, another user's process on a shared
    # box — and SIGKILL'd after the grace period. Each pid is verified to
    # be a python process running this daemon's module before signalling.
    pids = subprocess.run(["pgrep", "-f", "browser_daemon"], capture_output=True, text=True).stdout.split()
    mine = [int(p) for p in pids if _pid_is_browser_daemon(int(p))]
    for pid in mine:
        with best_effort('browser_daemon.py:360 os.kill(pid, signal.SIGTERM)'):
            os.kill(pid, signal.SIGTERM)
    deadline = time.time() + 8
    while time.time() < deadline:
        if not read_port():
            return True
        time.sleep(0.3)
    for pid in mine:
        with best_effort('browser_daemon.py:368 os.kill(pid, signal.SIGKILL)'):
            os.kill(pid, signal.SIGKILL)
    with best_effort('browser_daemon.py:370 port_file().unlink(missing_ok=True)'):
        port_file().unlink(missing_ok=True)
    return True


def _pid_is_browser_daemon(pid: int) -> bool:
    """True when the pid's command line really is this daemon's serve loop."""
    with contextlib.suppress(Exception):
        out = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            capture_output=True, text=True, timeout=3, check=False,
        ).stdout
        return "suijin.server.browser_daemon import serve" in out or (
            "suijin.server.browser_daemon" in out and "serve" in out
        )
    return False


class BrowserClient:
    """Thin client — what dispatch tools call."""

    def __init__(self, timeout: float = 60):
        self.timeout = timeout

    def call(self, req: dict) -> dict:
        import socket

        port = ensure_daemon()
        if not port:
            return {"ok": False, "error": "browser daemon did not start"}
        s = socket.create_connection(("127.0.0.1", port), timeout=self.timeout)
        # TOKEN GATE twin: authenticate first when the env demands it
        required = os.environ.get("SUIJIN_BROWSER_TOKEN", "").strip()
        if required:
            s.sendall((json.dumps({"op": "auth", "token": required}) + "\n").encode())
            ack = s.recv(256)
            if b'"authed": true' not in ack and b'"authed":true' not in ack:
                s.close()
                return {"ok": False, "error": "browser daemon rejected the token"}
        s.sendall((json.dumps(req) + "\n").encode())
        s.settimeout(self.timeout)
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        s.close()
        with contextlib.suppress(Exception):
            return json.loads(buf.decode(errors="replace"))
        return {"ok": False, "error": "bad daemon response"}
