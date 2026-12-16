"""Housekeeping tools: several per iteration, silent in the transcript, loud on failure.

UPLOADS-BOXES-PLAN phase 2: a tool manifest entry may carry ``housekeeping:
true``. The executor runs several housekeeping calls in ONE iteration; their
calls/results do not render in the frontend transcript (the journal keeps them
for audit) - but a FAILING housekeeping tool still renders its error, and a
normal tool still renders like it always did.
"""

from __future__ import annotations

from suijin.server.web import chat_operator as chat


def _harness_multi(replies, tool_result="ok"):
    """Like the chat harness, but the model may name SEVERAL tool calls in one
    step (tool_calls: [{tool_name, tool_args}, ...]) - the iteration shape the
    housekeeping class exists for."""
    events: list[dict] = []
    calls: list[tuple[str, dict]] = []
    script = list(replies)

    def record(kind, **fields):
        events.append({"kind": kind, "seq": len(events) + 1, **fields})
        return len(events)

    def generate_step(messages, on_delta):
        return script.pop(0)

    def run_tool(name, args):
        calls.append((name, dict(args or {})))
        if name == "boom":
            raise RuntimeError("tool exploded")
        return tool_result

    def run(text="hello", **kwargs):
        return chat.run_turn(
            text,
            history=[],
            system_prompt="SYS",
            generate_step=generate_step,
            run_tool=run_tool,
            emit_delta=lambda kind, piece: None,
            record=record,
            **kwargs,
        )

    return events, calls, run


TWO_HOUSEKEEPING = (
    '{"thought": "reading", "reply": "Reading the two files.", "action": "use_tool", '
    '"tool_calls": [{"tool_name": "read_attachment", "tool_args": {"id": "a-1"}}, '
    '{"tool_name": "read_attachment", "tool_args": {"id": "b-2"}}]}'
)
FINAL = '{"thought": "read", "reply": "Both read.", "action": "done"}'


def test_two_housekeeping_calls_in_one_iteration_both_execute_and_neither_renders():
    events, calls, run = _harness_multi(
        [TWO_HOUSEKEEPING, FINAL],
        tool_result="contents",
    )
    result = run()
    assert result["state"] == "done"
    assert calls == [("read_attachment", {"id": "a-1"}), ("read_attachment", {"id": "b-2"})]
    # neither call nor result renders in the transcript...
    rendered = [e for e in events if e["kind"] in ("tool.call", "tool.result")]
    assert rendered == []
    # ...but the journal keeps them for audit
    journaled = [e for e in events if e["kind"] == "tool.journal"]
    assert [(e["name"], e["args"]["id"]) for e in journaled] == [
        ("read_attachment", "a-1"),
        ("read_attachment", "b-2"),
    ]
    assert all(e["output"] == "contents" for e in journaled)


def test_a_normal_tool_still_renders():
    normal = (
        '{"thought": "t", "reply": "Running it.", "action": "use_tool", '
        '"tool_name": "nmap_scan", "tool_args": {"target": "example.com"}}'
    )
    events, calls, run = _harness_multi([normal, FINAL])
    run()
    assert calls == [("nmap_scan", {"target": "example.com"})]
    assert [e["kind"] for e in events] == [
        "assistant.reasoning",
        "assistant.message",
        "tool.call",
        "tool.result",
        "assistant.reasoning",
        "assistant.message",
    ]


def test_a_failing_housekeeping_tool_still_renders_its_error():
    events, calls, run = _harness_multi(
        ['{"thought": "t", "reply": "Cleaning.", "action": "use_tool", '
         '"tool_calls": [{"tool_name": "boom", "tool_args": {}}]}',
         FINAL]
    )
    run()
    assert calls == [("boom", {})]
    errors = [e for e in events if e["kind"] == "tool.result" and "exploded" in str(e.get("output"))]
    assert len(errors) == 1, "a failure is never hidden"
    assert errors[0].get("failed") is True


def test_mixed_housekeeping_and_normal_calls_in_one_iteration_render_only_the_normal():
    mixed = (
        '{"thought": "t", "reply": "Reading, then scanning.", "action": "use_tool", '
        '"tool_calls": [{"tool_name": "read_attachment", "tool_args": {"id": "a-1"}}, '
        '{"tool_name": "nmap_scan", "tool_args": {"target": "example.com"}}]}'
    )
    events, calls, run = _harness_multi([mixed, FINAL])
    run()
    assert [c[0] for c in calls] == ["read_attachment", "nmap_scan"]
    rendered = [e for e in events if e["kind"] in ("tool.call", "tool.result")]
    assert [e["name"] for e in rendered] == ["nmap_scan", "nmap_scan"]
    assert any(e["kind"] == "tool.journal" and e["name"] == "read_attachment" for e in events)


def test_the_manifest_field_is_read_from_the_declaration():
    """housekeeping is a manifest field, not a hardcoded name list."""
    from suijin.server.web.chat_operator import is_housekeeping

    tools = {
        "read_attachment": {"housekeeping": True},
        "read_mesh": {"housekeeping": True},
        "nmap_scan": {},
    }
    assert is_housekeeping("read_attachment", tools) is True
    assert is_housekeeping("read_mesh", tools) is True
    assert is_housekeeping("nmap_scan", tools) is False
    assert is_housekeeping("unknown_tool", tools) is False
