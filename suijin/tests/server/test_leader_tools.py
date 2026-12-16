"""The leader-only swarm tools: registered to the LEADER role, refused everywhere else.

The leader is a chat whose tool set is the LEADER role's alone. Every one of the
operator-approved tools must refuse any other identity (an operator chat, a
worker agent, an unknown session) with a sentence - no contamination - and do
its real job on the leader's existing command gate (one gate, no private side
effects). The mesh and spawner are faked; nothing here starts a real agent.
"""

from __future__ import annotations

import json

import pytest

from suijin.server.web import console_api


@pytest.fixture()
def leader(tmp_path, monkeypatch):
    """A leader session for a freshly defined swarm on a temp workspace."""
    ws = tmp_path / ".suijin"
    (ws / "engagements").mkdir(parents=True)
    (ws / "swarm").mkdir()
    monkeypatch.setattr(console_api, "_ws", lambda: ws)
    monkeypatch.setattr(console_api, "_swarm_db", lambda: ws / "swarm" / "swarm.db")
    # the registry's own db path (registry.create seeds the population there);
    # the schema is the coordinator's, which a real home already has at define time
    import sqlite3

    from suijin.server.swarm import coordinator

    monkeypatch.setattr(coordinator, "swarm_db_path", lambda: ws / "swarm" / "swarm.db")
    db = sqlite3.connect(str(ws / "swarm" / "swarm.db"))
    db.execute("CREATE TABLE agents (id TEXT PRIMARY KEY, swarm TEXT, status TEXT, current_intent TEXT, last_heartbeat REAL)")
    db.execute("CREATE TABLE intents (id TEXT PRIMARY KEY, swarm TEXT, state TEXT)")
    db.commit()
    db.close()
    monkeypatch.setattr(console_api, "_publish", lambda topic, payload: True)
    monkeypatch.setattr(console_api, "_bus", lambda: None)
    from suijin.server.swarm import registry

    monkeypatch.setattr(registry, "targets_root", lambda: tmp_path / "Targets")
    definition = registry.create("example.com", "leader tools demo", host_n=1, brain={"time_limit": "1h"})
    from suijin.server.swarm import hunt_clock

    definition["clock"] = hunt_clock.arm({"time_limit": "1h"}, now=9999990000)
    definition["status"] = "running"
    registry.save(definition)
    # a spawned agent's row (the coordinator writes it at spawn; here one is seeded)
    db = sqlite3.connect(str(ws / "swarm" / "swarm.db"))
    db.execute("INSERT INTO agents VALUES ('agent-0001-host', ?, 'active', 'map', 9999999999)", (definition["id"],))
    db.commit()
    db.close()
    return f"leader-{definition['id']}"


LEADER_ONLY = (
    "swarm_message", "swarm_broadcast", "spawn_agent", "stop_agent", "read_agent",
    "swarm_status", "pause_swarm", "resume_swarm", "extend_clock", "file_finding",
)


# ── the role gate: no contamination ─────────────────────────────────────────


@pytest.mark.parametrize("tool", LEADER_ONLY)
@pytest.mark.parametrize("identity", ["operator-chat", "agent-0001-host", "unknown-session"])
def test_a_non_leader_identity_is_refused(leader, tool, identity):
    out = console_api._chat_tool(identity, tool, {"agent_id": "agent-0001-host", "text": "x", "id": "m1"})
    text = out if isinstance(out, str) else json.dumps(out)
    assert "leader" in text.lower() and "refused" in text.lower()


def test_the_leader_role_only_registration_is_declared():
    """The tools are registered to the LEADER role only, as a manifest fact:
    each declares roles ('leader',) and its check command."""
    from suijin.server.web import chat_operator

    for tool in LEADER_ONLY:
        spec = chat_operator.LEADER_TOOLS[tool]
        assert spec["roles"] == ("leader",), tool
        assert spec["check"], tool
        assert chat_operator.tool_roles(tool) == ("leader",)
        assert spec["description"].strip()


# ── each tool does its real job on the leader's gate ─────────────────────────


class TestTheTools:
    def test_swarm_message_sends_a_dm_to_one_agent(self, leader, monkeypatch):
        sent: list[dict] = []
        from suijin.server.swarm import mesh_channels

        monkeypatch.setattr(
            mesh_channels, "publish",
            lambda **kw: sent.append(kw) or {"msg_id": "m-1", "body": kw.get("body"), **kw},
        )
        out = console_api._chat_tool(leader, "swarm_message", {"agent_id": "agent-0001-host", "text": "status?"})
        assert out["ok"] and sent[0]["to"] == "agent-0001-host" and sent[0]["body"] == "status?"
        assert sent[0]["kind"] == "swarm"

    def test_swarm_message_to_a_non_member_is_refused(self, leader, monkeypatch):
        from suijin.server.swarm import mesh_channels

        monkeypatch.setattr(mesh_channels, "publish", lambda **kw: {"msg_id": "x"})
        out = console_api._chat_tool(leader, "swarm_message", {"agent_id": "agent-9999-host", "text": "hi"})
        assert "not" in json.dumps(out).lower() and "member" in json.dumps(out).lower()

    def test_swarm_broadcast_expands_everyone_at_publish(self, leader, monkeypatch):
        sent: list[dict] = []
        from suijin.server.swarm import mesh_channels

        monkeypatch.setattr(mesh_channels, "publish", lambda **kw: sent.append(kw) or {"msg_id": "m-2"})
        out = console_api._chat_tool(leader, "swarm_broadcast", {"text": "rally @everyone"})
        assert out["ok"]
        members = set(console_api._swarm_member_ids(leader[len("leader-"):]))
        # every real member is mentioned at publish (the "@everyone" token itself is
        # expand_mentions' own emphasis convention, kept as it is) and no stranger is
        assert members <= set(sent[0]["mentions"])
        assert "agent-9999-host" not in sent[0]["mentions"]
        assert sent[0].get("to", "channel") == "channel"  # the group chat, not a DM

    def test_pause_and_resume_flip_the_swarm_and_its_clock(self, leader, tmp_path):
        from suijin.server.swarm import registry

        out = console_api._chat_tool(leader, "pause_swarm", {})
        assert out["ok"]
        swarm_id = leader[len("leader-"):]
        definition = registry.load(swarm_id)
        assert definition["clock"].get("paused_at") is not None
        out = console_api._chat_tool(leader, "resume_swarm", {})
        assert out["ok"] and registry.load(swarm_id)["clock"].get("paused_at") is None

    def test_extend_clock_adds_operator_grade_time(self, leader):
        from suijin.server.swarm import registry

        out = console_api._chat_tool(leader, "extend_clock", {"seconds": 1800})
        assert out["ok"] and out["extensions_s"] == 1800
        assert registry.load(leader[len("leader-"):])["clock"]["extensions_s"] == 1800

    def test_extend_clock_refuses_a_bad_seconds(self, leader):
        out = console_api._chat_tool(leader, "extend_clock", {"seconds": -5})
        assert "error" in out

    def test_swarm_status_reports_agents_clock_and_spend(self, leader, monkeypatch):
        from suijin.server.swarm import hunt_clock

        monkeypatch.setattr(hunt_clock, "spent_usd", lambda swarm_id: 1.25)
        out = console_api._chat_tool(leader, "swarm_status", {})
        assert out["agents"][0]["id"] == "agent-0001-host"
        assert out["clock"]["left_s"] > 0
        assert out["spend_usd"] == 1.25

    def test_stop_agent_stops_one_agent_not_the_swarm(self, leader, monkeypatch):
        from suijin.server.swarm import lifecycle

        killed: list = []
        monkeypatch.setattr(lifecycle, "kill_agent", lambda agent_id, grace: killed.append(agent_id) or True)
        out = console_api._chat_tool(leader, "stop_agent", {"agent_id": "agent-0001-host", "reason": "done"})
        assert out["ok"] and killed == ["agent-0001-host"]

    def test_spawn_agent_uses_the_existing_spawn_path(self, leader, monkeypatch):
        from suijin.server.web import ops_api

        spawned: list = []

        def fake_spawn(swarm, mission, host, boxed, **kwargs):
            spawned.append((swarm, host, boxed))
            return {"host": [{"id": "agent-0002-host"}], "boxed": []}, None

        monkeypatch.setattr(ops_api, "_spawn_agents", fake_spawn)
        out = console_api._chat_tool(leader, "spawn_agent", {"host": 1, "boxed": 0})
        assert out["ok"] and spawned == [(leader[len("leader-"):], 1, 0)]

    def test_spawn_agent_is_capped(self, leader):
        out = console_api._chat_tool(leader, "spawn_agent", {"host": 99})
        assert "error" in out

    def test_read_agent_reads_a_bounded_thread_and_journal_tail(self, leader):
        from suijin.server.swarm import registry

        folder = registry.find_folder(leader[len("leader-"):]) / "agents" / "agent-0001-host"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "events.jsonl").write_text("\n".join(json.dumps({"kind": "assistant.message", "content": f"line {i}"}) for i in range(200)))
        out = console_api._chat_tool(leader, "read_agent", {"agent_id": "agent-0001-host"})
        text = json.dumps(out)
        assert "line 199" in text  # the tail
        assert "line 0" not in text  # bounded, not the whole journal
        assert out["journal_tail"]

    def test_read_agent_of_a_stranger_is_refused(self, leader):
        out = console_api._chat_tool(leader, "read_agent", {"agent_id": "agent-7777-host"})
        assert "not" in json.dumps(out).lower()

    def test_file_finding_records_one_leader_authored_finding(self, leader, tmp_path):
        from suijin.server.swarm import registry

        out = console_api._chat_tool(leader, "file_finding", {
            "title": "Reflected XSS on /search", "severity": "medium", "detail": "q reflects unescaped",
        })
        assert out["ok"] and out["finding"]["author"] == "leader"
        folder = registry.find_folder(leader[len("leader-"):])
        rows = [json.loads(line) for line in (folder / "findings" / "leader-findings.jsonl").read_text().splitlines()]
        assert rows[-1]["title"] == "Reflected XSS on /search" and rows[-1]["severity"] == "medium"

    def test_file_finding_refuses_without_a_title(self, leader):
        out = console_api._chat_tool(leader, "file_finding", {"severity": "medium"})
        assert "error" in out


def test_the_leader_prompt_gains_its_section_only_for_a_leader():
    from suijin.server.web import chat_operator

    leader_prompt = chat_operator.build_system_prompt("- t()", state_note="s", leader=True)
    operator_prompt = chat_operator.build_system_prompt("- t()", state_note="s")
    assert "YOU ARE THE LEADER" in leader_prompt
    assert "hunt clock" in leader_prompt
    assert "YOU ARE THE LEADER" not in operator_prompt
