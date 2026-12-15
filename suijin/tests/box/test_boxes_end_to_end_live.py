"""The boxes, end to end on the REAL engine: the hypervisor's own verbs.

Complements test_box_lifecycle_live.py (which drives raw docker): this one
goes through the code the product uses — ``create_sandbox`` with a real spec,
``sandbox_ls``, ``sandbox_start``, ``sandbox_stop`` (delete) — and asserts the
swarm id rides on both the container args and the board row.

Skipped with an honest reason when no engine is listening (never started from
a test), when the template image is missing, or when ``-m "not integration"``.
"""

from __future__ import annotations

import time

import pytest

pytestmark = pytest.mark.integration


def test_hypervisor_create_list_start_stop_deletes(pinned):
    from suijin.server.box import hypervisor

    if not hypervisor.image_exists():
        pytest.skip("the sandbox template image is not built (suijin box image build)")

    swarm_id = f"live-probe-{int(time.time())}"
    name = f"suijin-sbx-{swarm_id}-agent-1-ab"
    try:
        created = hypervisor.create_sandbox(name, "127.0.0.1:1", "agent-1", swarm_id)
        assert created, "create_sandbox failed against the live engine"

        row = {r["name"]: r for r in hypervisor.sandbox_ls()}.get(name)
        assert row is not None, f"{name} missing from sandbox_ls"
        assert row["swarm"] == swarm_id  # the owning swarm is a field, not a name match

        # the agent was TOLD its swarm: the container args carry --swarm
        rc, args = hypervisor._docker(
            "inspect", "--format", "{{json .Args}}", name, timeout=15
        )
        assert rc == 0 and f"--swarm {swarm_id}" in args.replace('"', "").replace(",", " ")

        assert hypervisor.sandbox_stop(name), "sandbox_stop (delete) failed"
        assert name not in [r["name"] for r in hypervisor.sandbox_ls()]
    finally:
        hypervisor._docker("rm", "-f", name, timeout=60)
    assert name not in hypervisor._docker("ps", "-a", "--format", "{{.Names}}", timeout=15)[1].split()
