"""Chat mode at the console's door: a chat answers and never hunts; an engagement still does.

The turn itself is pinned in test_chat_operator.py. These tests cover what the console adds around
it — the session kind, the records and the event ring, Stop, the operator tools — against a temp
workspace with no bus, no provider and no coordinator.
"""

from __future__ import annotations

import base64
import json
import re
import sqlite3
import sys
import threading
import time
import types

import pytest

from suijin.server.agent.lib import event_log as event_log_module
from suijin.server.mesh import bus as bus_module
from suijin.server.swarm import lifecycle
from suijin.server.web import chat_operator, console_api

TOOL_STEP = (
    '{"thought": "look it up", "reply": "Checking…", "action": "use_tool", '
    '"tool_name": "suijin_doctor", "tool_args": {}}'
)
FINAL = '{"thought": "read it", "reply": "All good.", "action": "done"}'


@pytest.fixture()
def isolated_console(tmp_path, monkeypatch):
    """A console whose workspace is a temp dir: no bus, no provider, no hunt, no index rebuild."""
    monkeypatch.setattr(console_api, "_hunt_identity", lambda *a, **k: (True, ""))
    ws = tmp_path / ".suijin"
    (ws / "swarm").mkdir(parents=True)
    (ws / "engagements").mkdir()
    db = sqlite3.connect(str(ws / "swarm" / "swarm.db"))
    db.execute(
        "CREATE TABLE agents (id TEXT PRIMARY KEY, swarm TEXT, status TEXT, current_intent TEXT, last_heartbeat REAL)"
    )
    db.execute(
        "CREATE TABLE intents (id TEXT PRIMARY KEY, text TEXT, title TEXT, state TEXT, created_at REAL, swarm TEXT, updated_at REAL, engagement TEXT, agent_id TEXT)"
    )
    db.execute(
        "CREATE TABLE findings_v2 (id TEXT PRIMARY KEY, program TEXT, engagement TEXT, target TEXT, title TEXT, severity TEXT)"
    )
    db.commit()
    db.close()

    monkeypatch.setattr(console_api, "_ws", lambda: ws)
    monkeypatch.setattr(console_api, "_hunt_identity", lambda *a, **k: (True, ""))
    monkeypatch.setattr(console_api, "_bus", lambda: None)
    monkeypatch.setattr(console_api, "_bus_addr_direct", lambda: None)
    monkeypatch.setattr(console_api, "_runtime", lambda: {"providerId": "test", "model": "leader"})
    monkeypatch.setattr(console_api, "_chat_tool_listing", lambda: "- suijin_doctor() — Check that Suijin is healthy.")
    monkeypatch.setattr(bus_module, "discover_bus", lambda: None)
    monkeypatch.setattr(event_log_module, "_EVENT_BUS", False)
    monkeypatch.setattr(console_api, "_chat_running", set())
    monkeypatch.setattr(console_api, "_chat_streamed", {})
    for key in (
        "_chat_cancel",
        "_chat_queue",
        "_chat_catalog_cache",
        "_rings",
        "_seqs",
        "_event_offsets",
        "_recent_sessions",
    ):
        monkeypatch.setattr(console_api, key, {})
    monkeypatch.setattr(console_api, "_inflight_hunts", set())
    monkeypatch.setattr(console_api, "_hunt_identity", lambda *a, **k: (True, ""))
    monkeypatch.setattr(console_api, "_deleted_sessions", set())
    monkeypatch.setattr(console_api, "_deleted_at", {})
    fake_index = types.ModuleType("suijin.server.platform.lib.engagement_index")
    fake_index.rebuild = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "suijin.server.platform.lib.engagement_index", fake_index)

    hunts: list[dict] = []
    published: list[tuple] = []

    def record_hunt(mission, **kwargs):
        hunts.append({"mission": mission, **kwargs})

    monkeypatch.setattr(lifecycle, "run_swarm_hunt", record_hunt)
    monkeypatch.setattr(console_api, "_publish", lambda topic, payload: published.append((topic, payload)) or True)
    monkeypatch.setattr(
        console_api,
        "doctor",
        lambda: {
            "providers": [
                {
                    "id": "p1",
                    "label": "Provider One",
                    "configured": True,
                    "diagnostics": {"valid": True, "reason": "verified", "message": "verified"},
                },
                {
                    "id": "p2",
                    "label": "Provider Two",
                    "configured": True,
                    "diagnostics": {"valid": False, "reason": "failing", "message": "failing (401)"},
                },
                {
                    "id": "p3",
                    "label": "Provider Three",
                    "configured": False,
                    "diagnostics": {"valid": False, "reason": None, "message": "not connected"},
                },
            ],
            "prerequisites": [{"id": "coordinator", "available": False, "required": False}],
        },
    )
    return types.SimpleNamespace(ws=ws, hunts=hunts, published=published)


def _script(monkeypatch, replies, on_call=None):
    """Replace the model with scripted replies; returns the list of message lists it was asked."""
    script = list(replies)
    seen: list[list[dict]] = []

    def generate(session, messages, on_delta):
        seen.append([dict(message) for message in messages])
        if on_call is not None:
            on_call(len(seen))  # the call number: 1 is the first step in flight
        return script.pop(0)

    monkeypatch.setattr(console_api, "_chat_generate", generate)
    return seen


@pytest.fixture()
def seen_attachments(monkeypatch):
    """A model that records what it was asked and answers FINAL — so a test can prove a
    refused batch never reached a turn."""
    seen: list[list[dict]] = []

    def generate(session, messages, on_delta):
        seen.append([dict(message) for message in messages])
        return FINAL

    monkeypatch.setattr(console_api, "_chat_generate", generate)
    return seen


def _settle(slug):
    """Wait until no turn is running for ``slug``. ``_chat_message`` marks a session running
    BEFORE it starts the thread, and a follow-up turn takes the mark over before the previous
    thread returns — so "not running" always means the conversation has settled."""
    deadline = time.time() + 10
    while slug in console_api._chat_running and time.time() < deadline:
        time.sleep(0.005)
    assert slug not in console_api._chat_running, "the chat turn did not finish"


def _chat(title="hello there", **extra):
    created = console_api.sessions_create({"title": title, "kind": "chat", **extra})["session"]
    assert created["kind"] == "chat"
    return created["id"]


def _ring_types(slug):
    return [event["type"] for event in console_api.session_events(slug, after=0)["events"]]


def _record_kinds(slug):
    path = console_api._eng_dir(slug) / "events.jsonl"
    return [json.loads(line)["kind"] for line in path.read_text().splitlines() if line.strip()]


# ── the session kind ────────────────────────────────────────────────────────────────────────


def test_a_chat_session_never_spawns_a_hunt_even_when_asked(isolated_console):
    ws = isolated_console.ws
    slug = _chat(spawn=True)
    assert isolated_console.hunts == []
    meta = json.loads((ws / "engagements" / slug / "engagement.json").read_text())
    assert meta["kind"] == "chat" and meta["target"] == ""
    session = console_api._desk_session(slug)
    assert session["kind"] == "chat" and session["targetKey"] == "" and session["status"] == "idle"


def test_sessions_without_a_kind_are_engagements(isolated_console):
    created = console_api.sessions_create({"title": "recon example.com"})["session"]
    # kind defaults to engagement; NO AUTO-HOMING — it is born in General even when the
    # title names a host. The agent's naming files it later.
    assert created["kind"] == "engagement" and created["targetKey"] == ""
    meta = json.loads((isolated_console.ws / "engagements" / created["id"] / "engagement.json").read_text())
    assert meta["kind"] == "engagement"


def test_a_run_that_is_not_about_a_target_files_under_general_and_stays_listed(isolated_console):
    """Operator 2026-11-27: "when shit isnt related to engagements then its general". A run with no
    target — a tool test, a question — is not about a target: it belongs with the chats, under
    General, and must not vanish from the sidebar the moment its agents stop."""
    off_target = console_api.sessions_create({"title": "Run the local tool local_sys_info once", "kind": "engagement"})[
        "session"
    ]
    on_target = console_api.sessions_create({"title": "Map the attack surface of example.com", "kind": "engagement"})[
        "session"
    ]
    chat = console_api.sessions_create({"title": "what can you do?", "kind": "chat"})["session"]
    # an engagement with no program files under General (the key spells it out now)
    assert off_target["targetKey"] in ("", "general") and off_target["kind"] == "engagement"
    # NO AUTO-HOMING (operator 2026-12-06): even a target-sounding title stays General until
    # the AGENT names and homes it — the slug invents no folder.
    assert on_target["targetKey"] == ""
    assert chat["targetKey"] == ""
    listed = {s["id"]: s for s in console_api.sessions_list()["sessions"]}
    assert set(listed) >= {off_target["id"], on_target["id"], chat["id"]}, sorted(listed)
    # all three share the one General group
    groups = {sid: s["targetKey"] or "general" for sid, s in listed.items()}
    assert groups[off_target["id"]] == groups[on_target["id"]] == groups[chat["id"]] == "general"


def test_a_legacy_folder_without_a_target_keeps_the_old_listing_rule(isolated_console):
    """Folders that predate the kind field are the 1,000-old-engagement class: still listed only
    while something live shares their target, so the sidebar is not flooded with them."""
    legacy = isolated_console.ws / "engagements" / "20260101_000000_old-run"
    legacy.mkdir()
    (legacy / "engagement.json").write_text(json.dumps({"name": "old run with no target", "target": ""}))
    assert legacy.name not in [s["id"] for s in console_api.sessions_list()["sessions"]]


# ── a conversation turn ─────────────────────────────────────────────────────────────────────


def test_a_message_into_a_chat_runs_a_conversation_turn(isolated_console, monkeypatch):
    slug = _chat()
    working_when_asked = []
    _script(
        monkeypatch,
        [TOOL_STEP, FINAL],
        on_call=lambda n: working_when_asked.append(console_api._desk_session(slug)["status"]),
    )
    console_api.session_message(slug, {"text": "are you healthy?"})
    _settle(slug)

    assert working_when_asked == ["working", "working"]
    assert console_api._desk_session(slug)["status"] == "idle"
    assert isolated_console.hunts == []
    # nothing was steered, paused or resumed on the bus — there are no agents to steer
    assert isolated_console.published == []

    assert _record_kinds(slug) == [
        "user.message",
        "assistant.reasoning",
        "assistant.message",
        "tool.call",
        "tool.result",
        "assistant.reasoning",
        "assistant.message",
    ]
    # 2026-11-30: the tool step's reply is a SAY now — one short spoken line between
    # the thinking and the tool block (the say-before-JSON dialect).
    assert _ring_types(slug) == [
        "user",
        "reasoning-delta",
        "say",
        "tool-start",
        "tool-result",
        "reasoning-delta",
        "assistant-delta",
    ]
    # the poller reads the same records back from disk and must not ring them a second time
    # the tool step's reply is a say now — only the FINAL reply is an assistant-delta
    assert _ring_types(slug).count("assistant-delta") == 1
    assert _ring_types(slug).count("say") == 1


def test_the_snapshot_rebuilds_the_conversation_including_the_reasoning(isolated_console, monkeypatch):
    slug = _chat()
    _script(monkeypatch, [TOOL_STEP, FINAL])
    console_api.session_message(slug, {"text": "are you healthy?"})
    _settle(slug)
    messages = console_api.session_snapshot(slug)["snapshot"]["messages"]
    assert messages[0]["role"] == "user" and messages[0]["content"][0]["text"] == "are you healthy?"
    # blocks carry the record's own timestamp (real per-chunk thought timers, 2026-12-05)
    reasoning = next(block for block in messages[1]["content"] if block["type"] == "reasoning")
    assert reasoning["text"] == "look it up" and reasoning["occurredAt"]
    # the tool step's reply is the SAY — it travels as the say event, never as a plain
    # text message here too (double vision, operator 2026-11-30). Find the tool pair by type.
    blocks = [block for message in messages for block in message["content"]]
    tool_use = next(block for block in blocks if block["type"] == "tool_use")
    tool_result = next(block for block in blocks if block["type"] == "tool_result")
    assert tool_use["name"] == "suijin_doctor" and tool_use["input"] == {}
    assert tool_result["tool_use_id"] == tool_use["id"]
    assert "Checking…" not in [block.get("text") for block in blocks]  # said once, as the event
    final = messages[-1]["content"]
    assert [(block["type"], block["text"]) for block in final] == [("text", "All good.")]


def test_the_model_is_asked_on_the_leader_with_the_thread_and_the_operator_tools(isolated_console, monkeypatch):
    slug = _chat()
    seen = _script(monkeypatch, [FINAL])
    console_api.session_message(slug, {"text": "what can you do?"})
    _settle(slug)
    system = seen[0][0]
    assert system["role"] == "system"
    for needle in ("start_engagement", "suijin_doctor", "Never start probing", '"action"'):
        assert needle in system["content"], needle
    assert seen[0][-1] == {"role": "user", "content": "what can you do?"}


def test_a_second_turn_sees_the_first(isolated_console, monkeypatch):
    slug = _chat()
    seen = _script(monkeypatch, [TOOL_STEP, FINAL, FINAL])
    console_api.session_message(slug, {"text": "first?"})
    _settle(slug)
    console_api.session_message(slug, {"text": "second?"})
    _settle(slug)
    roles = [(message["role"], message["content"][:24]) for message in seen[-1][1:]]
    assert roles[0] == ("user", "first?")
    assert ("assistant", "All good.") in [(r, c) for r, c in roles]
    assert roles[-1] == ("user", "second?")


# ── Stop, queue, delete ─────────────────────────────────────────────────────────────────────


# ── attachments on a chat message ──────────────────────────────────────────────────────────
# The composer already collects {kind: image|text|path, value, name}; until 2026-12-13 the
# backend dropped them and the model never received them. These pin the whole path:
# validated at the door, journaled with the message, and in the model's user message.

PNG_DATA_URL = "data:image/png;base64," + (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGMAAQAABQABDQottAAAAABJRU5ErkJggg=="
)


def _attachments_records(slug):
    path = console_api._eng_dir(slug) / "events.jsonl"
    return [
        record for record in (json.loads(line) for line in path.read_text().splitlines() if line.strip())
        if record["kind"] == "user.message" and record.get("attachments")
    ]


def test_a_chat_turn_with_an_image_and_a_text_attachment_reaches_the_model_and_the_journal(
    isolated_console, monkeypatch
):
    slug = _chat()
    seen = _script(monkeypatch, [FINAL])
    console_api.session_message(slug, {"text": "what is in these?", "attachments": [
        {"kind": "image", "value": PNG_DATA_URL, "name": "shot.png"},
        {"kind": "text", "value": "print('hi')\n", "name": "hello.py"},
    ]})
    _settle(slug)

    # the model actually received both: the user message is blocks, text first, then each file
    user = seen[0][-1]
    assert user["role"] == "user" and isinstance(user["content"], list)
    assert user["content"][0] == {"type": "text", "text": "what is in these?"}
    image = user["content"][1]
    assert image["type"] == "image" and image["mediaType"] == "image/png" and image["name"] == "shot.png"
    assert image["data"] == PNG_DATA_URL.split(",", 1)[1]
    assert user["content"][2]["type"] == "text"
    assert "[attached file: hello.py]" in user["content"][2]["text"] and "print('hi')" in user["content"][2]["text"]

    # journaled with the message: a reloaded transcript still shows them
    journaled = _attachments_records(slug)
    assert len(journaled) == 1
    assert [(a["kind"], a["name"]) for a in journaled[0]["attachments"]] == [("image", "shot.png"), ("text", "hello.py")]
    rebuilt = console_api.session_snapshot(slug)["snapshot"]["messages"][0]["content"]
    assert rebuilt[0]["text"] == "what is in these?"
    assert rebuilt[1] == {"type": "image", "mediaType": "image/png", "data": image["data"],
                          "name": "shot.png", "occurredAt": rebuilt[1]["occurredAt"]}
    assert rebuilt[2]["type"] == "text" and "hello.py" in rebuilt[2]["text"]
    # and the live ring carries them too
    user_events = [e for e in console_api.session_events(slug, after=0)["events"] if e["type"] == "user"]
    assert user_events[0]["attachments"][0]["name"] == "shot.png"


def test_a_console_chat_on_a_no_vision_leader_degrades_the_picture(isolated_console, monkeypatch):
    """The console wires the turn to the leader's vision answer (config/model): a
    no-vision leader gets the labeled note, the picture never leaves the box, and the
    operator is told once that the picture was not read."""
    slug = _chat()
    monkeypatch.setattr(console_api, "_chat_leader_vision", lambda: False)
    seen = _script(monkeypatch, [FINAL])
    console_api.session_message(slug, {"text": "what is in these?", "attachments": [
        {"kind": "image", "value": PNG_DATA_URL, "name": "shot.png"},
    ]})
    _settle(slug)

    user = seen[0][-1]
    assert all(block.get("type") != "image" for block in user["content"])
    assert "[an image was attached: shot.png]" in user["content"][1]["text"]
    says = [
        json.loads(line) for line in (console_api._eng_dir(slug) / "events.jsonl").read_text().splitlines()
        if json.loads(line).get("phase") == "say"
    ]
    assert len(says) == 1 and "can't read images" in says[0]["content"] and "shot.png" in says[0]["content"]


def test_a_console_chat_on_a_vision_leader_still_sends_the_block(isolated_console, monkeypatch):
    slug = _chat()
    monkeypatch.setattr(console_api, "_chat_leader_vision", lambda: True)
    seen = _script(monkeypatch, [FINAL])
    console_api.session_message(slug, {"text": "what is in these?", "attachments": [
        {"kind": "image", "value": PNG_DATA_URL, "name": "shot.png"},
    ]})
    _settle(slug)
    assert seen[0][-1]["content"][1]["type"] == "image"


def test_the_leader_vision_probe_asks_about_the_model_generate_would_call(isolated_console, monkeypatch):
    """A silent config is not an unknown model: generate() falls back to its branch
    default, and the probe must degrade on THAT — deepseek's default is text-only."""
    from suijin.modules.platform.lib import config_loader as config_loader_module
    from suijin.modules.providers.lib import model_meta as model_meta_module

    monkeypatch.setattr(config_loader_module, "load_env", lambda: None)
    monkeypatch.setattr(
        model_meta_module,
        "_catalog",
        lambda: {
            "providers": {
                "deepseek": {"models": {"deepseek-v4-flash": {"input_modalities": ["text"]}}},
                "zai": {"models": {"glm-5.3": {"input_modalities": ["text", "image"]}}},
            }
        },
    )
    monkeypatch.setattr(config_loader_module, "load_config", lambda: {"provider": "deepseek"})
    assert console_api._chat_leader_vision() is False
    monkeypatch.setattr(config_loader_module, "load_config", lambda: {"provider": "zai", "zai_model": "glm-5.3"})
    assert console_api._chat_leader_vision() is True
    monkeypatch.setattr(config_loader_module, "load_config", lambda: {"provider": "zai", "model": "deepseek:deepseek-v4-flash"})
    assert console_api._chat_leader_vision() is False  # the model's own prefix is authoritative


@pytest.mark.parametrize("attachments, needle", [
    ([{"kind": "video", "value": "x"}], "kind must be image, text, url or path"),
    ([{"kind": "text", "value": ""}], "empty value"),
    ([{"kind": "image", "value": "not a data url"}], "image must be a base64 data URL"),
    ([{"kind": "image", "value": "data:image/svg+xml;base64,PHN2Zz4="}], "image must be a base64 data URL"),
    ([{"kind": "text", "value": "x" * (chat_operator.CHAT_ATTACHMENT_ITEM_CAP + 1)}], "too large"),
])
def test_attachments_a_client_must_not_send_are_refused_with_a_clear_error(
    isolated_console, seen_attachments, attachments, needle
):
    slug = _chat()
    with pytest.raises(console_api.HTTPException) as refused:
        console_api.session_message(slug, {"text": "hi", "attachments": attachments})
    assert refused.value.status_code == 400
    assert needle in refused.value.detail
    # nothing was journaled and no turn ran
    path = console_api._eng_dir(slug) / "events.jsonl"
    kinds = [json.loads(line)["kind"] for line in path.read_text().splitlines() if line.strip()] if path.exists() else []
    assert kinds == []
    assert slug not in console_api._chat_running
    assert seen_attachments == []


def test_too_many_attachments_are_refused(isolated_console, seen_attachments):
    slug = _chat()
    eleven = [{"kind": "text", "value": f"file {n}", "name": f"f{n}.txt"} for n in range(11)]
    with pytest.raises(console_api.HTTPException) as refused:
        console_api.session_message(slug, {"text": "hi", "attachments": eleven})
    assert refused.value.status_code == 400 and "at most 10" in refused.value.detail
    assert seen_attachments == []


def test_a_missing_or_malformed_attachments_field_behaves_exactly_as_before(isolated_console, monkeypatch):
    slug = _chat()
    seen = _script(monkeypatch, [FINAL, FINAL])
    console_api.session_message(slug, {"text": "no field"})
    _settle(slug)
    console_api.session_message(slug, {"text": "not a list", "attachments": "oops"})
    _settle(slug)
    # plain text in, plain text out: no attachments block, no error
    assert seen[0][-1] == {"role": "user", "content": "no field"}
    assert seen[1][-1] == {"role": "user", "content": "not a list"}
    assert _attachments_records(slug) == []
    errors = [e for e in console_api.session_events(slug, after=0)["events"] if e["type"] == "error"]
    assert errors == []


def test_stop_ends_the_turn_after_its_current_step_and_touches_no_agent(isolated_console, monkeypatch):
    slug = _chat()

    def stop_during_the_first_call(_n):
        console_api.session_action(slug, "pause", {})

    seen = _script(monkeypatch, [TOOL_STEP, FINAL], on_call=stop_during_the_first_call)
    console_api.session_message(slug, {"text": "go on"})
    _settle(slug)
    assert len(seen) == 1  # the model was never asked for a second step
    assert _record_kinds(slug)[-1] == "tool.result"
    assert console_api._desk_session(slug)["status"] == "idle"
    assert [topic for topic, _ in isolated_console.published] == []
    notices = [
        event["text"] for event in console_api.session_events(slug, after=0)["events"] if event["type"] == "notice"
    ]
    assert notices == ["stopped — send a message to continue"]


def test_a_queued_message_keeps_its_attachments_when_the_turn_reads_it(isolated_console, monkeypatch):
    slug = _chat()

    def send_during_the_first_call(call):
        if call == 1:
            console_api.session_message(slug, {"text": "and this file?", "attachments": [
                {"kind": "text", "value": "queued = True\n", "name": "queued.py"},
            ]})

    seen = _script(monkeypatch, [TOOL_STEP, FINAL], on_call=send_during_the_first_call)
    console_api.session_message(slug, {"text": "what is running?"})
    _settle(slug)
    interjection = seen[1][-1]
    assert interjection["role"] == "user" and isinstance(interjection["content"], list)
    assert "and this file?" in interjection["content"][0]["text"]
    assert "[attached file: queued.py]" in interjection["content"][1]["text"]
    # journaled as read, attachments with it
    assert [r["attachments"][0]["name"] for r in _attachments_records(slug)] == ["queued.py"]


def test_a_message_sent_while_the_turn_works_is_read_before_the_next_step(isolated_console, monkeypatch):
    slug = _chat()

    def send_during_the_first_call(call):
        if call == 1:  # once, while the first step is in flight
            console_api.session_message(slug, {"text": "and the findings?"})

    seen = _script(monkeypatch, [TOOL_STEP, FINAL], on_call=send_during_the_first_call)
    console_api.session_message(slug, {"text": "what is running?"})
    _settle(slug)
    assert len(seen) == 2  # one turn answered both — no second turn was started
    last_user = [m for m in seen[1] if m["role"] == "user"][-1]
    assert "and the findings?" in last_user["content"]
    assert _record_kinds(slug).count("user.message") == 2
    assert threading.active_count() == 1 or not any(t.name == f"chat-{slug}" for t in threading.enumerate())


def test_a_model_failure_is_shown_to_the_operator_and_the_session_goes_idle(isolated_console, monkeypatch):
    slug = _chat()
    # A HARD config error ends the turn (no auto-homing of failures: transport-class
    # errors retry per the operator cadence — covered by the retry tests — but an
    # invalid key can never succeed by retrying, so it reports and goes idle).
    _script(monkeypatch, ["Error: Invalid Z.ai API Key"])
    console_api.session_message(slug, {"text": "hi"})
    _settle(slug)
    events = console_api.session_events(slug, after=0)["events"]
    assert events[-1]["type"] == "error" and "Key" in events[-1]["message"]
    assert console_api._desk_session(slug)["status"] == "idle"


def test_delete_forgets_the_chat(isolated_console, monkeypatch):
    slug = _chat()
    _script(monkeypatch, [FINAL])
    console_api.session_message(slug, {"text": "hi"})
    _settle(slug)
    assert console_api._chat_streamed.get(slug)
    console_api.session_close(slug)
    assert slug not in console_api._chat_streamed and slug not in console_api._chat_queue


def test_a_deleted_name_can_be_used_again(isolated_console, monkeypatch):
    """Found while re-running a journey (2026-11-27): a deleted name stayed in the resurrect guard
    forever, so sending the same first message again made a session that was never listed — and,
    for an engagement, never started."""
    first = _chat("hello again")
    console_api.session_close(first)
    assert first in console_api._deleted_sessions

    # DELETED IS DELETED (operator 2026-12-05): no 409, no reopening — the resubmission gets
    # a fresh session with a clean journal under the same name.
    again = console_api.sessions_create({"title": "hello again", "kind": "chat"})["session"]
    assert again["id"] == first  # the slug is free again; the fresh session owns it
    meta = console_api._session_engagement_meta(again)
    assert meta.get("name", "hello again") == "hello again"  # placeholder until the AI names it
    assert console_api._eng_dir(first).exists()  # recreated: same name, clean journal

    # once the storm has passed, the same name is a normal new chat
    monkeypatch.setattr(console_api, "_deleted_at", {first: time.time() - 60})
    again = console_api.sessions_create({"title": "hello again", "kind": "chat"})["session"]
    assert again["id"] == first and first not in console_api._deleted_sessions
    assert first in [session["id"] for session in console_api.sessions_list()["sessions"]]
    _script(monkeypatch, [FINAL])
    console_api.session_message(first, {"text": "hi"})
    _settle(first)
    assert _record_kinds(first)[-1] == "assistant.message"


# ── the operator tools ──────────────────────────────────────────────────────────────────────


def test_start_engagement_creates_an_engagement_that_hunts(isolated_console):
    result = console_api._chat_tool(
        "some-chat",
        "start_engagement",
        {"mission": "Recon example.com, read-only", "target": "example.com", "permissions": "recon", "mode": "vdp"},
    )
    assert result["ok"] is True and result["path"] == f"/chats/{result['session_id']}"
    for _ in range(50):  # the hunt spawns on a thread; identity runs first, then the spawn
        if isolated_console.hunts:
            break
        time.sleep(0.02)
    assert len(isolated_console.hunts) == 1
    new = console_api._desk_session(result["session_id"])
    assert new["kind"] == "engagement" and new["targetKey"] == "example.com"
    meta = json.loads((isolated_console.ws / "engagements" / result["session_id"] / "engagement.json").read_text())
    assert meta["permissions"] == "recon" and meta["mode"] == "vdp"


def test_start_engagement_refuses_what_it_cannot_run(isolated_console):
    assert console_api._chat_tool("c", "start_engagement", {"mission": "  "}).startswith(
        "Error: start_engagement needs a mission"
    )
    pentest = console_api._chat_tool("c", "start_engagement", {"mission": "test everything", "mode": "pentest"})
    assert pentest.startswith("Error:") and "scope document" in pentest
    assert isolated_console.hunts == []


def test_doctor_summarises_the_health_check(isolated_console):
    result = console_api._chat_tool("c", "suijin_doctor", {})
    assert result["ok"] is False
    assert result["verified"] == ["Provider One"] and result["failing"] == ["Provider Two"]
    assert [p["provider"] for p in result["providers"]] == ["Provider One", "Provider Two"]  # only the ones with a key
    assert result["coordinator_running"] is False
    assert result["summary"] == "1 verified, 1 failing, 0 saved; coordinator not running"


def test_any_other_tool_goes_through_the_dispatch_door(isolated_console, monkeypatch):
    from suijin.modules.tools.lib import dispatch

    calls = []
    monkeypatch.setattr(
        dispatch, "route_tool", lambda name, args, config=None: calls.append((name, args, config)) or "tool output"
    )
    assert console_api._chat_tool("c", "mesh_status", {"a": 1}) == "tool output"
    assert calls == [("mesh_status", {"a": 1}, {})]


def test_a_finished_chat_job_journals_its_result_and_stores_it(isolated_console, monkeypatch):
    """THE JOB PATH (operator 2026-12-09): a job-gated tool answers "job <id>" at once and its
    result reaches the model ONLY through the journaled tool.result plus the _CHAT_JOBS store —
    a finished job that lands in neither is a result the chat silently loses (field 2026-12-12:
    CHAT_RECORD_CAP was never imported, the suppress hid the NameError, and both writes died)."""
    from suijin.modules.tools.lib import dispatch

    def _slow_fake(name, args, config=None):
        time.sleep(0.3)  # genuinely slow: the gate (0.05s below) must trip — the sync path restored 2026-12-13 answers fast fakes directly
        return "job tool output"

    monkeypatch.setattr(dispatch, "route_tool", _slow_fake)
    monkeypatch.setattr(console_api, "_CHAT_JOB_GATE_S", 0.05)
    monkeypatch.setattr(console_api, "_CHAT_JOBS", {})
    slug = _chat("job chat")
    reply = console_api._chat_tool(slug, "nmap_scan", {"target": "example.com"})
    assert reply.startswith("Tool has become a job")
    deadline = time.time() + 2
    while time.time() < deadline and not console_api._CHAT_JOBS:
        time.sleep(0.01)
    records = [
        json.loads(line)
        for line in (console_api._eng_dir(slug) / "events.jsonl").read_text().splitlines()
        if line.strip()
    ]
    kinds = [record["kind"] for record in records]
    assert "tool.result" in kinds, f"the finished job never journaled its result — kinds: {kinds}"
    result_record = next(record for record in records if record["kind"] == "tool.result")
    assert result_record["name"] == "nmap_scan" and result_record["output"] == "job tool output"
    stored = [job for job in console_api._CHAT_JOBS.values() if job["name"] == "nmap_scan"]
    assert stored and stored[0]["state"] == "done" and stored[0]["text"] == "job tool output", (
        "the finished job never reached the _CHAT_JOBS store the jobs command reads"
    )


# ── the prompt's facts ──────────────────────────────────────────────────────────────────────


def test_the_state_note_reports_sessions_findings_and_attached_files(isolated_console, monkeypatch):
    slug = _chat("first chat")
    db = sqlite3.connect(str(isolated_console.ws / "swarm" / "swarm.db"))
    db.executemany(
        "INSERT INTO findings_v2 (id, severity) VALUES (?, ?)", [("f1", "high"), ("f2", "medium"), ("f3", "medium")]
    )
    db.commit()
    db.close()
    note = console_api._chat_state_note(slug)
    assert "test/leader" in note
    assert "- engagements: none" in note
    assert "- chats (this one included): 1" in note
    assert "- findings catalogued: 3 (medium 2, high 1)" in note
    assert "attached" not in note

    # a file attached on the landing is recorded the way the upload route records it
    inbox = isolated_console.ws / "engagements" / slug / "inbox"
    inbox.mkdir(exist_ok=True)  # the session now creates the inbox itself
    (inbox / "scope.md").write_text("# scope")
    meta_path = isolated_console.ws / "engagements" / slug / "engagement.json"
    meta = json.loads(meta_path.read_text())
    meta.update(files=["scope.md"], inbox=str(inbox))
    meta_path.write_text(json.dumps(meta))
    note = console_api._chat_state_note(slug)
    assert f"- files the operator attached to this chat (in {inbox}; read them with read_file): scope.md" in note


def test_the_tool_listing_is_the_plain_list_without_the_hunt_doctrine(monkeypatch):
    from suijin.modules.tools.lib import dispatch

    catalog = (
        "## HOW TO CALL ANY TOOL (read this first)\n"
        "##  MANDATORY TOOLS — Use These Every Turn\n- **write_note** — MANDATORY after EVERY action\n"
        "## ALL AVAILABLE TOOLS (complete — one line each)\n- http_request(method, url) — Make an HTTP request.\n"
        "## PACK GUIDES\nstuff"
    )
    monkeypatch.setattr(dispatch, "get_tool_catalog", lambda: catalog)
    monkeypatch.setattr(console_api, "_chat_catalog_cache", {"at": 0.0, "text": ""})
    listing = console_api._chat_tool_listing()
    assert listing.startswith("## ALL AVAILABLE TOOLS") and "http_request(method, url)" in listing
    assert "MANDATORY" not in listing and "PACK GUIDES" not in listing
    assert console_api._chat_tool_listing() is listing  # cached


def test_engagements_still_lazy_spawn_their_hunt(isolated_console, monkeypatch):
    created = console_api.sessions_create({"title": "recon example.com"})["session"]
    monkeypatch.setattr(lifecycle.time, "sleep", lambda seconds: None)
    console_api.session_message(created["id"], {"text": "go"})
    for _ in range(50):
        if isolated_console.hunts:
            break
        threading.Event().wait(0.02)
    assert len(isolated_console.hunts) == 1 and "recon example.com" in isolated_console.hunts[0]["mission"]


# ── delete while answering ──────────────────────────────────────────────────────────────────


def test_a_deleted_chat_stops_outputting_even_from_the_call_it_was_in(isolated_console, monkeypatch):
    """Seen live (2026-11-28): a chat was deleted while it was answering; its turn, still inside the
    model call, went on emitting into a fresh ring under the same session id — and the next chat of
    that name opened on the dead chat's reasoning and reply."""
    release, entered = threading.Event(), threading.Event()

    def generate(session, messages, on_delta):
        entered.set()
        release.wait(5)  # a model call still in flight when Delete lands
        if on_delta:
            on_delta("reasoning", "the deleted chat is still thinking")
        return FINAL

    monkeypatch.setattr(console_api, "_chat_generate", generate)
    first = console_api.sessions_create({"title": "Same first message", "kind": "chat"})["session"]["id"]
    console_api.session_message(first, {"text": "Same first message"})
    assert entered.wait(5)
    console_api.session_close(first)
    assert first not in console_api._rings
    release.set()
    _settle(first)
    time.sleep(0.2)
    assert first not in console_api._rings and first not in console_api._seqs  # nothing refilled them
    assert not (isolated_console.ws / "engagements" / first).exists()  # …nor its folder


def test_a_new_chat_never_inherits_the_events_of_a_deleted_one_of_the_same_name(isolated_console, monkeypatch):
    """Whatever left a ring behind under a name, a session made anew starts clean."""
    from collections import deque

    console_api._rings["same-first-message"] = deque(
        [{"type": "reasoning-delta", "sequence": 1, "text": "a dead chat's thought"}], maxlen=console_api.MAX_RING
    )
    console_api._seqs["same-first-message"] = 1
    _script(monkeypatch, [FINAL])
    made = console_api.sessions_create({"title": "Same first message", "kind": "chat"})["session"]
    assert made["id"] == "same-first-message"
    assert console_api.session_snapshot(made["id"])["snapshot"]["events"] == []  # nothing of the old one
    console_api.session_message(made["id"], {"text": "Same first message"})
    _settle(made["id"])
    kinds = [event["type"] for event in console_api.session_snapshot(made["id"])["snapshot"]["events"]]
    assert kinds[0] == "user" and "a dead chat's thought" not in str(list(console_api._rings[made["id"]]))


def test_a_deleted_turn_winding_down_does_not_tear_down_the_chat_made_again_under_its_name(
    isolated_console, monkeypatch
):
    """The same race, the other half: the old turn's closing block used to clear the session's
    "running" mark and cancel flag — the new chat's, by then."""
    release, entered = threading.Event(), threading.Event()

    def first_generate(session, messages, on_delta):
        entered.set()
        release.wait(5)
        return FINAL

    monkeypatch.setattr(console_api, "_chat_generate", first_generate)
    first = console_api.sessions_create({"title": "Same first message", "kind": "chat"})["session"]["id"]
    console_api.session_message(first, {"text": "Same first message"})
    assert entered.wait(5)
    console_api.session_close(first)
    console_api._deleted_sessions.discard(first)  # the guard has expired
    console_api._recent_sessions.pop(first, None)
    monkeypatch.setattr(console_api, "_chat_generate", lambda session, messages, on_delta: FINAL)
    second = console_api.sessions_create({"title": "Same first message", "kind": "chat"})["session"]["id"]
    assert second == first  # the same words make the same session
    console_api.session_message(second, {"text": "Same first message"})
    release.set()  # the deleted turn now winds down, after the new one started
    _settle(second)
    kinds = _record_kinds(second)
    assert kinds[0] == "user.message" and kinds[-1] == "assistant.message", kinds
    events = [event["type"] for event in console_api.session_snapshot(second)["snapshot"]["events"]]
    assert events.count("user") == 1 and "assistant-delta" in events, events


# ── the reply survives broken JSON ──────────────────────────────────────────────────────────


def test_a_broken_decision_still_yields_the_reply():
    """Seen live 2026-11-28: the model left an unescaped quote inside its thought, the strict
    parse refused the whole object, and the operator's answer rendered as one raw JSON blob."""
    from suijin.server.web.chat_operator import parse_step

    blob = (
        '{"thThe state block already told me: no engagements.", '
        '"reply": "Nothing is running right now:\\n\\n**Engagements**\\n- none active", '
        '"action": "done"}'
    )
    step = parse_step(blob)
    assert step["action"] == "done"
    assert step["reply"].startswith("Nothing is running right now:")
    assert "**Engagements**" in step["reply"] and "\n" in step["reply"]


def test_prose_stays_prose_and_tools_survive_salvage():
    from suijin.server.web.chat_operator import parse_step

    prose = parse_step("Just a plain sentence, no JSON.")
    assert prose["reply"] == "Just a plain sentence, no JSON." and prose["action"] == "done"
    tool = parse_step(
        '{"thBroken "quote here", "reply": "Checking the swarm…", '
        '"action": "use_tool", "tool_name": "local_sys_info", "tool_args": {}}'
    )
    assert tool["action"] == "use_tool" and tool["tool_name"] == "local_sys_info"
    assert tool["reply"] == "Checking the swarm…"


# ── the composer's model pick rides the next turn (operator 2026-12-13) ────────────────────


def test_the_composers_runtime_pick_reaches_the_next_generate_call(isolated_console, monkeypatch):
    """The shared picker's runtime envelope must change what the next turn's generate call
    runs: stored on the session, overlaid onto the routed tier config, captured here."""
    import suijin.modules.platform.lib.config_loader as config_loader
    import suijin.modules.providers.lib as providers_lib

    slug = _chat()
    result = console_api.session_config(
        slug, {"runtime": {"providerId": "deepseek", "model": "deepseek-v4-flash", "reasoningEffort": "high"}}
    )
    assert "session" in result
    meta = json.loads((isolated_console.ws / "engagements" / slug / "engagement.json").read_text())
    assert meta["runtime_pick"] == {"providerId": "deepseek", "model": "deepseek-v4-flash", "effort": "high"}

    captured: dict = {}

    def fake_generate(messages, cfg, on_delta=None):
        captured["cfg"] = cfg
        return FINAL

    monkeypatch.setattr(providers_lib, "generate", fake_generate)
    monkeypatch.setattr(config_loader, "load_config", lambda: {"provider": "zai", "model_1": "glm-5.3"})
    monkeypatch.setattr(config_loader, "load_env", lambda: None)

    console_api.session_message(slug, {"text": "switch brains"})
    _settle(slug)
    assert captured["cfg"]["provider"] == "deepseek"
    assert captured["cfg"]["deepseek_model"] == "deepseek-v4-flash"
    assert captured["cfg"]["intelligence"] == "high"


def test_an_effort_the_model_refuses_answers_with_the_providers_sentence(isolated_console):
    """The session pick validates effort like the global runtime PATCH does — the composer
    shows the refusal, nothing is stored, and the turn keeps the previous brain."""
    slug = _chat()
    console_api.session_config(slug, {"runtime": {"providerId": "deepseek", "model": "deepseek-v4-flash"}})
    refused = console_api.session_config(
        slug, {"runtime": {"providerId": "deepseek", "model": "deepseek-v4-flash", "reasoningEffort": "ultracode"}}
    )
    assert refused.status_code == 400
    assert "accepts" in refused.body.decode() or "accepts" in getattr(refused, "body", b"").decode()
    meta = json.loads((isolated_console.ws / "engagements" / slug / "engagement.json").read_text())
    assert meta["runtime_pick"]["effort"] == ""


def test_a_model_switch_never_persists_an_invalid_carried_effort(isolated_console, monkeypatch):
    """Tester bug 2026-12-13: ultracode was reachable on the previous model; switching to a
    model that refuses it silently persisted the invalid pair. A model change revalidates
    the carried effort — invalid means it resets to the model's default (""), never persists."""
    import suijin.modules.providers.lib.model_meta as model_meta_module

    levels = {
        "zai": {"glm-5.3": ["low", "medium", "high", "max", "ultracode"]},
        "deepseek": {"deepseek-v4-flash": ["low", "medium", "high"]},
    }
    monkeypatch.setattr(model_meta_module, "supported_effort_levels", lambda provider, model, cfg=None: levels.get(str(provider), {}).get(str(model), []))
    slug = _chat()
    console_api.session_config(slug, {"runtime": {"providerId": "zai", "model": "glm-5.3", "reasoningEffort": "ultracode"}})
    meta = json.loads((isolated_console.ws / "engagements" / slug / "engagement.json").read_text())
    assert meta["runtime_pick"] == {"providerId": "zai", "model": "glm-5.3", "effort": "ultracode"}  # the valid pair kept
    console_api.session_config(slug, {"runtime": {"providerId": "deepseek", "model": "deepseek-v4-flash"}})
    meta = json.loads((isolated_console.ws / "engagements" / slug / "engagement.json").read_text())
    assert meta["runtime_pick"]["model"] == "deepseek-v4-flash"
    assert meta["runtime_pick"]["effort"] == ""  # the invalid carried effort never persists


def test_a_streamed_thinking_block_journals_its_real_span(isolated_console, monkeypatch):
    """The reasoning record carries started/ended stamps — the reloaded transcript shows the
    REAL thinking span instead of inventing 0.1s (operator 2026-12-13)."""
    slug = _chat()

    def generate(session, messages, on_delta):
        on_delta("reasoning", "thinking one")
        time.sleep(0.01)
        on_delta("reasoning", "thinking two")
        return FINAL

    monkeypatch.setattr(console_api, "_chat_generate", generate)
    console_api.session_message(slug, {"text": "think, then answer"})
    _settle(slug)
    path = console_api._eng_dir(slug) / "events.jsonl"
    records = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    thoughts = [r for r in records if r.get("kind") == "assistant.reasoning"]
    assert thoughts, records
    thought = thoughts[0]
    assert thought["started"] and thought["ended"] and thought["ended"] >= thought["started"]
    # The shaped ring carries BOTH the live deltas (occurredAt only) and the record with
    # the real span — the record is what a RELOADED printer reads, stamps included.
    events = console_api.session_events(slug, after=0)["events"]
    reasoning = [e for e in events if e["type"] == "reasoning-delta"]
    assert reasoning, events
    with_stamps = [e for e in reasoning if e.get("started") and e.get("ended")]
    assert with_stamps, reasoning
    assert with_stamps[0]["occurredAt"]


# ── chat search: GET /api/console/search (operator 2026-12-13) ─────────────────────────────


def test_search_finds_a_chat_by_title(isolated_console):
    _chat("billing dispute walkthrough")
    _chat("unrelated hunt")
    page = console_api.console_search("billing")
    assert [r["id"] for r in page["results"]] == ["billing-dispute-walkthrough"]
    assert page["results"][0]["title"] == "billing dispute walkthrough"
    assert page["results"][0]["matchStart"] is None  # a title hit carries no content snippet


def test_search_finds_a_word_deep_in_a_chat(isolated_console, monkeypatch):
    slug = _chat("long hunt")
    log = console_api._chat_log(slug)
    log.append("user.message", content="kickoff")
    filler = "recon noise " * 400
    log.append("assistant.message", content=filler, phase="final")
    log.append("assistant.message", content="the sso-bypass worked on the staging portal", phase="final")
    log.flush()  # the journal flush-batches (~50ms); a reader must never miss the tail
    page = console_api.console_search("sso-bypass")
    assert len(page["results"]) == 1 and page["results"][0]["id"] == slug
    hit = page["results"][0]
    assert hit["matchStart"] is not None and hit["matchEnd"] > hit["matchStart"]
    assert "sso-bypass" in hit["preview"][hit["matchStart"]:hit["matchEnd"]].lower()


def test_search_terms_are_all_required(isolated_console):
    _chat("payment portal review")
    log = console_api._chat_log("payment-portal-review")
    log.append("user.message", content="check the checkout flow")
    log.flush()  # the journal flush-batches (~50ms)
    assert console_api.console_search("payment checkout")["results"]
    assert console_api.console_search("payment nonexistent")["results"] == []


def test_search_no_match_is_an_empty_page(isolated_console):
    _chat("quiet chat")
    page = console_api.console_search("zzznotfoundzzz")
    assert page["results"] == [] and page["hasMore"] is False and page["nextOffset"] is None


def test_search_caps_results_and_pages(isolated_console):
    for n in range(5):
        _chat(f"cap target {n}")
    page = console_api.console_search("cap target", limit=2)
    assert len(page["results"]) == 2 and page["hasMore"] is True and page["nextOffset"] == 2
    rest = console_api.console_search("cap target", limit=50, offset=2)
    assert len(rest["results"]) == 3 and rest["hasMore"] is False


def test_search_orders_by_recency(isolated_console):
    _chat("recency alpha")
    time.sleep(0.05)
    _chat("recency beta")
    page = console_api.console_search("recency")
    assert [r["title"] for r in page["results"]] == ["recency beta", "recency alpha"]


def test_search_empty_query_is_a_clean_recent_page(isolated_console):
    _chat("recent one")
    page = console_api.console_search("")
    assert "results" in page and "hasMore" in page  # bounded recent page, never a crash
    assert all(r["matchStart"] is None for r in page["results"])


def test_search_limit_is_capped(isolated_console):
    page = console_api.console_search("anything", limit=5000)
    assert page["limit"] <= 50


# ── uploads: the endpoint, the ids on the message, read_attachment, the notification ─────
# (UPLOADS-BOXES-PLAN phase 1; the store itself is pinned in test_uploads.py)


def _upload_png():

    from suijin.tests.server.test_console_chat_mode import PNG_DATA_URL

    return PNG_DATA_URL.split(",", 1)[1]


def test_the_upload_endpoint_stores_files_and_returns_ids(isolated_console):
    slug = _chat()
    result = console_api.session_uploads(slug, {"files": [
        {"name": "shot.png", "mime": "image/png", "content": _upload_png()},
        {"name": "notes.txt", "mime": "text/plain", "content": "aGVsbG8="},
    ]})
    assert [f["kind"] for f in result["files"]] == ["image", "text"]
    assert all(re.match(r"^[a-z0-9-]+-[0-9a-f]{8}(-\d+)?$", f["id"]) for f in result["files"])
    assert [f["name"] for f in result["files"]] == ["shot.png", "notes.txt"]
    from suijin.server.platform.lib.workspace import WORKSPACE_DIR

    manifest = json.loads((WORKSPACE_DIR / "uploads" / "manifest.json").read_text())
    assert {f["id"] for f in result["files"]} <= set(manifest)


def test_the_upload_endpoint_refuses_a_bad_batch_with_a_sentence(isolated_console):
    slug = _chat()
    eleven = [{"name": f"f{i}.txt", "content": "eA=="} for i in range(11)]
    refused = console_api.session_uploads(slug, {"files": eleven})
    assert refused.status_code == 400 and "10" in json.loads(refused.body)["error"]
    bad_b64 = console_api.session_uploads(slug, {"files": [{"name": "x.txt", "content": "not base64!"}]})
    assert bad_b64.status_code == 400 and "base64" in json.loads(bad_b64.body)["error"]
    traversal = console_api.session_uploads(slug, {"files": [{"name": "../x.txt", "content": "eA=="}]})
    assert traversal.status_code == 400 and "traversal" in json.loads(traversal.body)["error"]
    missing = console_api.session_uploads("no-such-chat", {"files": [{"name": "x.txt", "content": "eA=="}]})
    assert missing.status_code == 404


def test_read_attachment_round_trips_through_the_chat_tool(isolated_console, monkeypatch):
    from suijin.server.platform.lib import uploads

    slug = _chat()
    monkeypatch.setattr(console_api, "_chat_leader_vision", lambda: True)
    row = uploads.save("hello.py", "text/x-python", b"print('hi')\n", scope=slug)
    out = console_api._chat_tool(slug, "read_attachment", {"id": row["id"]})
    assert "hello.py" in out and "print('hi')" in out
    missing = console_api._chat_tool(slug, "read_attachment", {"id": "nope-00000000"})
    assert missing.startswith("Error:") and "nope-00000000" in missing


def test_read_attachment_image_is_a_block_for_a_vision_model_and_a_note_for_a_text_model(isolated_console, monkeypatch):
    from suijin.server.platform.lib import uploads

    slug = _chat()
    row = uploads.save("shot.png", "image/png", base64.b64decode(_upload_png()), scope=slug)
    monkeypatch.setattr(console_api, "_chat_leader_vision", lambda: True)
    block = console_api._chat_tool(slug, "read_attachment", {"id": row["id"]})
    assert isinstance(block, dict) and block["type"] == "image" and block["mediaType"] == "image/png"
    monkeypatch.setattr(console_api, "_chat_leader_vision", lambda: False)
    note = console_api._chat_tool(slug, "read_attachment", {"id": row["id"]})
    assert isinstance(note, str) and "shot.png" in note and "image" in note


def test_the_upload_notification_reaches_the_next_turn_once(isolated_console, monkeypatch):
    from suijin.server.platform.lib import uploads

    slug = _chat()
    row = uploads.save("a.txt", "text/plain", b"a", scope=slug)
    seen = _script(monkeypatch, [FINAL])
    console_api.session_message(slug, {"text": "thanks"})
    _settle(slug)
    contexts = [m["content"] for m in seen[0] if isinstance(m.get("content"), str)]
    note = [c for c in contexts if "Operator has uploaded the following attachments" in c]
    assert len(note) == 1 and row["id"] in note[0]
    # delivered once: the next turn has no notification
    seen2 = _script(monkeypatch, [FINAL])
    console_api.session_message(slug, {"text": "and again"})
    _settle(slug)
    assert not any("Operator has uploaded" in str(m.get("content")) for m in seen2[0])


def test_the_general_mesh_notification_reaches_the_next_turn_once(isolated_console, monkeypatch):
    """A mesh message or DM queues a general backend note for the recipient's
    next turn (UPLOADS-BOXES-PLAN phase 3) — one block, delivered once."""
    from suijin.server.platform.lib import uploads

    slug = _chat()
    uploads.queue_general(slug, "mesh: a message arrived in swarm:s-1 from operator (msg m-42) — read it with read_mesh.")
    seen = _script(monkeypatch, [FINAL])
    console_api.session_message(slug, {"text": "thanks"})
    _settle(slug)
    notes = [m["content"] for m in seen[0] if isinstance(m.get("content"), str) and "mesh: a message arrived" in str(m.get("content"))]
    assert len(notes) == 1 and "m-42" in notes[0]
    seen2 = _script(monkeypatch, [FINAL])
    console_api.session_message(slug, {"text": "and again"})
    _settle(slug)
    assert not any("mesh: a message arrived" in str(m.get("content")) for m in seen2[0])
