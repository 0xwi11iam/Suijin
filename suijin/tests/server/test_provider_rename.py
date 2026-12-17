"""Renaming a connected custom provider moves every reference together
(operator 2026-12-16: existing custom providers must be renamable)."""
import json

from suijin.server.web.console import settings as settings_module


def _world(tmp_path, monkeypatch):
    import suijin.modules.platform.lib.config_loader as config_loader

    ws = tmp_path / ".suijin"
    (ws / "config").mkdir(parents=True)
    env = ws / "config" / ".env"
    env.write_text("MY_STACK_API_KEY=sk-keep-me\nMY_STACK_API_KEY_BASE_URL=https://gw.example/v1\nOTHER=1\n")
    cfg = ws / "config" / "config.json"
    cfg.write_text(json.dumps({"custom_providers": [{"name": "my-stack", "base_url": "https://gw.example/v1"}], "my-stack_model": "m-one"}))
    monkeypatch.setattr(config_loader, "ENV_PATH", env)
    monkeypatch.setattr(config_loader, "CONFIG_PATH", cfg)
    monkeypatch.setattr(settings_module._facade, "load_config_safe", lambda: json.loads(cfg.read_text()))
    return env, cfg


def test_the_rename_moves_the_entry_the_key_and_the_override(tmp_path, monkeypatch):
    env, cfg = _world(tmp_path, monkeypatch)
    out = settings_module.provider_rename({"from": "my-stack", "to": "new stack"})
    assert out.get("ok") is True, out
    assert out["message"] == "my-stack renamed to new-stack"
    saved = json.loads(cfg.read_text())
    assert [e["name"] for e in saved["custom_providers"]] == ["new-stack"]
    assert saved.get("new-stack_model") == "m-one" and "my-stack_model" not in saved
    text = env.read_text()
    assert "NEW_STACK_API_KEY=sk-keep-me" in text          # the value is kept, never re-typed
    assert "NEW_STACK_API_KEY_BASE_URL=https://gw.example/v1" in text
    assert "MY_STACK_API_KEY=" not in text
    assert "OTHER=1" in text


def test_a_builtin_or_unknown_name_is_refused_with_a_sentence(tmp_path, monkeypatch):
    _world(tmp_path, monkeypatch)
    assert "cannot be changed" in settings_module.provider_rename({"from": "zai", "to": "mine"}).get("error", "")
    assert "no connected provider" in settings_module.provider_rename({"from": "nope", "to": "mine"}).get("error", "")
    assert "both" in settings_module.provider_rename({"from": "my-stack", "to": ""}).get("error", "")


def test_a_taken_name_is_refused(tmp_path, monkeypatch):
    _env, cfg = _world(tmp_path, monkeypatch)
    data = json.loads(cfg.read_text())
    data["custom_providers"].append({"name": "other", "base_url": "https://o.example"})
    cfg.write_text(json.dumps(data))
    out = settings_module.provider_rename({"from": "my-stack", "to": "other"})
    assert "already exists" in out.get("error", "")
