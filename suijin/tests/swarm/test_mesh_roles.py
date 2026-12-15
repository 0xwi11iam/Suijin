"""Mesh roles and the publish gate (MESH-CHATS-FULL-PLAN P2): a worker never
leaves its swarm, the target channel is leader-only (operator exempt), no
cross-target talk, and EVERY denial lands in the swarm's audit chain.
"""

from __future__ import annotations

import pytest

from suijin.server.swarm import audit, mesh_roles, registry


@pytest.fixture()
def swarm(tmp_path, monkeypatch):
    """A real registry swarm folder: leader-agent + two workers, target example-test."""
    monkeypatch.setenv(registry._ROOT_ENV, str(tmp_path / "Targets"))
    definition = registry.create("example-test", "the mesh gate swarm", host_n=2, boxed_n=0)
    folder = registry.find_folder(definition["id"])
    return {"id": definition["id"], "folder": folder, "target": "example-test"}


def _denials(folder):
    return [r for r in audit.read_chain(folder) if r.get("action") == "mesh.publish.denied"]


def test_roles_resolve_from_the_existing_registry(swarm):
    folder = swarm["folder"]
    assert mesh_roles.resolve_role(folder, "leader-agent") == "leader"
    assert mesh_roles.resolve_role(folder, "agent-0001-host") == "agent"
    assert mesh_roles.resolve_role(folder, "operator") == "operator"
    # an unknown identity in a known folder is the least authority, never a leader
    assert mesh_roles.resolve_role(folder, "agent-9999-host") == "agent"
    assert mesh_roles.resolve_role(None, "leader-agent") == "leader"


def test_a_worker_cannot_leave_its_swarm(swarm):
    ok, reason = mesh_roles.publish_allowed(
        swarm_folder=swarm["folder"], swarm_id=swarm["id"], identity="agent-0001-host", role="agent",
        kind="swarm", slug="some-other-swarm", swarm_target=swarm["target"],
    )
    assert ok is False and "outside its own swarm" in reason
    # ... and the denial is in the chain, with who/where/why
    rows = _denials(swarm["folder"])
    assert len(rows) == 1
    assert rows[0]["actor"] == "agent-0001-host"
    assert rows[0]["details"]["channel"] == "swarm:some-other-swarm"
    assert rows[0]["details"]["role"] == "agent"


def test_a_worker_may_speak_in_its_own_swarm(swarm):
    # the slug is the swarm ID (from swarm.json) even when the folder was renamed
    ok, reason = mesh_roles.publish_allowed(
        swarm_folder=swarm["folder"], swarm_id=swarm["id"], identity="agent-0001-host", role="agent",
        kind="swarm", slug=swarm["id"], swarm_target=swarm["target"],
    )
    assert swarm["folder"].name != swarm["id"]  # the folder carries the title slug
    assert ok is True and reason == ""
    assert _denials(swarm["folder"]) == []


def test_the_leader_may_speak_on_its_target_channel(swarm):
    ok, _ = mesh_roles.publish_allowed(
        swarm_folder=swarm["folder"], swarm_id=swarm["id"], identity="leader-agent", role="leader",
        kind="target", slug=swarm["target"], swarm_target=swarm["target"],
    )
    assert ok is True
    assert _denials(swarm["folder"]) == []


def test_a_worker_is_denied_the_target_channel(swarm):
    ok, reason = mesh_roles.publish_allowed(
        swarm_folder=swarm["folder"], swarm_id=swarm["id"], identity="agent-0001-host", role="agent",
        kind="target", slug=swarm["target"], swarm_target=swarm["target"],
    )
    assert ok is False and "leader-only" in reason
    assert len(_denials(swarm["folder"])) == 1


def test_cross_target_talk_is_denied_even_for_a_leader(swarm):
    ok, reason = mesh_roles.publish_allowed(
        swarm_folder=swarm["folder"], swarm_id=swarm["id"], identity="leader-agent", role="leader",
        kind="target", slug="another-target", swarm_target=swarm["target"],
    )
    assert ok is False and "cross-target" in reason
    rows = _denials(swarm["folder"])
    assert len(rows) == 1 and rows[0]["details"]["channel"] == "target:another-target"


def test_the_operator_is_exempt_everywhere(swarm):
    for kind, slug in (("target", swarm["target"]), ("target", "some-other-target"), ("swarm", "any")):
        ok, _ = mesh_roles.publish_allowed(
            swarm_folder=swarm["folder"], swarm_id=swarm["id"], identity="operator", role="operator",
            kind=kind, slug=slug, swarm_target=swarm["target"],
        )
        assert ok is True
    assert _denials(swarm["folder"]) == []


def test_an_unknown_channel_kind_is_denied_and_audited(swarm):
    ok, reason = mesh_roles.publish_allowed(
        swarm_folder=swarm["folder"], swarm_id=swarm["id"], identity="leader-agent", role="leader",
        kind="mailbox", slug="x", swarm_target=swarm["target"],
    )
    assert ok is False and "unknown channel kind" in reason
    assert len(_denials(swarm["folder"])) == 1


def test_the_audit_chain_still_verifies_after_denials(swarm):
    for _ in range(3):
        mesh_roles.publish_allowed(
            swarm_folder=swarm["folder"], swarm_id=swarm["id"], identity="agent-0001-host", role="agent",
            kind="target", slug=swarm["target"], swarm_target=swarm["target"],
        )
    result = audit.verify(swarm["folder"])
    assert result["intact"] is True and result["records"] == 3


def test_deny_without_a_folder_is_a_noop(tmp_path):
    # nothing to audit into → the call still returns cleanly (the gate's answer stands)
    mesh_roles.deny(None, "agent-0001-host", "agent", channel="swarm:x", reason="r")
    assert not list(tmp_path.iterdir())
