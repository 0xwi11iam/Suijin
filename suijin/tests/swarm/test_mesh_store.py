"""mesh_store regressions (the operator's isolation rule, 2026-12-07).

* the writer persists first, hash-chained; a torn tail never corrupts the chain
* threads are per-conversation files under ONE identity's folder — no shared mailbox
* the target channel is its own chain, one per target folder
"""

from __future__ import annotations

from suijin.server.swarm import mesh_store


def test_chain_append_read_verify_roundtrip(tmp_path):
    agent = tmp_path / "agents" / "agent-0001-host"
    first = mesh_store.append(agent, "out", "leader-agent", {"from": "agent-0001-host", "body": "one"})
    second = mesh_store.append(agent, "out", "leader-agent", {"from": "agent-0001-host", "body": "two"})
    entries = mesh_store.read(agent, "out", "leader-agent")
    assert [e["body"] for e in entries] == ["one", "two"]
    # the chain: each entry follows from the previous, tamper-evident
    assert second["prev_hash"] == first["hash"]
    verdict = mesh_store.verify(agent, "out", "leader-agent")
    assert verdict == {"ok": True, "entries": 2, "broken_at": None}


def test_threads_are_per_identity_no_shared_mailbox(tmp_path):
    a = tmp_path / "agents" / "agent-0001-host"
    b = tmp_path / "agents" / "agent-0002-host"
    mesh_store.append(a, "out", "agent-0002-host", {"body": "from a"})
    mesh_store.append(b, "in", "agent-0001-host", {"body": "to b"})
    # a's out never appears in b's out, and neither leaks into the other's folder
    assert [e["body"] for e in mesh_store.read(a, "out", "agent-0002-host")] == ["from a"]
    assert [e["body"] for e in mesh_store.read(b, "in", "agent-0001-host")] == ["to b"]
    assert mesh_store.read(b, "out", "agent-0002-host") == []
    assert mesh_store.threads(a, "out") == ["agent-0002-host"]
    assert mesh_store.threads(a, "in") == []


def test_torn_tail_is_dropped_chain_survives(tmp_path):
    agent = tmp_path / "agents" / "agent-0001-host"
    mesh_store.append(agent, "out", "leader-agent", {"body": "good"})
    path = agent / "mesh" / "out" / "leader-agent.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"body": "torn", "hash": "unclosed')  # a process died mid-write
    entries = mesh_store.read(agent, "out", "leader-agent")
    assert [e["body"] for e in entries] == ["good"]
    assert mesh_store.verify(agent, "out", "leader-agent")["ok"] is True


def test_target_channel_one_chain_per_folder(tmp_path):
    root = tmp_path / "Targets"
    ch_a = mesh_store.target_channel(root, "example-test")
    ch_b = mesh_store.target_channel(root, "other-test")
    assert ch_a != ch_b
    mesh_store.append_channel(ch_a, {"from": "leader-agent", "body": "leaders only"})
    assert [e["body"] for e in mesh_store.read_channel(ch_a)] == ["leaders only"]
    assert mesh_store.read_channel(ch_b) == []
    assert mesh_store.verify_channel(ch_a)["ok"] is True


def test_bad_thread_names_are_contained(tmp_path):
    agent = tmp_path / "agents" / "agent-0001-host"
    # a hostile thread name falls back to the swarm thread instead of escaping the folder
    mesh_store.append(agent, "out", "../escape", {"body": "x"})
    assert (agent / "mesh" / "out").is_dir()
    assert list((agent / "mesh" / "out").iterdir())[0].name == "swarm.jsonl"
    assert not (agent / "mesh" / "escape.jsonl").exists()
