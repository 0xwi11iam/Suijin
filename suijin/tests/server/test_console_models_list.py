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
