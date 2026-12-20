"""Config/env writes must land in the files the readers open.

Beta retest5 (2026-12-13): on the QA instance SUIJIN_WORKSPACE and SUIJIN_CONFIG point
at DIFFERENT files (config.json vs config/config.json) — console_api built the write
path from WORKSPACE_DIR while every reader (load_config, env_key) uses the config_loader
overrides. PATCH answered 200 with a settings echo of the OLD state; the writes sat in a
file nobody reads. The path opinions live in config_loader (rule 4): writers delegate.
"""

import json

from suijin.server.web import console_api


def _split_shape(tmp_path, monkeypatch):
    """The QA instance's exact shape: SUIJIN_CONFIG inside the workspace, one level down
    from where the old write path put config.json."""
    import suijin.server.platform.lib.config_loader as config_loader

    import suijin.server.platform.lib.workspace as workspace

    ws = tmp_path
    read_file = ws / "config" / "config.json"
    read_file.parent.mkdir(parents=True)
    read_file.write_text(json.dumps({"model_1": "deepseek-v4-flash", "model_1_effort": "high"}))
    monkeypatch.setattr(config_loader, "CONFIG_PATH", read_file)
    monkeypatch.setattr(config_loader, "ENV_PATH", ws / "config" / ".env")
    monkeypatch.setattr(workspace, "WORKSPACE_DIR", ws)
    return read_file


def test_settings_write_lands_in_the_file_the_readers_open(tmp_path, monkeypatch):
    """PATCH model_1 must persist INTO SUIJIN_CONFIG and echo the new value — the QA
    instance accepted the write (200, 'Saved.') and dropped it into qa-home/config.json
    while every read came from qa-home/config/config.json."""
    from fastapi.responses import JSONResponse

    read_file = _split_shape(tmp_path, monkeypatch)
    monkeypatch.setattr(
        console_api,
        "available_models",
        lambda: {"models": [{"value": "deepseek:deepseek-flash", "label": "deepseek-flash", "provider": "deepseek"}], "providers": [], "cached": False, "icons": {}},
    )
    result = console_api.settings_patch({"key": "model_1", "value": "deepseek:deepseek-flash"})
    assert not isinstance(result, JSONResponse), getattr(result, "body", result)
    saved = json.loads(read_file.read_text())
    assert saved["model_1"] == "deepseek-flash"  # the wire id; the provider moved with it
    assert saved["provider"] == "deepseek" and saved["deepseek_model"] == "deepseek-flash"
    assert result["settings"]["model_1"] == "deepseek-flash"


def test_a_provider_key_write_lands_in_the_suijin_env_file(tmp_path, monkeypatch):
    """connections_post's key save must write SUIJIN_ENV — the same class of silent
    split. The QA fixture only worked because SUIJIN_ENV HAPPENED to equal the old
    workspace path; a deployment where it points elsewhere dropped keys silently."""
    import suijin.server.platform.lib.config_loader as config_loader

    import suijin.server.platform.lib.workspace as workspace

    ws = tmp_path
    env_file = ws / "secrets" / ".env"  # SUIJIN_ENV deliberately NOT the workspace layout
    monkeypatch.setattr(config_loader, "ENV_PATH", env_file)
    monkeypatch.setattr(config_loader, "CONFIG_PATH", ws / "config" / "config.json")
    monkeypatch.setattr(workspace, "WORKSPACE_DIR", ws)
    monkeypatch.setattr(console_api, "_ws", lambda: ws)
    resp = console_api.connections_post({"providerId": "deepseek", "action": "connect", "apiKey": "sk-test-synthetic-9"})
    assert isinstance(resp, dict) and resp.get("message") == "deepseek connected."
    assert "DEEPSEEK_API_KEY=sk-test-synthetic-9" in env_file.read_text()


def test_a_model_write_moves_its_provider_with_it(tmp_path, monkeypatch):
    """PROVIDER AND MODEL MOVE TOGETHER (operator 2026-12-20, the zai-icon root):
    model_1 written without its provider left provider=zai + model_1=subq-savant-1.4
    in the real config - incoherent, and every surface then mislabeled the model.
    A qualified write carries the provider; a bare id resolves to the one that lists it."""
    import suijin.server.platform.lib.config_loader as config_loader

    import suijin.server.platform.lib.workspace as workspace

    read_file = tmp_path / "config" / "config.json"
    read_file.parent.mkdir(parents=True)
    read_file.write_text(json.dumps({"provider": "zai", "model_1": "glm-5.3", "zai_model": "glm-5.3"}))
    monkeypatch.setattr(config_loader, "CONFIG_PATH", read_file)
    monkeypatch.setattr(config_loader, "ENV_PATH", tmp_path / "config" / ".env")
    monkeypatch.setattr(workspace, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(console_api, "_ws", lambda: tmp_path)
    monkeypatch.setattr(
        console_api,
        "available_models",
        lambda: {"models": [{"value": "subq-live:subq-savant-1.4", "id": "subq-savant-1.4", "label": "subq-savant-1.4", "provider": "subq-live"}], "providers": [], "cached": False, "icons": {}},
    )
    # the 1211 guard qualifies the candidate through the live provider context; this
    # test pins the coherence write, not qualification - a known head qualifies as-is
    monkeypatch.setattr(console_api, "_qualified_model", lambda value, **k: str(value))
    from fastapi.responses import JSONResponse

    result = console_api.settings_patch({"key": "model_1", "value": "subq-live:subq-savant-1.4"})
    assert not isinstance(result, JSONResponse), getattr(result, "body", result)
    saved = json.loads(read_file.read_text())
    assert saved["provider"] == "subq-live"
    assert saved["model_1"] == "subq-savant-1.4"
    assert saved["subq-live_model"] == "subq-savant-1.4"

    # a bare id resolves to the provider that lists it
    result = console_api.settings_patch({"key": "model_1", "value": "subq-savant-1.4"})
    saved = json.loads(read_file.read_text())
    assert saved["provider"] == "subq-live" and saved["model_1"] == "subq-savant-1.4"
