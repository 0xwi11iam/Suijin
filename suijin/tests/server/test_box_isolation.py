"""A boxed agent is isolated to its own folder (operator 2026-12-16: everything an
agent runs and does stays inside its own folder - no window on the real tree)."""

from suijin.server.box import hypervisor


def test_a_boxed_agent_workspace_is_the_box_own_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(hypervisor, "_mac_home_suijin", lambda: tmp_path / ".suijin")
    spec = hypervisor.sandbox_spec("box-1", "host:5000", "agent-0001-box", "swarm-1", box_id="box-1")

    assert spec["env"]["SUIJIN_WORKSPACE"] == "/box"
    mounts = spec["mounts"]
    assert any(mount.endswith(":/box:rw") for mount in mounts), mounts
    # never the whole host engagements tree
    assert not any(":/root/.suijin/engagements:rw" in mount for mount in mounts), mounts
    # the swarm db is the one shared mount (the coordinator and agents coordinate through it)
    assert any(mount.endswith(":/root/.suijin/swarm:rw") for mount in mounts), mounts
    # the workspace really is the box's own folder on the host
    workspace = [m.split(":")[0] for m in mounts if m.endswith(":/box:rw")][0]
    assert workspace == str(tmp_path / ".suijin" / "boxes" / "box-1" / "box")


def test_without_a_box_id_the_adopted_layout_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(hypervisor, "_mac_home_suijin", lambda: tmp_path / ".suijin")
    spec = hypervisor.sandbox_spec("box-1", "host:5000", "agent-0001-box", "swarm-1")
    assert "SUIJIN_WORKSPACE" not in spec["env"]
    assert any(":/root/.suijin/engagements:rw" in mount for mount in spec["mounts"])
