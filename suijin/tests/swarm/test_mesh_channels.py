"""The mesh chat channel store (MESH-CHATS-FULL-PLAN P1): per-node folders,
writer-first, per-file hash chain, rotation, drain, queue depth.

Every test runs in its own tmp runtime root ($SUIJIN_MESH_ROOT) — the suite
never writes into the real one.
"""

from __future__ import annotations

import json

import pytest

from suijin.server.swarm import mesh_channels, mesh_envelope


@pytest.fixture()
def mesh_root(tmp_path, monkeypatch):
    root = tmp_path / "mesh"
    monkeypatch.setenv(mesh_channels.ROOT_ENV, str(root))
    return root


def _say(kind="swarm", slug="swarm-20261215-101500", sender="agent-0001-box", body="hello", **kw):
    return mesh_channels.publish(kind=kind, slug=slug, sender=sender, role="agent", body=body, **kw)


# ── the envelope ────────────────────────────────────────────────────────


def test_the_envelope_carries_every_planned_field():
    env = mesh_envelope.make_envelope(channel="swarm:s1", sender="agent-0001-box", role="agent", body="hi @leader")
    assert set(env) == {"msg_id", "ts_ms", "channel", "from", "role", "to", "body", "mentions", "in_reply_to"}
    assert env["channel"] == "swarm:s1" and env["to"] == "channel" and env["in_reply_to"] is None
    assert isinstance(env["ts_ms"], int) and env["msg_id"]


def test_an_unknown_role_or_empty_body_is_a_loud_error():
    # a bad envelope is a caller bug, never a silently dropped message
    with pytest.raises(ValueError):
        mesh_envelope.make_envelope(channel="swarm:s1", sender="x", role="root", body="hi")
    with pytest.raises(ValueError):
        mesh_envelope.make_envelope(channel="swarm:s1", sender="x", role="agent", body="   ")


def test_the_hash_follows_from_its_predecessor():
    first = mesh_envelope.chain(mesh_envelope.GENESIS, {"body": "one"})
    second = mesh_envelope.chain(first["hash"], {"body": "two"})
    assert second["prev_hash"] == first["hash"]
    assert mesh_envelope.verify_entries([first, second]) == {"ok": True, "entries": 2, "broken_at": None}
    tampered = [first, {**second, "body": "edited"}]
    assert mesh_envelope.verify_entries(tampered) == {"ok": False, "entries": 2, "broken_at": 1}


# ── writer-first ───────────────────────────────────────────────────────


def test_the_writer_persists_first_in_its_own_folder(mesh_root):
    stored = _say(body="only mine")
    assert stored["hash"] and stored["prev_hash"] == mesh_envelope.GENESIS
    mine = mesh_channels.node_dir("swarm", "swarm-20261215-101500", "agent-0001-box")
    files = sorted((mine / "mesh" / "out").glob("*.jsonl"))
    assert [f.name for f in files] == ["000000.jsonl"]
    assert [e["body"] for e in mesh_channels.read_entries(files[0])] == ["only mine"]
    # nothing is written into any other member's folder by the sender
    assert not (mesh_root / "swarm" / "swarm-20261215-101500" / "agent-0002-box").exists()


def test_the_chain_verifies_across_a_channel(mesh_root):
    _say(sender="agent-0001-box", body="one")
    _say(sender="agent-0002-box", body="two")
    _say(sender="agent-0001-box", body="three")
    verdict = mesh_channels.chain_verdict("swarm", "swarm-20261215-101500")
    assert verdict["ok"] is True and len(verdict["files"]) == 2
    # tamper with one line on disk → that file's verdict breaks
    path = mesh_root / "swarm" / "swarm-20261215-101500" / "agent-0001-box" / "mesh" / "out" / "000000.jsonl"
    lines = path.read_text().splitlines()
    row = json.loads(lines[0])
    row["body"] = "rewritten"
    path.write_text(json.dumps(row) + "\n" + "\n".join(lines[1:]) + "\n")
    assert mesh_channels.chain_verdict("swarm", "swarm-20261215-101500")["ok"] is False


# ── rotation ───────────────────────────────────────────────────────────


def test_rotation_bounds_each_file(mesh_root, monkeypatch):
    monkeypatch.setattr(mesh_channels, "MAX_FILE_BYTES", 400)
    for i in range(12):
        _say(body=f"message {i} " + "x" * 60)
    out = mesh_channels.node_dir("swarm", "swarm-20261215-101500", "agent-0001-box") / "mesh" / "out"
    files = sorted(out.glob("*.jsonl"))
    assert len(files) > 1  # the cap forced a new seq file
    assert all(f.stat().st_size <= 400 + 200 for f in files)  # one line may overshoot, never a file
    # every message survives across the rotated files, in order
    bodies = [e["body"].split(" ")[1] for f in files for e in mesh_channels.read_entries(f)]
    assert bodies == [str(i) for i in range(12)]


def test_a_message_bigger_than_the_cap_lands_whole(mesh_root, monkeypatch):
    monkeypatch.setattr(mesh_channels, "MAX_FILE_BYTES", 50)
    _say(body="short")
    _say(body="big " + "y" * 500)  # rotation would split this if it were checked after the append
    files = sorted(
        (mesh_channels.node_dir("swarm", "swarm-20261215-101500", "agent-0001-box") / "mesh" / "out").glob("*.jsonl")
    )
    entries = [e for f in files for e in mesh_channels.read_entries(f)]
    assert len(entries) == 2 and entries[1]["body"].endswith("y" * 500)
    assert mesh_channels.chain_verdict("swarm", "swarm-20261215-101500")["ok"] is True


# ── a partial line is never lost ───────────────────────────────────────


def test_a_torn_tail_is_held_back_not_lost(mesh_root):
    _say(body="complete")
    path = mesh_channels.node_dir("swarm", "swarm-20261215-101500", "agent-0001-box") / "mesh" / "out" / "000000.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"body": "torn", "hash": "unfinished')  # a process died mid-write
    assert [e["body"] for e in mesh_channels.read_entries(path)] == ["complete"]
    # the torn bytes are still on disk until the next writer completes the line:
    # the reader reports only what it can trust, and the chain up to it verifies
    assert mesh_channels.chain_verdict("swarm", "swarm-20261215-101500")["ok"] is True
    with path.open("a", encoding="utf-8") as fh:
        fh.write('"}\n')  # the writer finishes after all
    # now the line parses but does not chain (it skipped hash computation) → reported, not hidden
    verdict = mesh_channels.chain_verdict("swarm", "swarm-20261215-101500")
    assert verdict["ok"] is False and verdict["files"][0]["broken_at"] == 1


# ── drain ─────────────────────────────────────────────────────────────


def test_the_recipient_drains_each_message_once(mesh_root):
    _say(sender="agent-0001-box", body="to the swarm")
    _say(sender="agent-0002-box", body="also")
    copied = mesh_channels.drain(kind="swarm", slug="swarm-20261215-101500", node="agent-0003-box",
                                 senders=["agent-0001-box", "agent-0002-box"])
    assert copied == 2
    again = mesh_channels.drain(kind="swarm", slug="swarm-20261215-101500", node="agent-0003-box",
                                senders=["agent-0001-box", "agent-0002-box"])
    assert again == 0  # the cursor remembers
    inbox = mesh_channels.node_dir("swarm", "swarm-20261215-101500", "agent-0003-box") / "mesh" / "in"
    bodies = [e["body"] for f in sorted(inbox.glob("*.jsonl")) for e in mesh_channels.read_entries(f)]
    assert bodies == ["to the swarm", "also"]


def test_drain_never_copies_my_own_messages(mesh_root):
    _say(sender="agent-0001-box", body="mine")
    assert mesh_channels.drain(kind="swarm", slug="swarm-20261215-101500", node="agent-0001-box",
                               senders=["agent-0001-box"]) == 0


# ── queue depth is honest ─────────────────────────────────────────────


def test_queue_depth_counts_unread_inbox(mesh_root):
    _say(sender="agent-0001-box", body="one")
    _say(sender="agent-0001-box", body="two")
    assert mesh_channels.queue_depth(kind="swarm", slug="swarm-20261215-101500", node="agent-0002-box") == 0
    mesh_channels.drain(kind="swarm", slug="swarm-20261215-101500", node="agent-0002-box", senders=["agent-0001-box"])
    assert mesh_channels.queue_depth(kind="swarm", slug="swarm-20261215-101500", node="agent-0002-box") == 2
    mesh_channels.mark_read(kind="swarm", slug="swarm-20261215-101500", node="agent-0002-box")
    assert mesh_channels.queue_depth(kind="swarm", slug="swarm-20261215-101500", node="agent-0002-box") == 0


def test_queue_depth_survives_rotation(mesh_root, monkeypatch):
    """A read count belongs to its file: when in/ rotates, the new file's
    messages are unread even though the old file was fully read."""
    monkeypatch.setattr(mesh_channels, "MAX_FILE_BYTES", 300)
    slug, node = "swarm-20261215-101500", "agent-0002-box"
    for i in range(4):
        _say(sender="agent-0001-box", body=f"m{i} " + "z" * 80)
    mesh_channels.drain(kind="swarm", slug=slug, node=node, senders=["agent-0001-box"])
    assert mesh_channels.queue_depth(kind="swarm", slug=slug, node=node) == 4
    mesh_channels.mark_read(kind="swarm", slug=slug, node=node)
    assert mesh_channels.queue_depth(kind="swarm", slug=slug, node=node) == 0
    _say(sender="agent-0001-box", body="after rotation " + "w" * 120)
    mesh_channels.drain(kind="swarm", slug=slug, node=node, senders=["agent-0001-box"])
    inbox = mesh_channels.node_dir("swarm", slug, node) / "mesh" / "in"
    assert len(list(inbox.glob("*.jsonl"))) > 1  # the rotation really happened
    assert mesh_channels.queue_depth(kind="swarm", slug=slug, node=node) == 1


# ── thread reads and paging ───────────────────────────────────────────


def test_the_thread_is_one_timeline_deduped(mesh_root):
    a = _say(sender="agent-0001-box", body="first", ts_ms=1000)
    b = _say(sender="agent-0002-box", body="second", ts_ms=2000)
    # a drain copies into in/ but the thread reads out/ only: no duplicates
    mesh_channels.drain(kind="swarm", slug="swarm-20261215-101500", node="agent-0002-box", senders=["agent-0001-box"])
    entries = mesh_channels.channel_entries("swarm", "swarm-20261215-101500")
    assert [e["msg_id"] for e in entries] == [a["msg_id"], b["msg_id"]]


def test_paging_backwards_is_honest(mesh_root):
    ids = [_say(body=f"m{i}", ts_ms=1000 + i)["msg_id"] for i in range(5)]
    entries = mesh_channels.channel_entries("swarm", "swarm-20261215-101500")
    page = mesh_channels.page(entries, limit=2)
    assert [e["msg_id"] for e in page["messages"]] == ids[3:] and page["has_more"] is True
    older = mesh_channels.page(entries, limit=2, before=ids[3])
    assert [e["msg_id"] for e in older["messages"]] == ids[1:3] and older["has_more"] is True
    oldest = mesh_channels.page(entries, limit=2, before=ids[1])
    assert [e["msg_id"] for e in oldest["messages"]] == ids[:1] and oldest["has_more"] is False


def test_participants_carry_a_stable_color_index(mesh_root):
    # explicit ts_ms: same-millisecond messages tie on time and sort by msg_id,
    # which is random — the test must not depend on sub-millisecond luck
    _say(sender="agent-0001-box", ts_ms=1000)
    _say(sender="agent-0002-box", ts_ms=2000)
    _say(sender="agent-0001-box", ts_ms=3000)
    people = mesh_channels.participants(mesh_channels.channel_entries("swarm", "swarm-20261215-101500"))
    assert people == [
        {"id": "agent-0001-box", "role": "agent", "color_idx": 0},
        {"id": "agent-0002-box", "role": "agent", "color_idx": 1},
    ]


# ── bad input is refused, never sanitized into a surprise folder ───────


@pytest.mark.parametrize("bad", ["", "..", "../escape", ".hidden", "a/b", "a\\b"])
def test_bad_channel_or_node_ids_raise(mesh_root, bad):
    with pytest.raises(ValueError):
        mesh_channels.channel_dir("swarm", bad)
    with pytest.raises(ValueError):
        mesh_channels.node_dir("swarm", "ok", bad)
    assert not (mesh_root / "swarm" / "escape").exists()


def test_an_unknown_channel_kind_raises(mesh_root):
    with pytest.raises(ValueError):
        mesh_channels.channel_dir("mailbox", "x")
