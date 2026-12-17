"""ops_swarm_agent_delete + leader permissions + deletion guards (operator 2026-12-07).

* an agent deletes like an engagement: pid-file signal, folder gone, chain record
* the leader is refused — it leaves through the swarm delete only
* leader permission axes: defaults minimal, validated, audited
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import time

import pytest

from suijin.server.swarm import lifecycle, registry
from suijin.server.web import console_api, ops_api


@pytest.fixture()
def swarm_world(tmp_path, monkeypatch):
    rt = tmp_path / "rt"
    (rt / "swarm").mkdir(parents=True)
    conn = sqlite3.connect(str(rt / "swarm" / "swarm.db"))
    conn.execute("CREATE TABLE agents (id TEXT, identity TEXT, joined_at REAL, last_heartbeat REAL, current_intent TEXT, status TEXT, swarm TEXT, kind TEXT)")
    conn.execute("CREATE TABLE intents (id TEXT, swarm TEXT)")
    conn.execute("CREATE TABLE findings (id TEXT, engagement TEXT, title TEXT, severity TEXT, created_at TEXT)")
    conn.execute("INSERT INTO agents (id, identity, current_intent, status, swarm) VALUES ('agent-0001-host', 'agent-0001-host', '', 'active', 'swarm-2026-12-07-010101')")
    conn.execute("INSERT INTO agents (id, identity, current_intent, status, swarm) VALUES ('leader-agent', 'leader-agent', '', 'active', 'swarm-2026-12-07-010101')")
    conn.commit()
    conn.close()

    folder = tmp_path / "registry" / "test-target" / "swarms" / "test-swarm"
    (folder / "agents" / "agent-0001-host").mkdir(parents=True)
    (folder / "agents" / "leader-agent").mkdir(parents=True)
    (folder / "swarm.json").write_text(json.dumps({
        "id": "swarm-2026-12-07-010101", "target": "test-target", "title": "Test swarm",
        "status": "running", "leader": {"permissions": dict(registry.DEFAULT_LEADER_PERMISSIONS)},
    }))

    # the registry + pid ledger point at the tmp world
    monkeypatch.setattr(registry, "targets_root", lambda: tmp_path / "registry")
    monkeypatch.setattr(lifecycle, "PID_DIR", tmp_path)
    monkeypatch.setattr(ops_api, "_publish", lambda topic, payload: True)
    monkeypatch.setattr(ops_api, "_rt", lambda: rt)
    monkeypatch.setattr(ops_api, "_swarm_audit_dir", lambda swarm_id: folder if swarm_id == "swarm-2026-12-07-010101" else None)
    return {"rt": rt, "folder": folder, "swarm": "swarm-2026-12-07-010101"}


def _sleeper_with_pid_file(tmp_path, identity):
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    deadline = time.time() + 5
    while proc.poll() is not None and time.time() < deadline:
        time.sleep(0.05)
    assert proc.poll() is None, "sleeper died before the test could use it"
    lifecycle.agent_pid_file(identity).write_text(str(proc.pid))
    return proc


@pytest.fixture()
def no_leftovers():
    procs = []
    yield procs
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_agent_delete_kills_process_removes_folder_and_audits(swarm_world, tmp_path, no_leftovers, monkeypatch):
    proc = _sleeper_with_pid_file(tmp_path, "agent-0001-host")
    no_leftovers.append(proc)
    folder = swarm_world["folder"]
    swarm_id = swarm_world["swarm"]
    (folder / "audit.jsonl").write_text("")  # an existing chain the kill appends to

    result = ops_api.ops_swarm_agent_delete(swarm_id, "agent-0001-host")

    assert result["ok"] is True and result["signalled"] is True and result["folder_removed"] is True
    proc.wait(timeout=5)  # dead, not "published at"
    assert proc.returncode is not None
    assert not (folder / "agents" / "agent-0001-host").exists()  # folder + mesh threads gone
    after = sqlite3.connect(str(swarm_world["rt"] / "swarm" / "swarm.db"))
    left = after.execute("SELECT id FROM agents WHERE swarm = ?", (swarm_id,)).fetchall()
    after.close()
    assert [r[0] for r in left] == ["leader-agent"]  # roster row gone, leader untouched
    audit_text = (folder / "audit.jsonl").read_text()
    assert "agent.kill" in audit_text


def test_leader_is_refused(swarm_world):
    result = ops_api.ops_swarm_agent_delete(swarm_world["swarm"], "leader-agent")
    assert result.status_code == 409
    assert "delete the swarm" in result.body.decode()


def test_leader_permissions_default_minimal_and_patch_audits(swarm_world):
    swarm_id = swarm_world["swarm"]
    data = registry.load(swarm_id)
    perms = registry.leader_permissions(data)
    assert perms == registry.DEFAULT_LEADER_PERMISSIONS  # minimal by default

    result = ops_api.ops_swarm_leader_permissions(swarm_id, {"permissions": {
        "mesh_supervisor": True, "tools": "exploitation", "max_turns": 50,
    }})
    assert result["ok"] is True
    assert result["permissions"]["mesh_supervisor"] is True
    assert result["permissions"]["tools"] == "exploitation"
    assert set(result["changed"]) == {"mesh_supervisor", "tools", "max_turns"}

    bad = ops_api.ops_swarm_leader_permissions(swarm_id, {"permissions": {"tools": "yolo"}})
    assert bad.status_code == 400
    # and the change landed in the chain
    assert "leader.permissions" in (swarm_world["folder"] / "audit.jsonl").read_text()


def test_session_close_refuses_swarm_and_leader_ids(swarm_world, tmp_path, monkeypatch):
    monkeypatch.setattr(console_api, "_publish", lambda topic, payload: True)
    # HERMETIC (field 2026-12-07): the passthrough case runs the delete's real body —
    # point its db at an empty tmp file so the test never depends on the operator's
    # workspace or on whatever a previous test patched.
    empty_db = tmp_path / "swarm.db"
    empty_db.write_bytes(b"")
    monkeypatch.setattr(console_api, "_swarm_db", lambda: empty_db)
    monkeypatch.setattr(console_api, "_live_agents", lambda *a, **k: [])
    refused = console_api.session_close("leader-swarm-2026-12-07-010101")
    assert refused.status_code == 409
    refused2 = console_api.session_close("swarm-2026-12-07-010101")
    assert refused2.status_code == 409
    # the swarm delete itself passes through the guard
    passed = console_api.session_close("swarm-2026-12-07-010101", _via_swarm_delete=True)
    assert passed is not None and not hasattr(passed, "status_code"), getattr(passed, "body", passed)


def test_metrics_carries_leader_permissions(swarm_world, monkeypatch):
    monkeypatch.setattr(ops_api, "_sample_metrics", lambda swarm_id: {"cpu": [], "ram": [], "disk": []})
    result = ops_api.ops_swarm_metrics(swarm_world["swarm"])
    assert result["leader_permissions"] == registry.DEFAULT_LEADER_PERMISSIONS
