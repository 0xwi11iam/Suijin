"""Mesh attachments (operator 2026-12-15): files ride the message body inline.

The console composer sends `[attachment: <name>]` blocks joined by blank lines
(text content, or an image's data URL). These pin:
* a long body survives the store ROUND-TRIP whole (no truncation);
* the over-cap message is REFUSED with an explicit error, never cut;
* the parser reads text and image blocks and ignores stray brackets;
* a model that cannot read images is not handed the picture, and the text
  part of the body is never dropped.
"""

from __future__ import annotations

import pytest

from suijin.server.swarm import mesh_attachments, mesh_channels, mesh_envelope, worker_loop

PNG = "data:image/png;base64," + "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGMAAQAABQAB"


@pytest.fixture()
def mesh_root(tmp_path, monkeypatch):
    monkeypatch.setenv(mesh_channels.ROOT_ENV, str(tmp_path / "mesh"))
    return tmp_path / "mesh"


def _body(*blocks: tuple[str, str], text: str = "look at these") -> str:
    parts = [text] if text else []
    parts.extend(f"[attachment: {name}]\n{content}" for name, content in blocks)
    return "\n\n".join(parts)


# ── the cap: whole, or an honest refusal ───────────────────────────────


def test_a_long_body_with_an_attachment_survives_the_round_trip_whole(mesh_root):
    # ~300 KB of text content, far past the old 8000-char silent cut
    long_text = "line of notes\n" * 20_000
    body = _body(("big.log", long_text), ("notes.md", "# title\nbody"))
    stored = mesh_channels.publish(kind="swarm", slug="s1", sender="operator", role="operator", body=body)
    assert stored["body"] == body.strip()  # nothing cut
    entries = mesh_channels.channel_entries("swarm", "s1")
    assert len(entries) == 1 and entries[0]["body"] == body.strip()
    assert entries[0]["body"].endswith("[attachment: notes.md]\n# title\nbody")
    assert mesh_channels.chain_verdict("swarm", "s1")["ok"] is True


def test_an_image_data_url_survives_too(mesh_root):
    body = _body(("shot.png", PNG))
    stored = mesh_channels.publish(kind="swarm", slug="s1", sender="operator", role="operator", body=body)
    assert stored["body"].endswith(PNG)


def test_the_body_cap_is_generous_but_bounded():
    assert mesh_envelope.BODY_CAP >= 1_000_000
    exact = "x" * mesh_envelope.BODY_CAP
    assert mesh_envelope.check_body(exact) == exact  # at the cap is allowed


def test_an_over_cap_body_is_refused_with_an_explicit_error(mesh_root):
    over = "y" * (mesh_envelope.BODY_CAP + 1)
    with pytest.raises(ValueError) as refused:
        mesh_envelope.make_envelope(channel="swarm:s1", sender="operator", role="operator", body=over)
    message = str(refused.value)
    assert str(len(over)) in message and str(mesh_envelope.BODY_CAP) in message
    with pytest.raises(ValueError):
        mesh_channels.publish(kind="swarm", slug="s1", sender="operator", role="operator", body=over)
    # refused means nothing was written: no half message, no cut message
    assert mesh_channels.channel_entries("swarm", "s1") == []


def test_the_mesh_tool_refuses_over_the_cap_too():
    from suijin.server.tools.lib import dispatch

    token = worker_loop._MESH_CONTEXT.set({"identity": "agent-0001-host", "swarm": "swarm-x"})
    try:
        result = dispatch._mesh_send(to="swarm", body="z" * (mesh_envelope.BODY_CAP + 1))
    finally:
        worker_loop._MESH_CONTEXT.reset(token)
    assert result["ok"] is False and "limit" in result["error"]


# ── the parser ─────────────────────────────────────────────────────────


def test_the_parser_reads_text_and_image_blocks():
    body = _body(("a.txt", "hello\nworld"), ("p.png", PNG), ("b.json", '{"k": 1}'), text="intro")
    assert mesh_attachments.parse(body) == [
        {"name": "a.txt", "kind": "text"},
        {"name": "p.png", "kind": "image"},
        {"name": "b.json", "kind": "text"},
    ]


def test_the_parser_ignores_stray_brackets_and_empty_blocks():
    assert mesh_attachments.parse("plain [brackets] and [attachment-ish] text") == []
    assert mesh_attachments.parse("text\n\n[attachment: nothing]") == []  # opener at the end, no content
    # content after an opener belongs to that block (the format's rule)
    assert mesh_attachments.parse("[attachment: a.txt]\nnext line") == [{"name": "a.txt", "kind": "text"}]
    assert mesh_attachments.parse("[attachment: a.txt]\nreal content") == [{"name": "a.txt", "kind": "text"}]
    # an inline mention that is not alone on its line is not a block
    assert mesh_attachments.parse("see [attachment: a.txt] inline") == []


def test_a_body_without_attachments_parses_empty():
    assert mesh_attachments.parse("") == []
    assert mesh_attachments.parse("just words @agent-0001-host") == []


def test_duplicate_names_are_reported_once():
    body = _body(("a.txt", "one"), ("a.txt", "two"))
    assert mesh_attachments.parse(body) == [{"name": "a.txt", "kind": "text"}]


# ── what a model receives: honest degradation ─────────────────────────


def test_a_model_that_reads_images_gets_the_picture():
    blocks, dropped = mesh_attachments.for_model(_body(("p.png", PNG)), reads_images=True)
    assert dropped == []
    assert blocks == [{"type": "image", "mediaType": "image/png", "data": PNG.split(",", 1)[1], "name": "p.png"}]


def test_a_model_that_cannot_read_images_gets_no_picture_but_the_body_stays():
    body = _body(("p.png", PNG), ("notes.md", "the text matters"))
    blocks, dropped = mesh_attachments.for_model(body, reads_images=False)
    assert blocks == [] and dropped == ["p.png"]
    # the block is still in the body: nothing the model could read was dropped with it
    assert "[attachment: p.png]" in body and "the text matters" in body


def test_text_attachments_are_never_treated_as_image_data():
    blocks, dropped = mesh_attachments.for_model(_body(("notes.md", "hello")), reads_images=True)
    assert blocks == [] and dropped == []


def _first_model_message(monkeypatch, reads_images: bool, body: str) -> dict:
    """The user message _work_intent builds for one intent, captured at the
    model call (the retry wrapper patched, the call itself never made)."""
    captured: dict = {}

    calls: list[int] = []

    def fake_retry(_generate, messages, _cfg, _tap, max_attempts=None):
        captured.setdefault("messages", [dict(m) for m in messages])
        calls.append(1)
        if len(calls) == 1:
            return '{"action": "use_tool", "tool_name": "no_such_tool", "args": {}}'
        return '{"action": "complete", "reason": "done"}'  # then the loop's own guards end it

    monkeypatch.setattr(worker_loop, "_generate_with_retry", fake_retry)
    monkeypatch.setattr(worker_loop, "_call_reads_images", lambda tier: reads_images)

    def stop_after_the_call(_tool, _args, **_kw):
        return "stopped for the test"

    from suijin.server.tools.lib import dispatch

    monkeypatch.setattr(dispatch, "route_tool", stop_after_the_call)
    worker_loop._work_intent("agent-0001-host", {"text": body, "engagement": "swarm-x"})
    return captured["messages"][1]


def test_a_worker_that_cannot_read_images_still_reads_the_whole_body(monkeypatch):
    body = _body(("p.png", PNG), ("notes.md", "the text matters"))
    user = _first_model_message(monkeypatch, reads_images=False, body=body)
    # a plain text turn: the whole body, block labels and text included, no picture block
    assert isinstance(user["content"], str)
    assert "[attachment: p.png]" in user["content"] and "the text matters" in user["content"]
    assert user["content"].startswith("INTENT: look at these")


def test_a_worker_that_reads_images_gets_the_block_beside_the_text(monkeypatch):
    body = _body(("p.png", PNG), ("notes.md", "the text matters"))
    user = _first_model_message(monkeypatch, reads_images=True, body=body)
    assert isinstance(user["content"], list)
    assert user["content"][0]["type"] == "text" and "the text matters" in user["content"][0]["text"]
    assert user["content"][1]["type"] == "image" and user["content"][1]["name"] == "p.png"
