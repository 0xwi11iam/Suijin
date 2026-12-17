"""The custom provider, front to back (operator 2026-12-15: "the connect custom
provider is completely broken").

Live evidence: Connect answered "unknown provider 'custom'" and Fetch models
answered "no list served - no base URL configured" even after a base URL was
typed. The two root causes were that the connections endpoint only knew
registry providers, and that the models endpoint never read a stored entry for
a provider outside the registry. Each test below pins one half of the fix.
"""

from __future__ import annotations

import json

from suijin.server.web import console_api


def _isolated(tmp_path, monkeypatch, config: dict | None = None):
    """A console whose .env, config.json and workspace all live in tmp_path."""
    import suijin.modules.platform.lib.config_loader as config_loader

    ws = tmp_path / ".suijin"
    (ws / "config").mkdir(parents=True)
    env_file = ws / "config" / ".env"
    config_file = ws / "config" / "config.json"
    config_file.write_text(json.dumps(config or {}))
    monkeypatch.setattr(config_loader, "ENV_PATH", env_file)
    monkeypatch.setattr(config_loader, "CONFIG_PATH", config_file)
    monkeypatch.setattr(console_api, "_ws", lambda: ws)
    monkeypatch.setattr(console_api, "_runtime", lambda: {"providerId": "", "model": ""})
    monkeypatch.setattr(console_api, "_bus", lambda: None)
    monkeypatch.setattr(console_api, "_cached_diagnostics", lambda display, configured: None)
    return ws, env_file, config_file


def test_a_dynamic_provider_connect_stores_and_resolves(tmp_path, monkeypatch):
    """Connect with a NAME (never the placeholder "custom"): the key lands in
    <NAME>_API_KEY, the entry in custom_providers, and resolve_dynamic_provider
    answers a real spec for it afterwards."""
    from suijin.server.providers.lib.registry import resolve_dynamic_provider

    _ws, env_file, config_file = _isolated(tmp_path, monkeypatch)
    resp = console_api.connections_post({
        "providerId": "my-stack", "action": "connect", "apiKey": "sk-test-synthetic-77",
        "baseUrl": "https://gw.example.com/v1", "apiStyle": "chat", "model": "glm-5.3-flash",
    })
    assert isinstance(resp, dict), f"connections_post refused a named custom provider: {getattr(resp, 'body', resp)!r}"
    assert "error" not in resp and resp.get("message") == "my-stack connected."
    assert "MY_STACK_API_KEY=sk-test-synthetic-77" in env_file.read_text()
    entry = next(e for e in json.loads(config_file.read_text())["custom_providers"] if e["name"] == "my-stack")
    assert entry["base_url"] == "https://gw.example.com/v1"
    assert entry["api_style"] == "chat" and entry["model"] == "glm-5.3-flash"
    spec = resolve_dynamic_provider("my-stack", json.loads(config_file.read_text()))
    assert spec is not None and spec.base_url == "https://gw.example.com/v1"
    assert spec.key_envs == ("MY_STACK_API_KEY",)


def test_the_bare_placeholder_name_is_refused_not_registered(tmp_path, monkeypatch):
    """"custom" alone is the card's placeholder — a connect with no name says
    so instead of registering a provider literally called custom."""
    from fastapi.responses import JSONResponse

    _isolated(tmp_path, monkeypatch)
    resp = console_api.connections_post({"providerId": "custom", "action": "connect", "apiKey": "sk-test"})
    assert isinstance(resp, JSONResponse) and resp.status_code == 400
    assert b"name the provider first" in resp.body


def test_the_models_list_uses_the_stored_base_url(tmp_path, monkeypatch):
    """Fetch models for a dynamic provider reads the STORED entry (base URL +
    key) and asks THAT server for its list — no more "no base URL configured"
    after a base URL was saved."""
    import urllib.request

    _isolated(tmp_path, monkeypatch, {"custom_providers": [
        {"name": "my-stack", "base_url": "https://gw.example.com/v1", "model": "glm-5.3-flash"},
    ]})
    console_api._env_write_path().parent.mkdir(parents=True, exist_ok=True)
    console_api._env_write_path().write_text("MY_STACK_API_KEY=sk-test-synthetic-77\n")
    seen: dict = {}

    class _Resp:
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def read(self): return json.dumps({"data": [{"id": "m-1"}, {"id": "m-2"}]}).encode()

    def fake_urlopen(req, timeout=0):
        seen["url"] = req.full_url
        seen["auth"] = req.get_header("Authorization")
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = console_api.provider_live_models("my-stack")
    assert result["models"] == ["m-1", "m-2"], result
    assert seen["url"] == "https://gw.example.com/v1/models"
    assert seen["auth"] == "Bearer sk-test-synthetic-77"


def test_effort_options_for_a_custom_model_come_from_metadata(monkeypatch):
    """The effort levels are the MODEL's own models.dev metadata, live fetched,
    even when the provider is a custom name models.dev does not list."""
    catalog = {
        "_fetched_at": 0,
        "providers": {"zai": {"models": {
            "glm-5.3-flash": {"reasoning": True, "reasoning_options": [{"type": "effort", "values": ["low", "high", "max"]}]},
        }}},
    }
    from suijin.server.providers.lib import model_meta
    from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

    monkeypatch.setattr(model_meta, "_catalog", lambda: catalog)
    monkeypatch.setattr(console_api, "load_config_safe", lambda: {"provider": "my-stack"})
    result = console_api.model_efforts(provider="my-stack", model="glm-5.3-flash")
    assert result["efforts"] == ["low", "high", "max"], result
    assert result["source"] == "models.dev"
    assert "my-stack" not in PROVIDER_REGISTRY  # the provider really is dynamic


def test_the_unknown_provider_400_is_gone_for_a_named_custom_provider(tmp_path, monkeypatch):
    """The exact live failure: Connect used to answer 400 unknown provider.
    A named provider connects; only an unnamed placeholder is refused."""
    from fastapi.responses import JSONResponse

    _isolated(tmp_path, monkeypatch)
    resp = console_api.connections_post({
        "providerId": "numes", "action": "connect", "apiKey": "sk-test-synthetic-1",
        "baseUrl": "https://api.example.test/v1",
    })
    assert not isinstance(resp, JSONResponse), getattr(resp, "body", resp)
    assert "unknown provider" not in json.dumps({k: v for k, v in resp.items() if k != "providers"})


def test_a_custom_provider_reaches_the_wire_with_its_stored_url_key_and_model(tmp_path, monkeypatch):
    """The end-to-end the earlier tests did not cover: after Connect, an actual
    generate() against the custom provider hits ITS base URL with ITS key and
    model - so the connection is really usable, not just stored."""

    from suijin.server.providers.lib import generate
    from suijin.server.providers.lib.registry import resolve_dynamic_provider

    _ws, _env, config_file = _isolated(tmp_path, monkeypatch)
    resp = console_api.connections_post({
        "providerId": "my-stack", "action": "connect", "apiKey": "sk-test-synthetic-88",
        "baseUrl": "https://gw.example.com/v1", "apiStyle": "chat", "model": "m-one",
    })
    assert isinstance(resp, dict) and "error" not in resp, getattr(resp, "body", resp)
    cfg = json.loads(config_file.read_text())
    spec = resolve_dynamic_provider("my-stack", cfg)
    assert spec is not None

    monkeypatch.setenv("MY_STACK_API_KEY", "sk-test-synthetic-88")
    seen: dict = {}

    class FakeResponse:
        status = 200

        def read(self):
            return json.dumps({"choices": [{"message": {"content": "hello from the wire"}}]}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=0):
        seen["url"] = request.full_url
        seen["auth"] = request.get_header("Authorization")
        seen["body"] = json.loads(request.data.decode())
        return FakeResponse()

    class FakeHttp:
        def post(self, url, headers=None, json=None, timeout=None):
            seen["url"] = url
            seen["auth"] = (headers or {}).get("Authorization")
            seen["body"] = json

            class R:
                status_code = 200
                text = '{"choices":[{"message":{"content":"hello from the wire"}}]}'

                def json(inner):
                    return {"choices": [{"message": {"content": "hello from the wire"}}]}

            return R()

    monkeypatch.setattr("suijin.server.providers.lib._HTTP", FakeHttp())
    out = generate([{"role": "user", "content": "hi"}], {"provider": "my-stack", "my-stack_model": "m-one"})
    assert "hello from the wire" in str(out), out
    assert seen["url"].startswith("https://gw.example.com/v1/chat/completions"), seen["url"]
    assert seen["auth"] == "Bearer sk-test-synthetic-88"
    assert seen["body"]["model"] == "m-one"
