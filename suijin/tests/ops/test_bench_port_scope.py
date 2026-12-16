"""The bench never kills a process it did not start (order-dependent lab failure, 2026-12-16).

Bisected from the full suite: test_bench.py before test_northbridge.py failed 45 lab
tests with ConnectionRefused. _boot_lab did `lsof -ti :PORT` and killed EVERY squatter -
on a shared machine that is any unrelated process on that port (a real production
hazard), and in the suite it was the lab servers the lab tests had just started.
The bench may only stop a process it started or one it can PROVE is a stale lab
(same lab root, recorded in the supervisor's own pid file); anything else is
reported honestly and left alone.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time

from suijin.server.ops.lib import bench


def _listener_on_free_port() -> tuple[socket.socket, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    return sock, sock.getsockname()[1]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def test_boot_lab_never_kills_an_unrelated_port_squatter(tmp_path, monkeypatch):
    """A listener that is NOT a lab process survives the boot attempt, and the
    bench says honestly that the port is taken instead of killing it."""
    sock, port = _listener_on_free_port()
    try:
        monkeypatch.setattr(bench, "LAB_PORTS", {"northbridge": port})
        app = tmp_path / "lab" / "northbridge" / "app.py"
        app.parent.mkdir(parents=True)
        app.write_text("raise SystemExit(1)\n")
        monkeypatch.setattr(bench, "_lab_app_path", lambda lab: app, raising=False)
        proc, err = bench._boot_lab("northbridge", port)
        assert proc is None
        assert "in use" in err.lower() or "taken" in err.lower(), f"the bench must say the port is busy, got: {err!r}"
        # the unrelated listener is untouched
        sock.settimeout(1)
        probe = socket.create_connection(("127.0.0.1", port), timeout=1)
        probe.close()
    finally:
        sock.close()


def test_boot_lab_stops_a_proven_stale_lab_instance(tmp_path, monkeypatch):
    """A process the supervisor's OWN pid file records for this lab root is a
    stale lab instance: boot may stop it (and must, or it serves stale code)."""
    sock, port = _listener_on_free_port()
    sock.close()  # free the port; we only need a real pid to prove
    stale = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        root = tmp_path / "nb-root"
        root.mkdir()
        (root / "supervisor.json").write_text('{"edge": ' + str(stale.pid) + "}")
        monkeypatch.setenv("NB_ROOT", str(root))
        monkeypatch.setattr(bench, "LAB_PORTS", {"northbridge": port})
        app = tmp_path / "lab" / "northbridge" / "app.py"
        app.parent.mkdir(parents=True)
        app.write_text("raise SystemExit(1)\n")
        monkeypatch.setattr(bench, "_lab_app_path", lambda lab: app, raising=False)
        proc, err = bench._boot_lab("northbridge", port)
        assert proc is None  # the fake app exits at once
        deadline = time.time() + 5
        # poll() reaps: a SIGTERMed child is a ZOMBIE and os.kill(pid, 0) would
        # still call a zombie alive - the test must ask the parent, not the pid
        while time.time() < deadline and stale.poll() is None:
            time.sleep(0.05)
        assert stale.poll() is not None, f"a stale lab instance from this lab root must be stopped before boot (boot said: {err!r})"
    finally:
        if stale.poll() is None:
            stale.kill()
        stale.wait()


def test_run_bench_restores_the_lab_port_base(monkeypatch, tmp_path):
    """The bench must not leave NB_PORT_BASE set: the lab package resolves ports
    at call time from it, so a leftover 6100 re-points every LATER lab boot while
    the tests' import-time EDGE constant still targets the default port - the
    order-dependent ConnectionRefused (test_bench before test_northbridge)."""
    from suijin.lab.northbridge import supervisor as sup
    from suijin.modules.platform.lib import workspace as ws

    monkeypatch.setattr(ws, "WORKSPACE_DIR", tmp_path)
    monkeypatch.delenv("NB_PORT_BASE", raising=False)
    monkeypatch.setattr(sup, "up", lambda reset=True, timeout_s=30.0: {})
    monkeypatch.setattr(sup, "down", lambda: None)
    bench.run_bench("northbridge", mock=True)
    assert "NB_PORT_BASE" not in os.environ, "the bench leaked its port base into the process env"
