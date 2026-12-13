"""The landing's model picker list: complete lists are cached, incomplete ones are retried."""

from __future__ import annotations

from suijin.server.web import console_api


def test_a_provider_with_no_models_keeps_the_list_out_of_the_cache(monkeypatch):
    """Seen live (2026-11-27): the first call after a restart failed for one connection, the list was
    cached without that connection's models, and the picker missed them for the whole cache window."""
    monkeypatch.setattr(console_api, "_available_models_cache", {"at": 0.0, "models": [], "providers": []})
    monkeypatch.setattr(
        console_api,
        "provider_catalog",
        lambda: {
            "providers": [
                {"key": "a", "label": "A", "configured": True},
                {"key": "b", "label": "B", "configured": True},
                {"key": "off", "label": "Off", "configured": False},
            ]
        },
    )
    lists = {"a": ["m1", "m2"], "b": []}
    monkeypatch.setattr(console_api, "_provider_model_ids", lambda key: lists[key])

    first = console_api.available_models()
    assert first["cached"] is False
    assert [model["value"] for model in first["models"]] == ["a:m1", "a:m2"]
    assert [provider["key"] for provider in first["providers"]] == ["a", "b"]
    assert console_api._available_models_cache["models"] == []  # incomplete: nothing cached

    lists["b"] = ["m3"]  # the connection answers again
    second = console_api.available_models()
    assert second["cached"] is False and len(second["models"]) == 3
    assert len(console_api._available_models_cache["models"]) == 3  # complete: cached
    assert console_api.available_models()["cached"] is True


def test_the_model_id_travels_as_provider_wire_model():
    """Every id the UI hands over reduces to provider:model with a registry key and a
    clean wire model (the 1211 walk 2026-11-30: z-ai:glm-5.3-flash reached Z.ai as a
    model NAME and the agent answered Unknown Model)."""
    q = console_api._qualified_model
    assert q("zai:glm-5.3-flash") == "zai:glm-5.3-flash"      # already qualified stays
    assert q("z-ai:glm-5.3-flash") == "zai:glm-5.3-flash"     # vendor colon form → zai
    assert q("z-ai/glm-5.3-flash") == "zai:glm-5.3-flash"     # vendor slash form → zai
    assert q("zhipu:glm-5.3-flash") == "zhipu:glm-5.3-flash"  # zhipu is its own provider
    assert q("") == ""
    # bare → some owning provider, and the WIRE MODEL STAYS CLEAN (no prefix inside)
    bare = q("glm-5.3-flash")
    head, _, wire = bare.partition(":")
    assert head and wire == "glm-5.3-flash", f"bare id qualified to a dirty wire model: {bare}"


def test_an_already_qualified_id_is_never_double_prefixed():
    """Operator screenshot 2026-12-01: the blocked error read
    "[called numes:numes:deepseek/deepseek-v4.1-flash:free]" — the listed-owner lookup
    re-matched the provider head of an id that was already complete. One prefix, one call."""
    q = console_api._qualified_model
    doubled = "numes:deepseek/deepseek-v4.1-flash:free"
    assert q(doubled) == doubled
    assert q(f"numes:{doubled}") == doubled


def test_the_default_model_provider_is_in_the_catalog():
    """Beta report 2026-12-12: the Connect page's catalog had no deepseek entry, so the
    default model's provider (deepseek-v4-flash — the provider layer's fallback default)
    was unconfigurable from the UI although the frontend popular list and the no-key
    error text both expect it. The catalog must carry it, wired to the ONE constants home."""
    from suijin.modules.platform.lib.constants import DEFAULT_MODEL

    providers = console_api.provider_catalog()["providers"]
    entry = next((p for p in providers if p["key"] == "deepseek"), None)
    assert entry is not None, "deepseek missing from the provider catalog"
    assert entry["keyEnv"] == "DEEPSEEK_API_KEY"
    assert entry["defaultModel"] == DEFAULT_MODEL, (
        "the catalog's deepseek default model must come from the constants module, not a second literal"
    )


def test_connecting_deepseek_saves_its_key_to_the_workspace_env(tmp_path, monkeypatch):
    """The companion gap: connections_post resolved the env name from a six-provider map +
    the registry, and deepseek is in neither — the key save answered 400 unknown provider.
    A synthetic key must land in the SUIJIN_ENV file (config_loader.ENV_PATH — the same
    file env_key reads) and the call must answer ok."""
    import suijin.modules.platform.lib.config_loader as config_loader

    ws = tmp_path / ".suijin"
    env_file = ws / "config" / ".env"
    monkeypatch.setattr(config_loader, "ENV_PATH", env_file)
    monkeypatch.setattr(console_api, "_ws", lambda: ws)
    monkeypatch.setattr(console_api, "_runtime", lambda: {"providerId": "", "model": ""})
    monkeypatch.setattr(console_api, "_bus", lambda: None)
    monkeypatch.setattr(console_api, "_cached_diagnostics", lambda display, configured: None)
    resp = console_api.connections_post(
        {"providerId": "deepseek", "action": "connect", "apiKey": "sk-test-synthetic-123"}
    )
    assert isinstance(resp, dict), f"connections_post refused deepseek: {getattr(resp, 'body', resp)!r}"
    assert resp.get("message") == "deepseek connected." and "error" not in resp
    env_text = env_file.read_text()
    assert "DEEPSEEK_API_KEY=sk-test-synthetic-123" in env_text


def test_catalog_provider_prefixed_ids_survive_qualification():
    """Open item 8 (Beta retest + probe 2026-12-13): the qualifier recognized only REGISTRY
    heads, so every curated catalog-only provider's prefixed id (deepseek, anthropic,
    google, custom) fell through to the active-provider fallback, which stacked the config
    provider onto a complete id — and the Settings M1 validator refused the very models
    its own picker offered."""
    q = console_api._qualified_model
    for mid in ("deepseek:deepseek-v4-flash", "anthropic:claude-sonnet-4-5", "google:gemini-2.5-flash", "custom:gpt-x"):
        assert q(mid) == mid, f"{mid} must survive qualification unchanged, got {q(mid)}"


def test_settings_accept_a_catalog_providers_model(monkeypatch, tmp_path):
    """The M1 validator end to end: with deepseek:deepseek-v4-flash in the picker's list,
    PATCH model_1 must save the value, not answer 400 'not a model any provider lists'.
    The active provider is pinned to openrouter — the retest instance's state, where the
    active-provider fallback stacked 'openrouter:' onto the id (on a box whose active
    provider IS deepseek the bug hid itself)."""
    import suijin.modules.platform.lib.config_loader as config_loader
    from fastapi.responses import JSONResponse

    ws = tmp_path / ".suijin"
    ws.mkdir(parents=True)
    monkeypatch.setattr(console_api, "_ws", lambda: ws)
    monkeypatch.setattr(config_loader, "load_config", lambda: {"provider": "openrouter"})
    monkeypatch.setattr(
        console_api,
        "available_models",
        lambda: {
            "models": [{"value": "deepseek:deepseek-v4-flash", "label": "deepseek-v4-flash", "provider": "deepseek"}],
            "providers": [],
            "cached": False,
            "icons": {},
        },
    )
    saved: dict = {}
    monkeypatch.setattr(console_api, "_cfg_save", lambda kv: saved.update(kv))
    monkeypatch.setattr(console_api, "settings_get", lambda: {"ok": True})
    result = console_api.settings_patch({"key": "model_1", "value": "deepseek:deepseek-v4-flash"})
    assert not isinstance(result, JSONResponse), (
        f"the validator refused its own picker's model: {getattr(result, 'body', result)!r}"
    )
    assert saved.get("model_1") == "deepseek:deepseek-v4-flash"
