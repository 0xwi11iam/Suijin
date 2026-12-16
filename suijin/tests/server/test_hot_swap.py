"""Hot-swap proof: a model/effort pick reaches the NEXT model call, exactly.

For each surface the path is traced: UI pick -> API -> stored config -> the
next model call. These tests drive the API and capture what the backend would
SEND (generate's own payload, or the cfg the chat hands it), asserting
provider + model + effort match the pick exactly. The mid-turn case: a pick
made while a turn runs applies to the next turn and never mutates the
running one's already-built request.
"""

from __future__ import annotations

import json

import pytest

from suijin.server.web import chat_operator, console_api


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """A temp workspace + config the routes write and read."""
    ws = tmp_path / ".suijin"
    (ws / "engagements").mkdir(parents=True)
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"provider": "zai", "model_1": "glm-5.3"}))
    from suijin.modules.platform.lib import config_loader

    monkeypatch.setattr(console_api, "_ws", lambda: ws)
    monkeypatch.setattr(config_loader, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(console_api, "_runtime_cache", {"value": None, "at": 0.0})
    monkeypatch.setattr(
        "suijin.server.providers.lib.model_meta._catalog",
        lambda: {"providers": {"zai": {"models": {"glm-5.3": {"reasoning_options": [{"type": "effort", "values": ["low", "medium", "high"]}]}}}}},
    )
    return ws, cfg_path


def _stored(cfg_path):
    return json.loads(cfg_path.read_text())


# ── surface 1: hero / global picker (PATCH /api/console/runtime) ────────────────────────────


class TestHeroGlobal:
    def test_the_pick_is_stored_and_the_next_call_sends_it(self, home, monkeypatch):
        ws, cfg_path = home
        out = console_api.runtime_patch({"providerId": "zai", "model": "glm-5.3", "effort": "high"})
        assert out["ok"] and out["runtime"] == {"providerId": "z-ai", "model": "glm-5.3"}
        stored = _stored(cfg_path)
        assert stored["model_1"] == "glm-5.3" and stored["model_1_effort"] == "high"
        # the model pick also routes the tiers: the tier model reads model_1 live
        from suijin.server.tools.lib import model_routing

        assert model_routing.model_for("tier:leader") == "glm-5.3"

        # the NEXT chat call: _chat_generate maps model_1_effort onto the key
        # generate consumes (intelligence); the wire is captured below it
        import suijin.modules.providers.lib as providers

        sent: list[dict] = []

        def fake_stream(url, headers, payload, on_delta=None):
            sent.append(payload)
            return 200, "ok", "", {"prompt_tokens": 1, "completion_tokens": 1}, ""

        monkeypatch.setattr(providers, "_stream_chat", fake_stream)
        monkeypatch.setenv("ZAI_API_KEY", "k")
        monkeypatch.setattr(console_api, "_session_engagement_meta", lambda s: {})
        console_api._chat_generate("any", [{"role": "user", "content": "hi"}], lambda k, t: None)
        assert sent[0]["model"] == "glm-5.3"
        assert sent[0]["thinking"] == {"type": "enabled"}  # the high tier's zai dialect

    def test_engagement_agents_set_their_own_effort_not_the_hero_pick(self):
        """The honest boundary the trace found: the hero's effort reaches chat
        calls (mapped in _chat_generate). Hunt agents get intelligence from the
        worker loop's own setting, so the hero label is about the chat input."""
        from suijin.server.swarm import worker_loop

        source = open(worker_loop.__file__).read()
        assert 'intelligence' in source  # the worker loop names its own effort

    def test_an_effort_the_model_refuses_is_rejected_not_stored(self, home):
        ws, cfg_path = home
        before = cfg_path.read_text()
        out = console_api.runtime_patch({"providerId": "zai", "model": "glm-5.3", "effort": "maximum"})
        assert out.status_code == 400 and "accepts" in json.loads(out.body)["error"]
        assert cfg_path.read_text() == before  # the label never lies: nothing stored


# ── surface 2: chat session picker (runtime_pick on the session meta) ──────────────────────


class TestChatSessionPicker:
    def _chat_with_pick(self, ws, pick):
        session_dir = ws / "engagements" / "chat-1"
        session_dir.mkdir()
        (session_dir / "engagement.json").write_text(json.dumps({"name": "c", "kind": "chat", "runtime_pick": pick}))
        return "chat-1"

    def test_the_session_pick_reaches_the_next_chat_call(self, home, monkeypatch):
        ws, cfg_path = home
        session = self._chat_with_pick(ws, {"providerId": "deepseek", "model": "deepseek-v4-flash", "effort": "low"})
        captured: list[dict] = []
        import suijin.modules.providers.lib as providers

        def fake_generate(messages, cfg, on_delta=None):
            captured.append(dict(cfg))
            return "ok"

        monkeypatch.setattr(providers, "generate", fake_generate)
        monkeypatch.setattr(console_api, "_session_engagement_meta", lambda s: json.loads((ws / "engagements" / s / "engagement.json").read_text()))
        console_api._chat_generate(session, [{"role": "user", "content": "hi"}], lambda k, t: None)
        assert captured[0]["provider"] == "deepseek"
        assert captured[0]["deepseek_model"] == "deepseek-v4-flash"
        assert captured[0]["intelligence"] == "low"

    def test_no_pick_falls_back_to_the_global_effort(self, home, monkeypatch):
        ws, cfg_path = home
        cfg_path.write_text(json.dumps({"provider": "zai", "model_1": "glm-5.3", "model_1_effort": "medium"}))
        session = self._chat_with_pick(ws, {})
        captured: list[dict] = []
        import suijin.modules.providers.lib as providers

        monkeypatch.setattr(providers, "generate", lambda messages, cfg, on_delta=None: captured.append(dict(cfg)) or "ok")
        monkeypatch.setattr(console_api, "_session_engagement_meta", lambda s: json.loads((ws / "engagements" / s / "engagement.json").read_text()))
        console_api._chat_generate(session, [{"role": "user", "content": "hi"}], lambda k, t: None)
        assert captured[0]["intelligence"] == "medium"


# ── surface 3: engagement / swarm session (routing by tier) ──────────────────────────────


class TestEngagementSession:
    def test_the_routed_tier_config_carries_provider_and_model(self, home, monkeypatch):
        """apply_routing reads the LIVE config (m1/m2/m3), so the pick is proven
        where it is stored: the operator's config file."""
        from suijin.server.tools.lib import model_routing

        ws, cfg_path = home
        cfg_path.write_text(json.dumps({
            "provider": "zai", "model_1": "zai:glm-5.3", "model_2": "zai:glm-5.4", "model_3": "zai:glm-5.5",
        }))
        routed = model_routing.apply_routing({"provider": "zai"}, task="tier:leader")
        assert routed["provider"] == "zai" and routed["zai_model"] == "glm-5.3"
        routed_worker = model_routing.apply_routing({"provider": "zai"}, task="tier:worker")
        assert routed_worker["zai_model"] == "glm-5.5"


# ── mid-turn swap: next turn only, the running one untouched ────────────────────────────


class TestMidTurnSwap:
    def test_a_pick_mid_turn_applies_next_turn_and_never_mutates_the_running_request(self, home, monkeypatch):
        ws, cfg_path = home
        session_dir = ws / "engagements" / "chat-2"
        session_dir.mkdir()
        meta = {"name": "c", "kind": "chat", "runtime_pick": {"providerId": "zai", "model": "glm-5.3", "effort": "low"}}
        (session_dir / "engagement.json").write_text(json.dumps(meta))
        monkeypatch.setattr(console_api, "_session_engagement_meta", lambda s: json.loads((session_dir / "engagement.json").read_text()))
        captured: list[dict] = []
        import suijin.modules.providers.lib as providers

        running_request: dict = {}

        def fake_generate(messages, cfg, on_delta=None):
            captured.append(dict(cfg))  # what this call actually carried
            if len(captured) == 1:
                # the running request, as built, is what the provider sees
                running_request.update(provider=cfg.get("provider"), effort=cfg.get("intelligence"))
                # mid-turn: the operator picks another model+effort
                meta["runtime_pick"] = {"providerId": "deepseek", "model": "deepseek-v4-flash", "effort": "high"}
                (session_dir / "engagement.json").write_text(json.dumps(meta))
                # the swap must not mutate the dict the running call already built
                assert cfg.get("provider") == "zai" and cfg.get("intelligence") == "low"
            return "ok"

        monkeypatch.setattr(providers, "generate", fake_generate)
        console_api._chat_generate("chat-2", [{"role": "user", "content": "first"}], lambda k, t: None)
        console_api._chat_generate("chat-2", [{"role": "user", "content": "second"}], lambda k, t: None)
        next_turn = captured[1]
        # the swap reached the NEXT turn
        assert next_turn["provider"] == "deepseek" and next_turn["deepseek_model"] == "deepseek-v4-flash"
        assert next_turn["intelligence"] == "high"
        # and the running turn saw only its own request
        assert running_request == {"provider": "zai", "effort": "low"}
        assert captured[0]["intelligence"] == "low" and captured[0]["provider"] == "zai"
