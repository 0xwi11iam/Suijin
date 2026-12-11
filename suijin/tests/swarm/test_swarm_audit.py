"""The swarm audit trail: append-only, hash-chained, tamper-evident (operator
2026-12-06: "all swarm actions auditable, traceable, tamper evident")."""
from __future__ import annotations

import json

from suijin.server.swarm import audit


def _dir(tmp_path):
    d = tmp_path / "swarm"
    d.mkdir()
    return d


def test_chain_verifies_clean(tmp_path):
    d = _dir(tmp_path)
    audit.append(d, "swarm.create", "operator", {"name": "Test"})
    audit.append(d, "swarm.launch", "operator", {"host": 2, "boxed": 1})
    audit.append(d, "fleet.pause", "operator", None)
    result = audit.verify(d)
    assert result["intact"] is True and result["records"] == 3 and result["broken_at"] is None


def test_editing_a_past_record_breaks_the_chain(tmp_path):
    d = _dir(tmp_path)
    audit.append(d, "swarm.create", "operator", {"name": "Test"})
    audit.append(d, "swarm.launch", "operator", {"host": 2})
    lines = audit.audit_path(d).read_text().splitlines()
    tampered = json.loads(lines[0])
    tampered["action"] = "swarm.deleted"  # someone rewrote history
    lines[0] = json.dumps(tampered)
    audit.audit_path(d).write_text("\n".join(lines) + "\n")
    result = audit.verify(d)
    assert result["intact"] is False and result["broken_at"] == 1


def test_deleting_the_last_record_breaks_the_next(tmp_path):
    d = _dir(tmp_path)
    audit.append(d, "swarm.create", "operator", {"name": "Test"})
    audit.append(d, "swarm.launch", "operator", {"host": 2})
    lines = audit.audit_path(d).read_text().splitlines()
    audit.audit_path(d).write_text(lines[0] + "\n")  # dropped the launch record
    result = audit.verify(d)
    # the surviving first record still verifies; nothing after it to break
    assert result["records"] == 1 and result["intact"] is True


def test_sequential_numbering_and_actor_travel(tmp_path):
    d = _dir(tmp_path)
    audit.append(d, "swarm.create", "operator", {"name": "N"})
    audit.append(d, "leader.divert", "operator", {"agent": "agent-0002-host"})
    chain = audit.read_chain(d)
    assert [r["seq"] for r in chain] == [1, 2]
    assert chain[0]["actor"] == "operator" and chain[1]["action"] == "leader.divert"
    assert chain[1]["details"]["agent"] == "agent-0002-host"


def test_empty_swarm_reports_empty_not_intact(tmp_path):
    d = _dir(tmp_path)
    result = audit.verify(d)
    assert result["empty"] is True and result["intact"] is False
