"""console_api · settings — moved out of the one file, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException  # noqa: E402,F401
from fastapi.responses import JSONResponse  # noqa: E402,F401

import suijin.server.web.console_api as _facade  # the shared core + state
from suijin.server.platform.lib.swallow import best_effort

router = APIRouter()  # this domain's routes; assembled into the console router

def _cfg() -> dict:
    with _facade.contextlib.suppress(Exception):
        from suijin.server.platform.lib.config_loader import load_config

        return load_config() or {}
    return {}

def _cfg_save(update: dict) -> dict:
    """Update config.json atomically (keys only — never credentials)."""
    path = _facade._config_path()
    try:
        data = _facade.json.loads(path.read_text()) if path.exists() else {}
    except Exception:  # noqa: BLE001
        data = {}
    data.update(update)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(_facade.json.dumps(data, indent=2))
    tmp.replace(path)
    return data

@router.post("/api/console/provider-rename")
def provider_rename(body: dict = Body(default={})) -> dict:
    """Rename a connected CUSTOM provider (operator 2026-12-16: existing custom
    providers must be renamable). The name IS the id, so every reference moves
    together: the custom_providers entry, the key in .env (<NAME>_API_KEY, its
    value kept), the <NAME>_BASE_URL line and the provider override. Registry
    providers are refused - their names are fixed by the registry."""
    import json as _json
    import re as _re

    from suijin.server.platform.lib.config_loader import CONFIG_PATH, ENV_PATH
    from suijin.server.providers.lib.registry import PROVIDER_REGISTRY, dynamic_provider_env_name

    def _clean(raw: str) -> str:
        return _re.sub(r"[^a-z0-9_-]+", "-", str(raw or "").strip().lower()).strip("-")[:64]

    old = _clean(body.get("from") or "")
    new = _clean(body.get("to") or "")
    if not old or not new:
        return {"error": "both the current and the new provider name are needed"}
    if old in PROVIDER_REGISTRY or new in PROVIDER_REGISTRY:
        return {"error": "a built-in provider's name cannot be changed"}
    if old == new:
        return {"ok": True, "message": f"{new} unchanged"}

    cfg = _facade.load_config_safe()
    entries = list(cfg.get("custom_providers") or [])
    target = next((e for e in entries if str(e.get("name") or "") == old), None)
    if target is None:
        return {"error": f"no connected provider named {old!r}"}
    if any(str(e.get("name") or "") == new for e in entries):
        return {"error": f"a provider named {new!r} already exists"}
    target["name"] = new
    cfg["custom_providers"] = entries
    CONFIG_PATH.write_text(_json.dumps(cfg, indent=2))

    # the key follows the name (its VALUE is kept - never re-typed)
    old_env, new_env = dynamic_provider_env_name(old), dynamic_provider_env_name(new)
    with best_effort("settings.py:76 ENV_PATH.write_text('\\n'.join(kept) + '\\n')"):
        lines = ENV_PATH.read_text().splitlines() if ENV_PATH.exists() else []
        moved: dict[str, str] = {}
        kept = []
        for line in lines:
            name = line.split("=", 1)[0]
            if name in (old_env, f"{old_env}_BASE_URL"):
                moved[name.replace(old_env, new_env, 1)] = line.split("=", 1)[1] if "=" in line else ""
                continue
            kept.append(line)
        for name, value in moved.items():
            kept = [ln for ln in kept if not ln.startswith(f"{name}=")]
            kept.append(f"{name}={value}")
        ENV_PATH.write_text("\n".join(kept) + "\n")

    # the request override moves with it
    with _facade.contextlib.suppress(Exception):
        from suijin.server.providers.lib import provider_override, save_provider_override

        override = provider_override(old)
        if override:
            save_provider_override(new, override)

    # a stored model key like "old-model" or "old:model" follows the provider
    with best_effort('settings.py:100 CONFIG_PATH.write_text(_json.dumps(cfg, indent=2))'):
        for key in [k for k in cfg if k.startswith(f"{old}_")]:
            cfg[new + key[len(old):]] = cfg.pop(key)
        CONFIG_PATH.write_text(_json.dumps(cfg, indent=2))

    return {"ok": True, "message": f"{old} renamed to {new}"}


@router.post("/api/console/connections")
def connections_post(body: dict = Body(default={})):
    """Connect/clear a provider key. Keys live in the workspace .env —
    never in config.json, never in the db, never echoed back."""
    provider = str(body.get("providerId") or "")
    action = str(body.get("action") or "")
    env_names = {"z-ai": "ZAI_API_KEY", "zai": "ZAI_API_KEY",
                 "anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY",
                 "google": "GEMINI_API_KEY", "openrouter": "OPENROUTER_API_KEY",
                 "deepseek": "DEEPSEEK_API_KEY"}
    env_name = env_names.get(provider)
    if not env_name:
        # resolve from the registry — all 51 providers connect here
        with _facade.contextlib.suppress(Exception):
            from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

            spec = PROVIDER_REGISTRY.get(provider)
            if spec and spec.key_envs:
                env_name = spec.key_envs[0]
    if not env_name:
        # A DYNAMIC PROVIDER (operator 2026-12-15: the custom card answered
        # "unknown provider 'custom'"): a named provider the registry does not
        # list gets its key env derived from the name (<NAME>_API_KEY) and its
        # entry stored in custom_providers. "custom" alone is only the UI's
        # placeholder id for the card, never a provider.
        from suijin.server.providers.lib.registry import dynamic_provider_env_name

        name = _facade._custom_provider_name(provider)
        if not name:
            return JSONResponse({"error": "name the provider first"}, status_code=400)
        provider, env_name = name, dynamic_provider_env_name(name)
    env_path = _facade._env_write_path()
    lines = []
    with _facade.contextlib.suppress(OSError):
        lines = env_path.read_text().splitlines()
    # AN EMPTY KEY FIELD KEEPS THE SAVED KEY (operator 2026-12-17): connect only
    # rewrites the key it was given - it never wipes one just because the field was
    # left blank. Clearing is its own explicit action.
    if action == "connect" and not str(body.get("apiKey") or "").strip():
        kept = lines
    else:
        kept = [ln for ln in lines if not ln.startswith(f"{env_name}=")]
    if action == "connect" and str(body.get("apiKey") or "").strip():
        kept.append(f"{env_name}={str(body['apiKey']).strip()}")
        # BASE URL OVERRIDE + EXTRA FIELDS (Models page): <PROV>_BASE_URL
        # env override + per-provider extras in config provider_extras.
        base_url = str(body.get("baseUrl") or "").strip()
        kept = [ln for ln in kept if not ln.startswith(f"{env_name}_BASE_URL=")]
        if base_url:
            kept.append(f"{env_name}_BASE_URL={base_url}")
        extras = body.get("extras") or {}
        if isinstance(extras, dict) and extras:
            with best_effort('settings.py:160 CONFIG_PATH.write_text(_jx.dumps(cfgx, indent=2))'):
                cfgx = _facade.load_config_safe()
                px = dict(cfgx.get("provider_extras") or {})
                px[provider] = {k: str(v)[:200] for k, v in extras.items() if str(v).strip()}
                cfgx["provider_extras"] = px
                import json as _jx

                from suijin.server.platform.lib.config_loader import CONFIG_PATH

                CONFIG_PATH.write_text(_jx.dumps(cfgx, indent=2))
        # A provider the REGISTRY does not list keeps its own entry: name,
        # base URL, api style and model, so models listing, effort metadata
        # and the wire call all resolve it later (resolve_dynamic_provider).
        with _facade.contextlib.suppress(Exception):
            from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

            if provider not in PROVIDER_REGISTRY:
                _facade._save_custom_provider_entry(provider, {
                    "base_url": base_url,
                    "api_style": str(body.get("apiStyle") or ""),
                    "model": str(body.get("model") or ""),
                    "label": str(body.get("label") or ""),
                })
        message = f"{provider} connected."
    elif action in ("clear", "disconnect"):
        message = f"{provider} credential removed."
    else:
        return JSONResponse({"error": "nothing to do"}, status_code=400)
    with best_effort("settings.py:188 env_path.write_text('\\n'.join(kept) + '\\n')"):
        env_path.parent.mkdir(parents=True, exist_ok=True)
        env_path.write_text("\n".join(kept) + "\n")
    result = _facade.providers()
    return {**result, "message": message}

@router.get("/api/console/settings")
def settings_get():
    cfg = _facade._cfg()
    defs, values, sources = [], {}, {}
    model_keys = {"routing_worker_model", "model_1", "model_2", "model_3"}
    model_choices: list[str] = []
    with _facade.contextlib.suppress(Exception):
        model_choices = [m["value"] for m in _facade.available_models()["models"]][:400]
    for d in _facade._SETTING_DEFS:
        k = d["key"]
        cur = cfg.get(k, d["default"])
        cur = bool(cur) if d["kind"] == "boolean" else str(cur)
        choices = d.get("choices") or []
        if k in model_keys:
            choices = ([""] if k in ("model_2", "model_3") else []) + model_choices
            if cur and cur not in choices:
                choices = [cur] + choices
        defs.append({**d, "choices": choices, "operatorOnly": False})
        values[k] = cur
        sources[k] = "global"
    return {"settings": values, "sources": sources, "definitions": defs,
            "defaultWriteLayer": "global", "persisted": True}

@router.patch("/api/console/settings")
def settings_patch(body: dict = Body(default={})):
    key = str(body.get("key") or "")
    val = body.get("value")
    defs = {d["key"]: d for d in _facade._SETTING_DEFS}
    if key not in defs:
        return JSONResponse({"error": f"unknown setting '{key}'"}, status_code=400)
    if defs[key]["kind"] == "boolean":
        val = bool(val)
    elif str(val) == "none" or str(val) == "0":
        val = 0 if key == "swarm_turn_cap" else ("" if key == "model_2" or key == "model_3" else val)
    if key in {"routing_worker_model", "model_1", "model_2", "model_3"} and str(val).strip():
        # THE 1211 GUARD (operator 2026-11-30: the settings stored a truncated
        # id — "zai:glm-5.3-fl" — and every agent answered Unknown Model): a
        # model setting must be an id some provider actually lists. The
        # qualifier's answer must round-trip to the same wire model, else the
        # value is corrupt and refused with words.
        candidate = str(val).strip()
        with _facade.contextlib.suppress(Exception):
            qualified = _facade._qualified_model(candidate)
            wire = qualified.split(":", 1)[1] if ":" in qualified else qualified
            listed = any(
                str(m.get("value") or "") == qualified or str(m.get("value") or "").endswith(":" + wire) or str(m.get("label") or "") == wire
                for m in _facade.available_models()["models"]
            )
            if not listed:
                return JSONResponse(
                    {"error": f"'{candidate}' is not a model any provider lists — pick one from the model list"},
                    status_code=400,
                )
    if key in {"routing_worker_model", "model_1", "model_2", "model_3"} and str(val).strip():
        # PROVIDER AND MODEL MOVE TOGETHER (operator 2026-12-20, the zai-icon root):
        # model_1 used to be writable WITHOUT its provider, leaving an incoherent
        # config (provider=zai, model_1=subq-savant-1.4) that every surface then
        # mislabeled. A qualified "provider:model" carries its provider; a bare id
        # resolves to the provider that lists it. One write = one coherent pair.
        candidate = str(val).strip()
        head = candidate.split(":", 1)[0].strip().lower()
        resolved = ""
        with _facade.contextlib.suppress(Exception):
            if ":" in candidate and head:
                from suijin.server.web.console.models_providers import _provider_key

                resolved = _provider_key(head)
            if not resolved:
                wanted = candidate.split(":", 1)[-1].strip().lower()
                for m in _facade.available_models()["models"]:
                    if str(m.get("id") or "").strip().lower() == wanted or str(m.get("value") or "").strip().lower() == candidate.lower():
                        resolved = str(m.get("provider") or "").strip()
                        break
        if resolved:
            cfg = _facade._cfg()
            cfg[key] = candidate if key != "model_1" else candidate.split(":", 1)[-1]
            cfg["provider"] = "zai" if resolved == "z-ai" else resolved
            cfg[f"{cfg['provider']}_model"] = candidate.split(":", 1)[-1] if ":" in candidate else candidate
            _facade._cfg_save(cfg)
            if key in {"routing_worker_model", "model_1", "model_2", "model_3", "model_1_effort"}:
                _facade._runtime_cache.update(value=None, at=0.0)
            return _facade.settings_get()
    _facade._cfg_save({key: val})
    if key in {"routing_worker_model", "model_1", "model_2", "model_3", "model_1_effort"}:
        # THE HERO READS THIS CACHE (operator 2026-12-05: changed M1 in Settings, the hero did
        # not render it): a saved model invalidates it at once instead of after 30 seconds.
        _facade._runtime_cache.update(value=None, at=0.0)
    return _facade.settings_get()

@router.post("/api/console/settings/reset")
def settings_reset(body: dict = Body(default={})):
    keys = body.get("keys") or []
    defs = {d["key"]: d for d in _facade._SETTING_DEFS}
    restore = {k: defs[k]["default"] for k in keys if k in defs}
    _facade._cfg_save(restore)
    return _facade.settings_get()

@router.get("/api/console/runtime")
def runtime_get():
    cfg = _facade.load_config_safe()
    return {"runtime": _facade._runtime(), "effort": str(cfg.get("model_1_effort") or cfg.get("reasoning_effort") or "medium")}

@router.patch("/api/console/runtime")
def runtime_patch(body: dict = Body(default={})):
    """Persist the selected provider/model/effort to config.json — the ONE
    source the snapshot's runtime reads, so the choice reflects everywhere.

    EFFORT IS CHECKED AGAINST THE MODEL (operator 2026-12-02): an effort the model does not
    accept is refused here with the list it does accept, instead of crashing the first call."""
    cfg = _facade.load_config_safe()
    provider = str(body.get("providerId") or "").strip()
    model = str(body.get("model") or "").strip()
    effort = str(body.get("effort") or "").strip().lower()
    if effort:
        target_provider = provider or str(cfg.get("provider") or "")
        target_model = model or str(cfg.get("model_1") or _facade._active_model_id(cfg))
        with _facade.contextlib.suppress(Exception):
            from suijin.server.providers.lib.model_meta import supported_effort_levels

            allowed = supported_effort_levels(target_provider, target_model, cfg)
            if allowed and effort not in allowed:
                return JSONResponse(
                    {"error": f"{target_model} accepts {', '.join(allowed)} — not {effort}."},
                    status_code=400,
                )
    if provider:
        cfg["provider"] = "zai" if provider == "z-ai" else provider
    if model:
        key = "zai_model" if provider in ("z-ai", "zai") else f"{provider}_model"
        cfg[key] = model
        cfg["model_1"] = model  # the leader/primary — reflects everywhere
        # THE MODEL CHANGED → the carried effort must be the NEW model's (the same tester
        # bug the session picker fixed): a level it refuses resets to the default instead
        # of persisting an invalid pair.
        target_provider = str(cfg.get("provider") or "")
        cfg["model_1_effort"] = _facade._effort_for_model(target_provider, model, str(cfg.get("model_1_effort") or ""), cfg)
    if effort:
        cfg["model_1_effort"] = effort  # what m1 runs at; the hero writes here
    routing = dict(cfg.get("model_routing") or {})
    if effort and model:
        routing["planner"] = model
        cfg["model_routing"] = routing
    with best_effort('settings.py:307 CONFIG_PATH.write_text(_json.dumps(cfg, indent=2))'):
        import json as _json

        from suijin.server.platform.lib.config_loader import CONFIG_PATH

        CONFIG_PATH.write_text(_json.dumps(cfg, indent=2))
    # The reader caches for 30s: answer with what was just written, never with what was cached before.
    _facade._runtime_cache.update(value=None, at=0.0)
    return {"ok": True, "runtime": _facade._runtime(), "effort": str(cfg.get("model_1_effort") or cfg.get("reasoning_effort") or "medium")}


__all__ = ['_cfg', '_cfg_save', 'connections_post', 'runtime_get', 'runtime_patch', 'settings_get', 'settings_patch', 'settings_reset']
