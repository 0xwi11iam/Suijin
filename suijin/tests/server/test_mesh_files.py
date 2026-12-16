"""Mesh files + read_mesh: file ids ride mesh messages, the AI reads the mesh back.

UPLOADS-BOXES-PLAN phase 3: a mesh message may carry uploaded file ids (the
uploads store from the previous round). The AI sees
``Operator: <file id> <file id> Please check this file.`` and reads past
messages with the housekeeping ``read_mesh`` tool (verbs: channel, dm, message).
A mesh message or DM queues the general backend notification for the
recipient's next turn. Everything runs in a temp workspace; no live bus.
"""

from __future__ import annotations

import pytest

from suijin.server.swarm import mesh_channels, mesh_envelope, mesh_files


@pytest.fixture()
def mesh_home(tmp_path, monkeypatch):
    """A temp workspace for both the mesh channels and the uploads store."""
    ws = tmp_path / ".suijin"
    ws.mkdir()
    from suijin.server.platform.lib import uploads

    monkeypatch.setattr(uploads, "_workspace", lambda: ws)
    monkeypatch.setattr(mesh_channels, "channels_root", lambda: tmp_path / "mesh")
    return ws


# ── file ids on the wire and in the model's view ────────────────────────────


class TestFileIds:
    def test_a_body_with_file_ids_is_parsed_and_left_whole(self):
        body = "Operator: notes-1a2b3c4d shot-9f8e7d6c Please check this file."
        ids = mesh_files.file_ids(body)
        assert ids == ["notes-1a2b3c4d", "shot-9f8e7d6c"]
        # the body is never rewritten: words around the ids stay
        assert mesh_files.for_model(body) == body

    def test_the_model_sees_the_operator_prefix_and_each_id_resolves(self, mesh_home):
        from suijin.server.platform.lib import uploads

        row = uploads.save("notes.txt", "text/plain", b"hello mesh", scope="swarm-1")
        body = f"Operator: {row['id']} Please check this file."
        view = mesh_files.for_model(body)
        assert view.startswith("Operator: ")
        assert row["id"] in view
        got = uploads.read(mesh_files.file_ids(body)[0])
        assert got["text"] == "hello mesh"

    def test_an_unknown_id_is_named_not_silently_dropped(self, mesh_home):
        resolved = mesh_files.resolve(["nope-00000000"], reads_images=True)
        assert resolved[0]["missing"] is True and "nope-00000000" in resolved[0]["note"]


# ── the general notification ────────────────────────────────────────────────


class TestNotification:
    def test_a_channel_message_queues_the_general_notification_for_a_member(self, mesh_home, monkeypatch):
        from suijin.server.platform.lib import uploads
        from suijin.server.web import mesh_api

        monkeypatch.setattr(mesh_api, "_swarm_members", lambda slug: ["agent-0001-host", "agent-0002-host"])
        row = uploads.save("a.txt", "text/plain", b"a", scope="swarm-1")
        envelope = mesh_channels.publish(
            kind="swarm", slug="swarm-1", sender="operator", role="operator",
            body=f"Operator: {row['id']} Please check this file.",
        )
        mesh_api._notify_recipients("swarm", "swarm-1", envelope, ["agent-0001-host", "agent-0002-host"])
        first = uploads.take_general_notification("agent-0001-host")
        assert first is not None and "mesh" in first["text"].lower()
        assert envelope["msg_id"] in first["text"] and row["id"] in first["text"]
        assert uploads.take_general_notification("agent-0001-host") is None  # once
        assert uploads.take_general_notification("agent-0002-host") is not None  # each recipient

    def test_a_dm_reaches_only_its_recipient(self, mesh_home, monkeypatch):
        from suijin.server.platform.lib import uploads
        from suijin.server.web import mesh_api

        envelope = mesh_channels.publish(
            kind="swarm", slug="swarm-1", sender="operator", role="operator",
            body="private words", to="agent-0001-host",
        )
        mesh_api._notify_recipients("swarm", "swarm-1", envelope, ["agent-0001-host", "agent-0002-host"])
        assert uploads.take_general_notification("agent-0001-host") is not None
        assert uploads.take_general_notification("agent-0002-host") is None

    def test_a_dm_to_an_agent_outside_the_roster_still_notifies_it(self, mesh_home, monkeypatch):
        """The leader writing to one agent, or an agent on another roster: the
        DM's recipient is notified whether or not the member list knows it."""
        from suijin.server.platform.lib import uploads
        from suijin.server.web import mesh_api

        envelope = mesh_channels.publish(
            kind="swarm", slug="swarm-1", sender="leader-1", role="agent",
            body="status?", to="agent-9999-host",
        )
        mesh_api._notify_recipients("swarm", "swarm-1", envelope, [])
        assert uploads.take_general_notification("agent-9999-host") is not None


# ── read_mesh, the housekeeping tool ─────────────────────────────────────────


class TestReadMesh:
    def _channel(self):
        for n, (who, text) in enumerate([("agent-1", "first line"), ("agent-2", "second line"), ("agent-1", "third line")]):
            mesh_channels.publish(kind="swarm", slug="swarm-1", sender=who, role="agent",
                                  body=text, ts_ms=1000 + n)

    def test_the_channel_verb_reads_recent_messages(self, mesh_home):
        self._channel()
        out = mesh_files.read_mesh({"verb": "channel", "channel": "swarm:swarm-1", "limit": 2})
        assert "second line" in out and "third line" in out
        assert "first line" not in out  # newest 2 only
        assert "[agent-1]" in out and "[agent-2]" in out

    def test_the_message_verb_reads_one_by_id(self, mesh_home):
        self._channel()
        entries = mesh_channels.channel_entries("swarm", "swarm-1")
        mid = entries[1]["msg_id"]
        out = mesh_files.read_mesh({"verb": "message", "id": mid})
        assert "second line" in out and "first line" not in out

    def test_the_dm_verb_reads_a_thread_with_one_peer(self, mesh_home):
        me = "agent-1"
        base = mesh_channels.node_dir("swarm", "swarm-1", me)
        for n, text in enumerate(["hi from peer", "and again"]):
            entry = mesh_envelope.make_envelope(
                channel="swarm:swarm-1", sender="agent-2", role="agent", body=text,
                to=me, ts_ms=2000 + n,
            )
            mesh_channels.append_line(base, "in", entry)
        out = mesh_files.read_mesh({"verb": "dm", "peer": "agent-2"}, base=base)
        assert "hi from peer" in out and "and again" in out

    def test_the_dm_verb_reads_the_thread_before_any_drain(self, mesh_home):
        """A message lives in the sender's out/ until the recipient's drain
        copies it into in/ — the thread must read both directions regardless."""
        base = mesh_channels.node_dir("swarm", "swarm-1", "agent-1")
        mesh_channels.publish(kind="swarm", slug="swarm-1", sender="agent-2", role="agent",
                              body="from peer, undrained", to="agent-1", ts_ms=1000)
        mesh_channels.publish(kind="swarm", slug="swarm-1", sender="agent-1", role="agent",
                              body="my answer", to="agent-2", ts_ms=2000)
        out = mesh_files.read_mesh({"verb": "dm", "peer": "agent-2"}, base=base)
        assert "from peer, undrained" in out and "my answer" in out
        assert out.index("from peer") < out.index("my answer")  # oldest first

    def test_an_unknown_verb_lists_the_verbs(self, mesh_home):
        out = mesh_files.read_mesh({"verb": "scream"})
        assert "channel" in out and "dm" in out and "message" in out

    def test_a_missing_parameter_is_a_sentence(self, mesh_home):
        assert "channel" in mesh_files.read_mesh({"verb": "channel"}).lower()
        assert "id" in mesh_files.read_mesh({"verb": "message"}).lower()

    def test_read_mesh_is_housekeeping(self):
        from suijin.server.web.chat_operator import OPERATOR_TOOLS

        assert OPERATOR_TOOLS["read_mesh"].get("housekeeping") is True
