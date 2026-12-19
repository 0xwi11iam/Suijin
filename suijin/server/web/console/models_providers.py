"""console_api · models_providers — moved out of the one file, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException  # noqa: E402,F401
from fastapi.responses import JSONResponse  # noqa: E402,F401

import suijin.server.web.console_api as _facade  # the shared core + state

router = APIRouter()  # this domain's routes; assembled into the console router

def _catalog_index() -> dict:
    """EXP id -> full catalog entries (title/target/class).

    Legacy findings stored a 150-char truncated title and no target. The
    exploit catalog still has the full title and target; join on EXP id +
    the stored prefix so the Findings page can show both.
    """
    now = _facade.time.time()
    if now - float(_facade._CATALOG_INDEX_CACHE.get("at") or 0) < 60:
        return _facade._CATALOG_INDEX_CACHE.get("index") or {}
    index: dict[str, list[dict]] = {}
    roots = [_facade._ws() / "artifacts" / "exploits"]
    engagements = _facade._ws() / "engagements"
    if engagements.is_dir():
        roots.extend(sorted(engagements.glob("*/exploits")))
    with _facade.contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _reg
        roots.extend(sorted(_reg.targets_root().glob("*/swarms/*/exploits")))
    for root in roots:
        if not root.is_dir():
            continue
        for path in list(root.glob("catalog.json")) + list(root.glob("*/catalog.json")):
            with _facade.contextlib.suppress(Exception):
                data = _facade.json.loads(path.read_text())
                for eid, entry in (data.get("entries") or {}).items():
                    if not isinstance(entry, dict):
                        continue
                    title = str(entry.get("title") or "").strip()
                    if not title:
                        continue
                    last = entry.get("last_run") or {}
                    index.setdefault(str(eid).upper(), []).append({
                        "title": title,
                        "target": str(entry.get("target") or "").strip(),
                        "class": str(entry.get("class") or "").strip(),
                        "description": str(entry.get("description") or "").strip(),
                        "poc": entry.get("poc") or [],
                        "last_run": str((last.get("output") if isinstance(last, dict) else "") or ""),
                    })
    _facade._CATALOG_INDEX_CACHE.update(at=now, index=index)
    return index

def _catalog_entry_for(rec: dict) -> dict | None:
    exp = str(rec.get("expId") or "").strip().upper()
    if not exp:
        return None
    prefix = str(rec.get("title") or "")[:60].casefold()
    for entry in _facade._catalog_index().get(exp, []):
        full = str(entry.get("title") or "").casefold()
        if full.startswith(prefix[:40]) or prefix.startswith(full[:40]):
            return entry
    return None

def _provider_key(head: str) -> str:
    """"z-ai", "z.ai", "Z.AI", "zai" → the registry key "zai" — 0's model picker
    speaks vendor keys, the registry speaks provider keys, and the 1211 walk
    (2026-11-30) showed what happens when the two meet untranslated."""
    clean = _facade.re.sub(r"[^a-z0-9]", "", str(head or "").lower())
    if not clean:
        return ""
    with _facade.contextlib.suppress(Exception):
        from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

        for key in PROVIDER_REGISTRY:
            if clean == _facade.re.sub(r"[^a-z0-9]", "", key.lower()):
                return key
    return _facade._VENDOR_ALIASES.get(clean, "")

def _provider_diagnostics(configured: bool, verified: bool | None = None,
                          status: int | None = None, error: str | None = None) -> dict:
    """Honest per-provider diagnostics. A saved key is NOT "verified" — it's
    "key saved · untested" until a real ping succeeds. verified=None means
    we haven't pinged (the default); verified True/False is a live result."""
    if not configured:
        return {"valid": False, "reason": None, "message": "not connected"}
    if verified is True:
        return {"valid": True, "reason": "verified", "message": "verified"}
    if verified is False:
        msg = f"failing ({status})" if status else "failing"
        if error:
            msg = f"{msg}: {error[:160]}"
        return {"valid": False, "reason": "failing", "message": msg}
    # A saved key reads "saved" — not an alarm category (operator 2026-12-07:
    # drop the untested surface). Verify-all still pings for real.
    return {"valid": False, "reason": "saved", "message": "key saved"}

def _provider_verify_state(provider_id: str) -> dict | None:
    import time as _t

    entry = _facade._verify_results.get(provider_id)
    if entry and _t.time() - entry.get("at", 0) < _facade._VERIFY_TTL_S:
        return entry
    return None

@router.get("/api/console/providers")
def providers():
    """Every provider in the registry with its real state: which ones have a key, which one is
    active, and — from the last real verify — which was tested. Nothing hardcoded: until
    2026-11-28 this listed Z.ai and four "unconfigured" names while the active provider (another
    one) was not on the page at all."""
    cfg = _facade._cfg()
    runtime = _facade._runtime() or {}
    active_id = str(runtime.get("providerId") or "")
    provs = []
    for entry in _facade.provider_catalog()["providers"]:
        key, label = str(entry["key"]), str(entry["label"])
        display = "z-ai" if key == "zai" else key  # the id the console has always used for Z.ai
        configured = bool(entry.get("configured"))
        provs.append(
            {
                "id": display,
                "key": key,
                "label": label,
                "methods": ["api-key"],
                "configured": configured,
                "source": "env" if configured else None,
                "connectionIdentity": f"suijin-{display}" if configured else None,
                "active": key == active_id or display == active_id,
                "diagnostics": _facade._cached_diagnostics(display, configured),
                "accounts": (
                    [{"accountId": "suijin", "kind": "api-key", "active": True, "label": "api key", "status": "active"}]
                    if configured
                    else []
                ),
                "auth": {
                    "phase": "connected" if configured else "unconfigured",
                    "message": "connected" if configured else f"no key saved for {label}",
                    "lines": [],
                    "verificationUrl": None,
                    "userCode": None,
                    "available": True,
                },
                "configuration": {"model": entry.get("defaultModel") or cfg.get(f"{key}_model") or ""},
            }
        )
    provs.sort(key=lambda p: (not p["active"], not p["configured"], p["label"]))
    return {
        "providers": provs,
        "active": active_id,
        "preference": {
            "providerId": active_id,
            "model": runtime.get("model"),
            "connectionIdentity": f"suijin-{active_id}",
        }
        if active_id
        else None,
    }

@router.get("/api/console/models")
def models():
    """The model catalog for the console's pickers: the CONFIGURED providers'
    real model ids (the same source available-models uses), never a
    hardcoded placeholder list attributed to whatever provider happens to be
    active (operator 2026-12-18: a SubQ-configured machine listed GLM models
    under SubQ's name). Unconfigured providers contribute nothing; the
    configured pick is always present even when a live listing is empty."""
    cfg = _facade._cfg()
    primary = _facade._active_model_id(cfg)
    provider = str(cfg.get("provider") or "zai")
    routing = cfg.get("model_routing") or {}
    cat: list[dict] = []
    seen: set[tuple[str, str]] = set()
    # the active provider's rows come first - the picker leads with what runs
    configured = sorted(
        (entry for entry in _facade.provider_catalog()["providers"] if entry.get("configured")),
        key=lambda entry: entry["key"] != provider,
    )
    for entry in configured:
        key = entry["key"]
        for mid in _facade._provider_model_ids(key):
            if (key, mid) in seen:
                continue
            seen.add((key, mid))
            cat.append({"id": mid, "provider": key, "price": "", "contextWindowTokens": 0, "source": "provider"})
    # the operator's own pick is always a row, live listing or not
    for pick in (primary, str(cfg.get("model") or "")):
        pick = pick.split(":", 1)[-1]
        if pick and (provider, pick) not in seen:
            seen.add((provider, pick))
            cat.insert(0, {"id": pick, "provider": provider, "price": "", "contextWindowTokens": 0, "source": "account"})
    return {"models": cat, "providerId": provider, "diagnostics": [],
            "roles": [routing.get("planner") or "planner", routing.get("worker") or primary]}

@router.get("/api/console/models-dev")
def models_dev():
    """models.dev's live catalog — provider/model metadata (context
    windows, pricing, modes). Cached 10 minutes in-process."""
    import time as _t

    if _facade._models_dev_cache["data"] and _t.time() - _facade._models_dev_cache["at"] < 600:
        return _facade._models_dev_cache["data"]
    import urllib.request

    with _facade.contextlib.suppress(Exception):
        req = urllib.request.Request("https://models.dev/api.json",
                                     headers={"User-Agent": "suijin"})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = _facade.json.loads(r.read().decode())
        _facade._models_dev_cache.update(data=data, at=_t.time())
        return data
    return {"error": "models.dev unreachable"}

def _key_value_for(key: str, spec_key_env: str | None, override: dict | None = None) -> str:
    """The operator's actual key for a provider: .env / os.environ —
    the VALUE, not a bool (the models fetch must authenticate)."""
    import os as _os

    candidates = []
    if spec_key_env:
        candidates.append(spec_key_env)
    base_env = key.upper().replace("-", "_") + "_API_KEY"
    candidates.append(base_env)
    if (override or {}).get("auth", {}).get("keyEnv"):
        candidates.append(str(override["auth"]["keyEnv"]))
    wanted = set(candidates)
    with _facade.contextlib.suppress(OSError):
        env_path = _facade._env_write_path()
        for ln in env_path.read_text(errors="replace").splitlines():
            if "=" in ln:
                name, _, value = ln.partition("=")
                if name.strip() in wanted and value.strip():
                    return value.strip()
    for name in wanted:
        v = _os.environ.get(name)
        if v:
            return v
    return ""

@router.get("/api/console/providers/{key}/models")
def provider_live_models(key: str):
    """Live model list FROM THE PROVIDER with the operator's key — what
    the key can actually serve. Auth built exactly like the wire call
    (field 2026-11-17: the old path read os.environ only → 401 because
    the web server never loads .env into the process)."""
    import urllib.request

    from suijin.server.providers.lib import provider_override as _get_override
    from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

    catalog = _facade.provider_catalog()
    entry = next((p for p in catalog["providers"] if p["key"] == key), None)
    override = _get_override(key)
    spec = PROVIDER_REGISTRY.get(key)
    if spec is None:
        # A DYNAMIC PROVIDER: the connect saved its entry (base URL, model)
        # in custom_providers and its key in <NAME>_API_KEY. The stored
        # entry is the source here, exactly like the wire call reads it.
        from suijin.server.providers.lib.registry import resolve_dynamic_provider

        spec = resolve_dynamic_provider(key, _facade.load_config_safe())
    key_env = (entry or {}).get("keyEnv") or (spec.key_envs[0] if spec and spec.key_envs else "")
    api_key = _facade._key_value_for(key, key_env, override)
    base = str(override.get("baseUrl") or (entry or {}).get("baseUrl") or (spec.base_url if spec else "") or "")
    if "{account_id}" in base:
        account = str((override.get("extras") or {}).get("account_id")
                      or (_facade.load_config_safe().get("provider_extras") or {}).get(key, {}).get("account_id") or "")
        base = base.replace("{account_id}", account) if account else ""
    if not base:
        return {"models": [], "note": "no base URL configured for this provider", "source": "none"}
    is_local = key in _facade._LOCAL_PROVIDERS
    headers = {"Content-Type": "application/json"}
    if api_key and not is_local:
        headers["Authorization"] = f"Bearer {api_key}"
    models_path = "/api/tags" if key == "ollama" else "/models"
    try:
        req = urllib.request.Request(f"{base.rstrip('/')}{models_path}", headers=headers)
        with urllib.request.urlopen(req, timeout=15) as r:
            data = _facade.json.loads(r.read().decode())
        if isinstance(data, dict) and "models" in data and key == "ollama":
            ids = [m.get("name") for m in data["models"] if m.get("name")]
        else:
            ids = [m.get("id") for m in (data.get("data") or data.get("models") or []) if m.get("id")]
        return {"models": sorted(set(ids)), "count": len(ids), "source": "provider"}
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:160]
        note = f"provider list failed ({e.code}) — showing the models.dev catalog"
        fallback = _facade._models_dev_models_for(key)
        return {"models": fallback, "source": "models.dev", "note": note, "detail": detail}
    except Exception as e:  # noqa: BLE001
        fallback = _facade._models_dev_models_for(key)
        return {"models": fallback, "source": "models.dev",
                "note": f"{type(e).__name__}: {str(e)[:120]} — showing the models.dev catalog"}

def _models_dev_models_for(key: str) -> list[str]:
    """models.dev's model ids for a provider (the accurate catalog when
    the provider's own list endpoint fails)."""
    data = _facade.models_dev()
    if not isinstance(data, dict) or "error" in data:
        return []
    alias = {"z-ai": "zai", "zhipu": "zai"}
    entry = data.get(key) or data.get(alias.get(key, "")) or {}
    return sorted((entry.get("models") or {}).keys())

def _avatar_sources_github(user: str) -> list[str]:
    """unavatar answers a bare avatar; the GitHub API answers its URL and covers
    the hours unavatar throttles."""
    import urllib.request

    sources = [f"https://unavatar.io/github/{user}?fallback=false"]
    with _facade.contextlib.suppress(Exception):
        req = urllib.request.Request(
            f"https://api.github.com/users/{user}",
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            avatar = _facade.json.loads(r.read().decode()).get("avatar_url")
        if avatar:
            sources.append(str(avatar))
    return sources

def _avatar_sources_huggingface(user: str) -> list[str]:
    """Community fine-tuners (Sao10K, TheDrummer, Undi95, …) only exist on
    Hugging Face; the user overview names the avatar."""
    import urllib.request

    sources: list[str] = []
    with _facade.contextlib.suppress(Exception):
        req = urllib.request.Request(
            f"https://huggingface.co/api/users/{user}/overview", headers={"User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            avatar = _facade.json.loads(r.read().decode()).get("avatarUrl")
        if avatar:
            sources.append(avatar if str(avatar).startswith("https://") else f"https://huggingface.co{avatar}")
    return sources

@router.get("/api/console/provider-icon/github/{user}")
def provider_icon_github(user: str):
    """GitHub org/user avatar — for tools that only live on GitHub
    (gobuster/OJ, ffuf/joohoi, …). Same cache, same rules."""
    import re as _re

    usr = str(user or "").strip()
    if not _re.fullmatch(r"[A-Za-z0-9._-]{1,60}", usr):
        from fastapi import Response

        return Response(status_code=404)
    return _facade._cached_avatar(f"github_{usr}", _facade._avatar_sources_github(usr))

@router.get("/api/console/provider-icon/huggingface/{user}")
def provider_icon_huggingface(user: str):
    """Hugging Face user avatar — for model makers that only exist there."""
    import re as _re

    usr = str(user or "").strip()
    if not _re.fullmatch(r"[A-Za-z0-9._-]{1,60}", usr):
        from fastapi import Response

        return Response(status_code=404)
    return _facade._cached_avatar(f"huggingface_{usr}", _facade._avatar_sources_huggingface(usr))

@router.get("/api/console/provider-icon/{domain}")
def provider_icon(domain: str):
    """Provider logo from a cached local copy.

    Field 2026-11-17: logo.clearbit.com is unreachable on this network
    (000) and browser-side favicon fetches were flaky — so the server
    fetches once, caches to the workspace, and serves the bytes. No
    artwork found serves a transparent placeholder, never a 404: a 404
    logged a browser console error on every full-list load (open item 9).
    """
    import re as _re
    import urllib.request

    from fastapi import Response

    dom = str(domain or "").strip().lower()
    if not _re.fullmatch(r"[a-z0-9.-]{2,80}", dom):
        return Response(status_code=404)
    cache_dir = _facade._ws() / "cache" / "provider-icons"
    cache_dir.mkdir(parents=True, exist_ok=True)
    headers = {"Cache-Control": "public, max-age=604800"}
    for ext, media in ((".png", "image/png"), (".svg", "image/svg+xml"), (".ico", "image/vnd.microsoft.icon")):
        cached = cache_dir / f"{dom}{ext}"
        if cached.exists() and cached.stat().st_size > 50:
            return Response(cached.read_bytes(), media_type=media, headers=headers)
    sources = (
        f"https://unavatar.io/{dom}",
        f"https://www.google.com/s2/favicons?domain={dom}&sz=64",
        f"https://icons.duckduckgo.com/ip3/{dom}.ico",
    )
    for src in sources:
        try:
            req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = r.read()
                ctype = r.headers.get_content_type() or "image/png"
            if len(data) > 50:
                head = data[:400].lstrip().lower()
                if data[:8] == b"\x89PNG\r\n\x1a\n":
                    ext, ctype = ".png", "image/png"
                elif data[:4] == b"\x00\x00\x01\x00":
                    ext, ctype = ".ico", "image/vnd.microsoft.icon"
                elif b"<svg" in head or head.startswith(b"<?xml"):
                    ext, ctype = ".svg", "image/svg+xml"
                else:
                    continue  # not an image — try the next source
                (cache_dir / f"{dom}{ext}").write_bytes(data)
                return Response(data, media_type=ctype, headers=headers)
        except Exception:  # noqa: BLE001
            continue
    return Response(_facade._TRANSPARENT_PNG, media_type="image/png", headers=_facade._PLACEHOLDER_HEADERS)

@router.get("/api/console/model-efforts")
def model_efforts(provider: str = "", model: str = ""):
    """THE EFFORT VALUES THIS MODEL REALLY ACCEPTS (operator 2026-12-02: "some models have
    xhigh, some have max... if you try a call with xhigh to glm it will crash").

    models.dev indexes the WIRE model, not our qualified id (operator 2026-12-03: "it is not
    numes/deepseek/deepseek-v4.1-flash:free, it is the model itself"). The provider comes from
    the request or the config, and a leading `<provider>:` is stripped before the lookup.
    An empty list is honest — models.dev had nothing or could not be reached — and the UI then
    offers the manual levels instead of pretending the model has no switch."""
    cfg = _facade.load_config_safe()
    prov = str(provider or cfg.get("provider") or "").strip()
    wire = _facade._wire_model(str(model or cfg.get("model_1") or ""), prov)
    levels: list[str] = []
    with _facade.contextlib.suppress(Exception):
        from suijin.server.providers.lib.model_meta import supported_effort_levels
        from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

        # the config provider is a guess; models.dev is organised by VENDOR. Sweep the registry
        # so "glm-5.3-flash" finds zai even when the active provider is something else.
        seen = [prov, *[k for k in PROVIDER_REGISTRY if k != prov]]
        for candidate in seen:
            levels = supported_effort_levels(candidate, wire, cfg)
            if levels:
                prov = candidate
                break
    if levels:
        return {"efforts": levels, "default": levels[len(levels) // 2], "source": "models.dev", "model": wire}
    return {"efforts": [], "default": "", "source": "unavailable", "model": wire,
            "note": "models.dev has no effort list for this model (or was unreachable) — pick a level manually."}

@router.get("/api/console/provider-override/{key}")
def provider_override_get(key: str):
    from suijin.server.providers.lib import provider_override as _get

    return {"key": key, "override": _get(key)}

@router.put("/api/console/provider-override/{key}")
def provider_override_put(key: str, body: dict = Body(default={})):
    """Save the REAL request-config JSON for a provider — the engine
    merges it verbatim into every call (validated before storing)."""
    from suijin.server.providers.lib import save_provider_override

    ov = body.get("override")
    if not isinstance(ov, dict):
        return JSONResponse({"error": "override must be an object"}, status_code=400)
    base = str(ov.get("baseUrl") or "").strip()
    if base and not base.startswith(("http://", "https://")):
        return JSONResponse({"error": "baseUrl must be http(s)"}, status_code=400)
    auth = ov.get("auth")
    if auth is not None and not isinstance(auth, dict):
        return JSONResponse({"error": "auth must be an object"}, status_code=400)
    for field in ("query", "body", "paths", "modelMapping"):
        v = ov.get(field)
        if v is not None and not isinstance(v, dict):
            return JSONResponse({"error": f"{field} must be an object"}, status_code=400)
    save_provider_override(key, ov)
    return {"ok": True, "key": key, "override": ov}

@router.post("/api/console/provider-override/{key}/test")
def provider_override_test(key: str, body: dict = Body(default={})):
    """Fire a REAL 1-token call through the stored (or inline) override —
    the operator sees the raw response or the raw error."""
    ov = body.get("override")
    if isinstance(ov, dict) and ov:
        from suijin.server.providers.lib import save_provider_override as _save

        _save(key, ov)
    return _facade._ping_provider(key, ov if isinstance(ov, dict) else None,
                          str(body.get("model") or ""))

@router.post("/api/console/providers/{key}/verify")
def provider_verify(key: str):
    """Diagnostics honesty: what a provider ACTUALLY does right now. The
    result is persisted (5 min TTL) so doctor/providers reflect it."""
    result = _facade._ping_provider(key)
    # store under BOTH the display id the UI sends ("z-ai") and the registry
    # key the ping normalized to ("zai") — lookups use the display id.
    _facade._store_verify_result(key, result)
    normalized = {"z-ai": "zai", "zhipu": "zai"}.get(key)
    if normalized and normalized != key:
        _facade._store_verify_result(normalized, result)
    return result

def _provider_model_ids(key: str) -> list[str]:
    """Cached live list for one provider; falls back to models.dev."""
    import time as _t

    cache = getattr(_provider_model_ids, "_cache", None)
    if cache is None:
        cache = {}
        _provider_model_ids._cache = cache
    entry = cache.setdefault(key, {"at": 0.0, "ids": []})
    if entry["ids"] and _t.time() - entry["at"] < 300:
        return entry["ids"]
    ids: list[str] = []
    with _facade.contextlib.suppress(Exception):
        from suijin.server.providers.lib import provider_override

        ov = provider_override(key) or {}
        import urllib.request

        catalog = _facade.provider_catalog()
        spec_entry = next((p for p in catalog["providers"] if p["key"] == key), None)
        base = str(ov.get("baseUrl") or (spec_entry or {}).get("baseUrl") or "")
        if "{account_id}" in base:
            account = str((ov.get("extras") or {}).get("account_id") or
                          (_facade.load_config_safe().get("provider_extras") or {}).get(key, {}).get("account_id") or "")
            base = base.replace("{account_id}", account) if account else ""
        if base.startswith(("http://", "https://")):
            key_env = (spec_entry or {}).get("keyEnv") or ""
            api_key = _facade._key_value_for(key, key_env, ov)
            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            path = "/api/tags" if key == "ollama" else "/models"
            req = urllib.request.Request(f"{base.rstrip('/')}{path}", headers=headers)
            with urllib.request.urlopen(req, timeout=6) as r:
                data = _facade.json.loads(r.read().decode())
            if key == "ollama":
                ids = [m.get("name") for m in data.get("models", []) if m.get("name")]
            else:
                ids = [m.get("id") for m in (data.get("data") or data.get("models") or []) if m.get("id")]
    if not ids:
        ids = _facade._models_dev_models_for(key)
    entry.update(at=_t.time(), ids=sorted(set(str(i) for i in ids if i))[:300])
    return entry["ids"]


__all__ = ['_avatar_sources_github', '_avatar_sources_huggingface', '_catalog_entry_for', '_catalog_index', '_key_value_for', '_models_dev_models_for', '_provider_diagnostics', '_provider_key', '_provider_model_ids', '_provider_verify_state', 'model_efforts', 'models', 'models_dev', 'provider_icon', 'provider_icon_github', 'provider_icon_huggingface', 'provider_live_models', 'provider_override_get', 'provider_override_put', 'provider_override_test', 'provider_verify', 'providers']
