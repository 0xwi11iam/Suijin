"""Shared fixtures for the box tests that talk to the REAL engine.

The engine is addressed WITHOUT waking it (operator rule: a read never starts
OrbStack). The suite sandboxes HOME, which hides the machine's docker context,
so when the socket probe cannot see an engine the REAL home's contexts are
tried read-only; only a live socket that also answers `docker ps` counts.
"""

from __future__ import annotations

import os
import pwd
from pathlib import Path

import pytest


def live_engine_socket() -> str:
    """The running engine's socket, or '' (nothing is started to find out)."""
    import json
    import shutil
    import subprocess

    from suijin.server.box import hypervisor

    if hypervisor.engine_socket():
        return hypervisor.docker_endpoint()
    cli = shutil.which("docker")
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)  # the passwd entry, not the sandboxed $HOME
    for meta in sorted((real_home / ".docker" / "contexts" / "meta").glob("*/meta.json")):
        try:
            host = json.loads(meta.read_text())["Endpoints"]["docker"]["Host"]
        except (OSError, ValueError, KeyError):
            continue
        if not host.startswith("unix://") or not cli or not hypervisor._live_unix_socket(host[len("unix://") :]):
            continue
        try:
            up = (
                subprocess.run(
                    [cli, "--host", host, "ps"], capture_output=True, timeout=10, stdin=subprocess.DEVNULL
                ).returncode
                == 0
            )
        except (OSError, subprocess.TimeoutExpired):
            up = False
        if up:
            return host[len("unix://") :]
    return ""


@pytest.fixture(scope="module")
def engine() -> str:
    sock = live_engine_socket()
    if not sock:
        pytest.skip("no container engine is running on this host (start OrbStack or Docker to run this)")
    return sock


@pytest.fixture()
def pinned(engine):
    """Address the engine by socket: the sandboxed HOME hides the machine's
    docker context from the box layer's own commands."""
    monkey = pytest.MonkeyPatch()
    monkey.setenv("DOCKER_HOST", f"unix://{engine}")
    monkey.setattr("suijin.server.box.hypervisor.engine_socket", lambda: engine)
    yield engine
    monkey.undo()
