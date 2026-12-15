"""The box lifecycle against the REAL engine (OrbStack / Docker).

Nothing here is mocked: the test uses the template image (skipping honestly when
it is not built), creates a sandbox from it, runs a command inside, stops it,
starts it again, and DELETES it in a finally so a failure never leaves a
container behind.

It is skipped with an honest reason when no engine is listening on this host
(the operator's rule: never auto-start an engine from a test read) and when the
`integration` marker is deselected (`-m "not integration"`).
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration


@pytest.fixture()
def sandbox(pinned):
    """A real `sleep infinity` container from the sandbox image; always deleted."""
    import os
    import time

    from suijin.server.box import hypervisor

    if not hypervisor.image_exists():
        pytest.skip("the sandbox template image is not built (suijin box image build)")
    name = f"suijin-sbx-lifecycle-{int(time.time())}-{os.urandom(2).hex()}"
    rc, out = hypervisor._docker(
        "run", "-d", "--name", name, "--entrypoint", "sleep", hypervisor.image_tag(), "infinity", timeout=120
    )
    assert rc == 0, out
    try:
        yield name
    finally:
        hypervisor._docker("rm", "-f", name, timeout=60)
        rc, listing = hypervisor._docker("ps", "-a", "--format", "{{.Names}}", timeout=15)
        assert name not in listing.split(), f"{name} survived its own deletion"


def test_create_run_stop_start_delete(sandbox):
    from suijin.server.box import hypervisor

    rows = {r["name"]: r for r in hypervisor.sandbox_ls()}
    assert sandbox in rows and "up" in rows[sandbox]["status"].lower()
    # the swarm field is the parsed owner segment of the name, never a guess
    assert rows[sandbox]["swarm"] == sandbox.split("suijin-sbx-", 1)[1].rsplit("-", 1)[0]

    rc, out = hypervisor._docker("exec", sandbox, "bash", "-lc", "echo alive; test -f /app/suijin/__init__.py && echo suijin-importable", timeout=60)
    assert rc == 0 and "alive" in out and "suijin-importable" in out, out

    assert hypervisor._docker("stop", sandbox, timeout=60)[0] == 0
    ok, note = hypervisor.sandbox_start(sandbox)
    assert ok, note
    assert hypervisor._docker("exec", sandbox, "true", timeout=30)[0] == 0
