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
    import suijin.modules.platform.lib.config_loader as config_loader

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
    assert json.loads(read_file.read_text())["model_1"] == "deepseek:deepseek-flash"
    assert result["settings"]["model_1"] == "deepseek:deepseek-flash"


def test_a_provider_key_write_lands_in_the_suijin_env_file(tmp_path, monkeypatch):
    """connections_post's key save must write SUIJIN_ENV — the same class of silent
    split. The QA fixture only worked because SUIJIN_ENV HAPPENED to equal the old
    workspace path; a deployment where it points elsewhere dropped keys silently."""
    import suijin.modules.platform.lib.config_loader as config_loader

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
