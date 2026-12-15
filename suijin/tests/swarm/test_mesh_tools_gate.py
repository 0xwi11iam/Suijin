"""The live mesh tool path (MESH-CHATS-FULL-PLAN P2/P3 wired): `mesh_send` is
gated by role (a worker never leaves its swarm, the target channel is
leader-only), mentions expand at publish, and a mention queues one wake.
"""

from __future__ import annotations

import pytest

from suijin.server.swarm import audit, mesh_channels, mesh_mentions, registry, worker_loop
from suijin.server.tools.lib import dispatch


@pytest.fixture()
def swarm(tmp_path, monkeypatch):
    monkeypatch.setenv(mesh_channels.ROOT_ENV, str(tmp_path / "mesh"))
    monkeypatch.setenv(registry._ROOT_ENV, str(tmp_path / "Targets"))
    definition = registry.create("example-test", "the gate swarm", host_n=2, boxed_n=0)
    folder = registry.find_folder(definition["id"])
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(dispatch, "_mesh_publish", lambda topic, payload: sent.append((topic, payload)) or True)
    return {"id": definition["id"], "folder": folder, "sent": sent, "ctx": worker_loop._MESH_CONTEXT}


def _as(swarm, identity):
    token = swarm["ctx"].set({"identity": identity, "swarm": swarm["id"]})
    return token


def test_a_worker_speaks_in_its_swarm_with_expanded_mentions(swarm):
    token = _as(swarm, "agent-0001-host")
    try:
        result = dispatch._mesh_send(to="swarm", body="@everyone regroup")
    finally:
        swarm["ctx"].reset(token)
    assert result["ok"] is True and result["published"] is True
    assert result["envelope"]["role"] == "agent"
    assert set(result["envelope"]["mentions"]) == {"everyone", "agent-0001-host", "agent-0002-host", "leader-agent"}
    # every mentioned member got exactly one wake, in its own folder
    for member in ("agent-0002-host", "leader-agent"):
        node = mesh_channels.node_dir("swarm", swarm["id"], member)
        assert len(mesh_mentions.take_wakes(node)) == 1


def test_a_worker_is_denied_the_target_channel_and_the_denial_is_audited(swarm):
    token = _as(swarm, "agent-0001-host")
    try:
        result = dispatch._mesh_send(to="target", body="contamination attempt")
    finally:
        swarm["ctx"].reset(token)
    # the existing mesh_external gate refuses first, still audited
    assert result["ok"] is False and "not granted" in result["error"]
    rows = [r for r in audit.read_chain(swarm["folder"]) if r["action"] == "leader.permission.denied"]
    assert len(rows) == 1 and rows[0]["details"]["axis"] == "mesh_external"


def test_the_role_gate_refuses_a_worker_publishing_into_another_swarm(swarm, monkeypatch):
    # force the swarm-channel branch to be checked against a foreign slug
    monkeypatch.setattr(registry, "find_folder", lambda swarm_id, legacy_root=None: swarm["folder"] if swarm_id == swarm["id"] else None)
    token = _as(swarm, "agent-0001-host")
    try:
        allowed, reason = __import__("suijin.server.swarm.mesh_roles", fromlist=["publish_allowed"]).publish_allowed(
            swarm_folder=swarm["folder"], swarm_id=swarm["id"], identity="agent-0001-host", role="agent",
            kind="swarm", slug="a-foreign-swarm", swarm_target="example-test",
        )
    finally:
        swarm["ctx"].reset(token)
    assert allowed is False and "outside its own swarm" in reason
    denied = [r for r in audit.read_chain(swarm["folder"]) if r["action"] == "mesh.publish.denied"]
    assert len(denied) == 1
