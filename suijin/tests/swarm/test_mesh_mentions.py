"""Mentions and wake notices (MESH-CHATS-FULL-PLAN P3): parse, expand
@everyone at publish, wake delivered once, and a mention NEVER narrows what
anyone may read.
"""

from __future__ import annotations

import pytest

from suijin.server.swarm import mesh_channels, mesh_mentions

MEMBERS = ["agent-0001-box", "agent-0002-box", "leader-agent"]


# ── parse ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "body,expected",
    [
        ("@agent-0001-box look here", ["agent-0001-box"]),
        ("hey @leader and @everyone", ["leader", "everyone"]),
        ("two @agent-0001-box @agent-0001-box", ["agent-0001-box"]),  # deduped
        ("mail ops@example.com is not a mention", []),
        ("no mentions at all", []),
        ("@a.b-c_d-1 punctuation-safe", ["a.b-c_d-1"]),
    ],
)
def test_parse(body, expected):
    assert mesh_mentions.parse_mentions(body) == expected


# ── expand at publish ────────────────────────────────────────────────


def test_everyone_expands_to_every_member_and_keeps_itself():
    assert mesh_mentions.expand_mentions("@everyone stand up", MEMBERS) == ["everyone", *MEMBERS]


def test_leader_resolves_to_the_leader_identity():
    assert mesh_mentions.expand_mentions("@leader status?", MEMBERS) == ["leader-agent"]


def test_a_direct_mention_stays_itself_and_an_unknown_is_kept():
    # an unknown id is kept as written: the reader can see the sender meant someone
    assert mesh_mentions.expand_mentions("@agent-0009-box hi", MEMBERS) == ["agent-0009-box"]


def test_expansion_is_deduped_in_order():
    out = mesh_mentions.expand_mentions("@agent-0001-box @everyone", MEMBERS)
    assert out == ["agent-0001-box", "everyone", "agent-0002-box", "leader-agent"]


# ── wake: queued once, delivered once ───────────────────────────────


def test_a_wake_is_queued_once_per_message_and_agent(tmp_path):
    node = tmp_path / "agent-0001-box"
    assert mesh_mentions.queue_wake(node, msg_id="m1", agent="agent-0001-box", channel="swarm:s", sender="operator") is True
    # the same message drained twice never wakes twice
    assert mesh_mentions.queue_wake(node, msg_id="m1", agent="agent-0001-box", channel="swarm:s", sender="operator") is False
    assert mesh_mentions.queue_wake(node, msg_id="m2", agent="agent-0001-box", channel="swarm:s", sender="operator") is True
    wakes = mesh_mentions.take_wakes(node)
    assert [w["msg_id"] for w in wakes] == ["m1", "m2"]
    # delivered once: the next turn finds nothing
    assert mesh_mentions.take_wakes(node) == []


# ── a mention never narrows reading ─────────────────────────────────


def test_a_mention_does_not_restrict_reading(tmp_path, monkeypatch):
    """Everyone reads the whole channel; the wake only decides who is
    notified. The reader's timeline is identical with or without a mention."""
    monkeypatch.setenv(mesh_channels.ROOT_ENV, str(tmp_path / "mesh"))
    a = mesh_channels.publish(kind="swarm", slug="s1", sender="agent-0001-box", role="agent",
                              body="plain message", ts_ms=1)
    b = mesh_channels.publish(kind="swarm", slug="s1", sender="agent-0002-box", role="agent",
                              body="@agent-0001-box only you", mentions=["agent-0001-box"], ts_ms=2)
    entries = mesh_channels.channel_entries("swarm", "s1")
    assert [e["msg_id"] for e in entries] == [a["msg_id"], b["msg_id"]]
    # the un-mentioned agent still sees both, in order
    assert all(e["body"] for e in entries)
