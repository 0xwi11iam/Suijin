"""The runtime the hero shows is M1 — the model Settings configures.

Operator 2026-12-05: changed M1 in Settings and the hero kept showing the previous model. The
reader preferred the old provider-specific key over model_1.
"""

from __future__ import annotations

import pytest

from suijin.server.web import console_api


@pytest.fixture()
def fresh_cache(monkeypatch):
    monkeypatch.setattr(console_api, "_runtime_cache", {"value": None, "at": 0.0})
    yield


def _with_config(monkeypatch, cfg: dict):
    import suijin.modules.platform.lib.config_loader as loader

    monkeypatch.setattr(loader, "load_config", lambda: cfg)
    return console_api._runtime()


def test_m1_wins_over_the_stale_provider_key(monkeypatch, fresh_cache):
    runtime = _with_config(monkeypatch, {"provider": "numes", "numes_model": "deepseek/deepseek-v4.1-flash:free",
                                         "model_1": "zai:glm-5.3-flash"})
    assert runtime == {"providerId": "z-ai", "model": "glm-5.3-flash"}


def test_an_unqualified_m1_keeps_the_configured_provider(monkeypatch, fresh_cache):
    runtime = _with_config(monkeypatch, {"provider": "numes", "numes_model": "old-model", "model_1": "new-model"})
    assert runtime == {"providerId": "numes", "model": "new-model"}


def test_without_m1_the_provider_model_still_answers(monkeypatch, fresh_cache):
    runtime = _with_config(monkeypatch, {"provider": "numes", "numes_model": "fallback", "model_1": ""})
    assert runtime == {"providerId": "numes", "model": "fallback"}
