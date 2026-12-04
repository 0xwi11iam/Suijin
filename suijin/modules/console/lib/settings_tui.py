"""Suijin Settings — a Rich TUI (no external TUI framework).

The house pattern, like every other console surface: rich Console +
Panel + Table, one owner of stdin, and every action failure-isolated. The
editor is line-oriented, so the whole class of render-echo bugs
(navigation writing into config) is gone by construction — a value
changes only when the operator types it and presses Enter.

  ↑/↓ or j/k   move        Enter  edit the field
  m            fetch the provider's LIVE model ids, pick one
  s            save        q / Ctrl+C   quit (nothing saved unless s)

NOTHING IS HARDCODED: the provider list is built from the provider
registry (50 sources: cloud, aggregator, local) plus the bespoke
code-path providers discovered from the dispatch itself, plus any
custom:<name> boxes in config.json. Model ids are FETCHED from the
provider's own /models endpoint (with a timeout and an honest failure
line) — never a stale static list. Off-TTY prints the same summary:
Settings always opens, even headless.
"""

from __future__ import annotations

import ast
import contextlib
import json
import os
import sys
import time
from collections import OrderedDict
from pathlib import Path

from rich.console import Console
from rich.table import Table


# The ONE config path (2026-11-01, the split fix): the loader's truth —
# respects SUIJIN_CONFIG and profiles. The hand-rolled <repo>/config.json
# path below is DEAD; the only thing it still does is the one-time
# MIGRATION of stranded edits (see load_state).
def _loader_config_path() -> str:
    from suijin.modules.platform.lib.config_loader import CONFIG_PATH

    return str(CONFIG_PATH)


CONFIG_PATH = _loader_config_path()

#: the DEAD tree file the old editor wrote to — kept ONLY for migration
_LEGACY_TREE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), "config.json"
)


def _migrate_stranded_edits(cfg: dict) -> str | None:
    """One-time rescue of edits the old editor stranded in the tree file
    (it wrote <repo>/config.json while the loader read the platform one —
    the 'changes never apply' bug). Merges ONLY provider/model keys the
    live config lacks; never overwrites, never deletes."""
    try:
        if os.path.realpath(_LEGACY_TREE_PATH) == os.path.realpath(CONFIG_PATH):
            return None
        if not os.path.isfile(_LEGACY_TREE_PATH):
            return None
        legacy = json.loads(Path(_LEGACY_TREE_PATH).read_text())
        if not isinstance(legacy, dict):
            return None
        merged = []
        # provider migrates ONLY when the live config has none — a differing
        # live provider WINS (it may be newer, set by hand or another surface)
        if not str(cfg.get("provider") or "").strip() and str(legacy.get("provider") or "").strip():
            cfg["provider"] = legacy["provider"]
            merged.append("provider")
        prov = str(cfg.get("provider") or "")
        mk = f"{prov}_model"
        # the model rescues only when the live config never got one
        if prov and str(legacy.get(mk) or "").strip() and not str(cfg.get(mk) or "").strip():
            cfg[mk] = legacy[mk]
            merged.append(mk)
        return (
            f"migrated stranded edits from the old settings file: {', '.join(merged)} (saved on your next 's')"
            if merged
            else None
        )
    except Exception:  # noqa: BLE001 — migration never blocks the editor
        return None


#: how long a live model fetch may take before we say so and move on
MODEL_FETCH_TIMEOUT = 8.0
#: a model list longer than this is summarized (the pick prompt scrolls)
MODEL_LIST_CAP = 40
#: the config key holding the model for a provider ("<provider>_model")
MODEL_KEY_SUFFIX = "_model"


def _bespoke_provider_keys() -> list[str]:
    """Providers with their own code path (`if provider == ...` branches in
    the provider layer) — DISCOVERED from that dispatch, not a hand-kept
    list, so a new bespoke provider shows up here on its own."""
    keys: list[str] = []
    with contextlib.suppress(Exception):
        from suijin.modules.providers.lib import __file__ as prov_file

        tree = ast.parse(Path(prov_file).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare) or len(node.ops) != 1:
                continue
            op = node.ops[0]
            if not isinstance(op, (ast.Eq, ast.In)):
                continue
            left = node.left
            name = left.id if isinstance(left, ast.Name) else None
            if name not in ("provider", "p", "prov", "_provider"):
                continue
            for cmp_node in node.comparators:
                if isinstance(cmp_node, ast.Constant) and isinstance(cmp_node.value, str):
                    keys.append(cmp_node.value)
                elif isinstance(cmp_node, (ast.Tuple, ast.List, ast.Set)):
                    for elt in cmp_node.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            keys.append(elt.value)
    return sorted(dict.fromkeys(keys))


def _custom_provider_choices(config: dict | None = None) -> list[str]:
    """custom:<name> boxes the operator declared in config.json."""
    out = []
    try:
        cfg = config if isinstance(config, dict) else {}
        if not cfg:
            cfg = json.loads(Path(CONFIG_PATH).read_text()) if os.path.isfile(CONFIG_PATH) else {}
        for entry in cfg.get("custom_providers") or []:
            name = str(entry.get("name", "")).strip()
            if name:
                out.append(f"custom:{name}")
    except Exception:  # noqa: BLE001 — Settings must open even headless
        pass
    return out


def provider_choices(config: dict | None = None) -> list[str]:
    """Every provider the operator can pick: the registry (cloud +
    aggregator + local), the bespoke code-path providers, and customs.
    Fully dynamic — a new registry row appears here with no edit."""
    out: list[str] = []
    with contextlib.suppress(Exception):
        # ONE SOURCE (audit 2026-12-03): the curated KEY lists lagged the
        # registry — 55 providers were advertised by the API/registry but not
        # selectable in settings. The registry is the authority.
        from suijin.modules.providers.lib.registry import PROVIDER_REGISTRY

        out.extend(PROVIDER_REGISTRY.keys())
    out.extend(_bespoke_provider_keys())
    out.extend(_custom_provider_choices(config))
    return list(dict.fromkeys(k for k in out if k))


# ---- Field definitions: (type, extra[, provider filter]) ----
# Types: choice | string | model | bool | int | float
#   choice = a fixed set (endpoints, posture — stable enums)
#   model  = a MODEL ID: freeform, with `m` fetching the live list
# The provider list is NOT here — it is dynamic (registry + bespoke +
# customs); see provider_choices().
ALL_FIELDS = OrderedDict(
    [
        # ---- Provider (choices resolved at render time) ----
        ("provider", ("provider", None)),
        # ---- Effort tier: the standing reasoning-effort default ----
        ("intelligence", ("choice", ["low", "medium", "high", "max"])),
        # ---- Model ids: freeform + live fetch. The field name doubles as
        # the config key ("zai_model" is the zai model). ----
        ("deepseek_model", ("model", None, ["deepseek"])),
        # zai_endpoint: "coding" = GLM Coding Plan subscription quota (default;
        # burns plan credits). "paas" = pay-as-you-go per-token USD billing.
        # Same key, but a plan key on paas (or PAYG on coding) returns 403.
        ("zai_endpoint", ("choice", ["coding", "paas"], ["zai"])),
        ("zai_model", ("model", None, ["zai"])),
        ("gemini_model", ("model", None, ["gemini"])),
        ("anthropic_model", ("model", None, ["anthropic"])),
        ("final_model_id", ("model", None, ["huggingface"])),
        ("sentinel_model_id", ("model", None, ["huggingface"])),
        # ---- Universal fields (all providers) ----
        ("posture", ("choice", ["assertive", "recon"])),
        ("temperature", ("float", (0.0, 2.0))),
        ("max_tokens_per_request", ("int", (1, 128000))),
        ("context_window", ("int", (0, 10_000_000))),
        ("max_iterations", ("int", (1, 1000000))),
        ("librarian_interval", ("int", (1, 1000))),
        # ---- Cost guardrails ----
        ("cost_alert_usd", ("float", (0.0, 1000.0))),
        ("cost_budget_usd", ("float", (0.0, 1000.0))),
        ("cost_hard_cap_usd", ("float", (0.0, 1000.0))),
        # ---- Proxy ----
        ("proxy_url", ("string",)),
        # ---- Operational Modes ----
        ("mode_hitl", ("bool",)),
        ("mode_deploy_subagent", ("bool",)),
        ("mode_audit_trail", ("bool",)),
        ("subagent_count", ("int", (1, 5))),
        # ---- Swarm (operator section, 2026-11-06) ----
        # turn cap: 0 = NO CAP (the default — agents run until done;
        # strikes and provider errors still bound runaway loops)
        ("swarm_turn_cap", ("int", (0, 100000))),
        # autopilot: queue follow-up work from facts when everything idles
        ("swarm_autopilot", ("bool",)),
        # warm pile size: idle boxes kept ready for the next engagement
        ("sandbox_pool_size", ("int", (0, 32))),
        # tested-ledger staleness: days before a dead verdict invites retest
        ("ledger_retest_days", ("int", (1, 3650))),
        # ---- Model routing (tiered: frontier for findings, cheap for volume) ----
        ("routing_worker_model", ("model", None)),
        ("routing_planner_model", ("model", None)),
        ("routing_escalate_chars", ("int", (100, 50000))),
        # ---- Transport guardrails (network-layer, not prompt) ----
        ("guardrail_rate_per_sec", ("float", (0.0, 100.0))),
        # ---- Ingest ----
        ("ingest_port", ("int", (1024, 65535))),
        ("ingest_upstream", ("string",)),
        # ---- Workspace & integrations ----
        ("metasploit_rpc_host", ("string",)),
        ("metasploit_rpc_port", ("int", (1, 65535))),
        # ---- System One decisions (flat keys bridged to the nested
        # `decision` block by _decision_pack/_decision_unpack below) ----
        ("decision_enabled", ("bool",)),
        ("decision_engine", ("choice", ["laya-mlx", "http", "local"])),
        ("decision_model_path", ("string",)),
        ("decision_endpoint", ("string",)),
        ("decision_on_fail", ("choice", ["local", "legacy"])),
    ]
)


# ── the decision bridge: flat editor keys ↔ the nested config block ────

_DECISION_KEYS = {
    "decision_enabled": "enabled",
    "decision_engine": "engine",
    "decision_model_path": "model_path",
    "decision_endpoint": "endpoint",
    "decision_on_fail": "on_fail",
}


def _decision_unpack(config: dict) -> None:
    """Nested block → flat keys, so the editor sees ordinary fields."""
    d = config.get("decision") or {}
    for flat, inner in _DECISION_KEYS.items():
        if inner in d:
            config[flat] = d[inner]


def _decision_pack(config: dict) -> None:
    """Flat keys → the nested block (drop the flats; defaults fill gaps)."""
    block = dict(config.get("decision") or {})
    for flat, inner in _DECISION_KEYS.items():
        if flat in config:
            block[inner] = config.pop(flat)
    if block:
        block.setdefault("engine", "laya-mlx")
        block.setdefault("model_path", "~/laya-mlx")
        block.setdefault("on_fail", "local")
        if block.get("engine") == "laya-mlx":
            block.pop("endpoint", None)  # http-only setting stays out of the way
        config["decision"] = block


_GROUPS = [
    (
        "Provider",
        [
            "provider",
            "intelligence",
            "deepseek_model",
            "zai_endpoint",
            "zai_model",
            "final_model_id",
            "sentinel_model_id",
            "gemini_model",
            "anthropic_model",
        ],
    ),
    (
        "Engagement",
        [
            "posture",
            "temperature",
            "max_tokens_per_request",
            "context_window",
            "max_iterations",
            "librarian_interval",
        ],
    ),
    (
        "Decisions — System One",
        ["decision_enabled", "decision_engine", "decision_model_path", "decision_endpoint", "decision_on_fail"],
    ),
    ("Cost guardrails", ["cost_alert_usd", "cost_budget_usd", "cost_hard_cap_usd"]),
    ("Proxy", ["proxy_url"]),
    (
        "Operational modes",
        ["mode_hitl", "mode_deploy_subagent", "mode_audit_trail", "subagent_count"],
    ),
    ("Integrations", ["metasploit_rpc_host", "metasploit_rpc_port"]),
]


#: the synthetic row that shows/edits the provider's API key. It is not a
#: config key: a secret never goes in config.json (that file is snapshotted
#: into bundles). It is written to the .env file by the provider layer.
API_KEY_ROW = "api_key"


def provider_api_key_env(provider: str) -> str:
    """Which env var holds this provider's key (resolved by the provider
    layer — never named in this file)."""
    with contextlib.suppress(Exception):
        from suijin.modules.providers.lib import provider_key_env

        return str(provider_key_env(provider) or "")
    return ""


def api_key_state(config: dict) -> str:
    """What the row shows: NEVER the key, only whether one is on file."""
    env_name = provider_api_key_env(str(config.get("provider") or ""))
    if not env_name:
        return "n/a — this provider needs no key"
    with contextlib.suppress(Exception):
        from suijin.modules.providers.lib import get_provider_key

        return (
            f"set in {env_name}  (••••••••)"
            if get_provider_key(config.get("provider"))
            else f"not set — add {env_name}"
        )
    return f"not set — add {env_name}"


def is_model_field(key: str) -> bool:
    """True when the field holds a model id: a declared `model` field, or
    the `<provider>_model` field synthesized for a registry/local/custom
    provider. Dynamic — a provider added to the registry qualifies for
    free."""
    fdef = ALL_FIELDS.get(key)
    if fdef and fdef[0] == "model":
        return True
    return bool(key) and key.endswith(MODEL_KEY_SUFFIX)


def model_field_for_provider(provider: str, config: dict | None = None) -> str | None:
    """Which config key holds THIS provider's model — resolved, not a map:
    the conventional `<provider>_model` first, then any visible model field
    (so a registry provider like `opencode` works with no code change)."""
    config = dict(config or {})
    provider = str(provider or config.get("provider") or "")
    if not provider:
        return None
    conventional = f"{provider}{MODEL_KEY_SUFFIX}"
    if conventional in ALL_FIELDS:
        return conventional
    # a registry/local provider: reuse the first model field of the same kind
    for key, fdef in ALL_FIELDS.items():
        if fdef[0] == "model":
            return key
    return None


def load_config() -> dict:
    if not os.path.isfile(CONFIG_PATH):  # is_file: a bind-mount can leave a directory
        return {}
    try:
        cfg = json.loads(Path(CONFIG_PATH).read_text())
        return cfg if isinstance(cfg, dict) else {}
    except Exception:  # noqa: BLE001 — Settings must open on a corrupt config
        return {}


def load_state() -> tuple[dict, str]:
    """(config, status) where status ∈ ok | missing | corrupt — the editor
    REFUSES to save over a corrupt file (saving the in-memory near-empty
    dict would wipe the operator's config)."""
    if not os.path.isfile(CONFIG_PATH):
        return {}, "missing"
    try:
        cfg = json.loads(Path(CONFIG_PATH).read_text())
        if not isinstance(cfg, dict):
            raise ValueError("top level is not an object")
        _decision_unpack(cfg)
        note = _migrate_stranded_edits(cfg)
        if note:
            cfg["__migration_note__"] = note
        return cfg, "ok"
    except Exception:  # noqa: BLE001
        return {}, "corrupt"


def save_config(config: dict) -> None:
    # Pack into a COPY: _decision_pack pops flat keys from the dict it's
    # given, and the editor keeps USING this dict after save — popping in
    # place made every decision_* row read "(not set)/off" the moment the
    # operator pressed 's', so a successful save LOOKED like a lost one
    # (operator report 2026-10-02: "enter changes, press save, doesn't save").
    import copy as _copy

    on_disk = _copy.deepcopy(config)
    _decision_pack(on_disk)
    on_disk.pop("__migration_note__", None)
    Path(CONFIG_PATH).parent.mkdir(parents=True, exist_ok=True)
    Path(CONFIG_PATH).write_text(json.dumps(on_disk, indent=4))


def _visible_fields(config: dict) -> "OrderedDict[str, tuple]":
    """The fields for the CURRENT provider.

    Bespoke providers have declared model fields; every OTHER provider
    (the 50-source registry, local boxes, custom:<name>) gets its
    `<provider>_model` field synthesized on the fly — so a provider added
    to the registry is fully editable here with no code change.

    2026-11-01 REDESIGN: the main screen shows ONLY the ACTIVE provider's
    model field (labeled plain 'model') — the old flat wall of every
    provider's key was the 'still showed glm-5.3' confusion (you read a
    zai row while running openrouter). Other providers' keys are still
    editable in the raw JSON (R) / config file, just not clutter here."""
    provider = str(config.get("provider") or "deepseek")
    visible = OrderedDict()
    for key, field_def in ALL_FIELDS.items():
        filters = field_def[2] if len(field_def) > 2 else None
        if filters is not None and provider not in filters:
            continue
        # hide OTHER providers' model fields on the main screen
        if is_model_field(key) and key != f"{provider}{MODEL_KEY_SUFFIX}":
            continue
        visible[key] = field_def
    # a provider with no declared model field: add its own
    if not any(fdef[0] == "model" for fdef in visible.values()):
        mkey = f"{provider}{MODEL_KEY_SUFFIX}" if provider else ""
        if mkey and mkey not in visible:
            visible[mkey] = ("model", None)
    return visible


def model_display_label(key: str, config: dict) -> str:
    """'<prov>_model' renders as plain 'model' — there is exactly one
    visible model row now; naming it by provider invites the wrong-edit
    bug the redesign killed."""
    if is_model_field(key):
        return "model"
    return key


def _default_model_hint(provider: str) -> str:
    """The provider's registry default model (a hint in the prompt)."""
    with contextlib.suppress(Exception):
        from suijin.modules.providers.lib.registry import PROVIDER_REGISTRY

        spec = PROVIDER_REGISTRY.get(str(provider or ""))
        if spec is not None:
            return str(spec.default_model or "")
    return ""


def _eq(a, b) -> bool:
    """Loose echo comparison — '500' == 500 == 500.0 for render-echo checks."""
    try:
        return str(a) == str(b)
    except Exception:  # noqa: BLE001
        return a == b


def _fmt(key: str, value) -> str:
    """Render one value the way the editor shows it."""
    fdef = ALL_FIELDS.get(key, ("string",))
    kind = fdef[0]
    if kind == "bool":
        return "on" if value else "off"
    if value is None or value == "":
        return "[dim](unset)[/dim]"
    return str(value)


# ── live model ids ──────────────────────────────────────────────────────


def _http_get_json(url: str, headers: dict, timeout: float) -> dict:
    """The ONE seam the fetcher uses (tests stub this — no network)."""
    import requests as req

    resp = req.get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def _provider_spec(provider: str):
    """The registry spec for a provider key, or None (local/custom)."""
    try:
        from suijin.modules.providers.lib.registry import PROVIDER_REGISTRY

        return PROVIDER_REGISTRY.get(str(provider or ""))
    except Exception:  # noqa: BLE001
        return None


def fetch_model_ids(provider: str, config: dict | None = None) -> tuple[list[str], str]:
    """(model_ids, note) from the provider's live /models endpoint.

    Never raises: a dead network, a missing key or a gateway with an
    exotic schema returns ([], a human reason). OpenAI-compatible shape is
    `data[].id`; a bare list and a `models[].id` shape are also accepted.

    The endpoint is NOT known here — the provider layer owns provider
    wiring and answers `provider_models_endpoint()`, so a new provider
    needs no edit in this file.
    """
    config = dict(config or {})
    try:
        from suijin.modules.providers.lib import provider_models_endpoint

        base, headers = provider_models_endpoint(provider, config)
    except Exception as e:  # noqa: BLE001 — the layer may be mid-import
        return [], f"cannot resolve the endpoint: {type(e).__name__}: {str(e)[:100]}"
    if not base:
        return [], str(headers or "no model-list endpoint for this provider")
    url = f"{str(base).rstrip('/')}/models"

    started = time.time()
    try:
        data = _http_get_json(url, dict(headers or {}), MODEL_FETCH_TIMEOUT)
    except Exception as e:  # noqa: BLE001 — a fetch failure is information, not a crash
        hint = ""
        if not (headers or {}).get("Authorization"):
            hint = " (no API key sent — some gateways require one)"
        return [], f"fetch failed: {type(e).__name__}: {str(e)[:120]}{hint}"

    ids: list[str] = []
    if isinstance(data, dict):
        rows = data.get("data") if isinstance(data.get("data"), list) else data.get("models")
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    mid = row.get("id") or row.get("name") or row.get("model")
                    if mid:
                        ids.append(str(mid))
                elif isinstance(row, str):
                    ids.append(row)
    elif isinstance(data, list):
        ids = [str(r.get("id") if isinstance(r, dict) else r) for r in data]

    ids = sorted(dict.fromkeys(i for i in ids if i))
    took = time.time() - started
    if not ids:
        return [], f"no model ids in the response from {url}"
    return ids, f"{len(ids)} model(s) from {url} in {took:.1f}s"


# ── the Rich editor ─────────────────────────────────────────────────────


def _row_items(visible: "OrderedDict[str, tuple]"):
    """[(group, key)] in display order, honouring _GROUPS then leftovers.
    The Provider group also absorbs every model field (including the
    `<provider>_model` one synthesized for a registry provider) so the
    model sits next to the provider, not at the bottom of the list."""
    items: list[tuple[str, str]] = []
    seen: set[str] = set()
    for group, keys in _GROUPS:
        group_keys = list(keys)
        if group == "Provider":
            group_keys += [k for k, f in visible.items() if f[0] == "model" and k not in group_keys]
        for key in group_keys:
            if key in visible and key not in seen:
                items.append((group, key))
                seen.add(key)
                # the provider's key sits right under its model row
                if is_model_field(key) and visible:
                    items.append((group, API_KEY_ROW))
                    seen.add(API_KEY_ROW)
    for key, fdef in visible.items():
        if key not in seen:
            items.append(("Provider" if fdef[0] in ("model", "provider") else "Other", key))
    return items


# ── reading it like a human ──────────────────────────────────────────────
#
# A person opens Settings to answer "what am I running?" and to change ONE
# thing. So the screen leads with the answer (a plain-language summary),
# groups the fields the way a person thinks (which model / how far it may
# run / what it may spend), spells every value out ("disabled", "100,000",
# "not set") and never shows a raw config key as the label.

#: (config key) → (human label, what it does, section)
#: Sections are ordered the way an operator reasons: which model, how far,
#: what it may do, what it may spend, then the rest.
FIELD_INFO = {
    # -- which model --
    "provider": ("provider", "which company serves the model", "model"),
    "intelligence": (
        "effort",
        "reasoning effort tier — low · medium · high · max (filtered to what the model supports)",
        "model",
    ),
    "deepseek_model": ("Model", "the model DeepSeek serves", "model"),
    "zai_model": ("Model", "the model z.ai serves", "model"),
    "gemini_model": ("Model", "the model Gemini serves", "model"),
    "anthropic_model": ("Model", "the model Anthropic serves", "model"),
    "final_model_id": ("Main model", "the HuggingFace model the agent runs on", "model"),
    "sentinel_model_id": ("Sentinel model", "the second opinion on every finding", "model"),
    "zai_endpoint": ("z.ai plan", "coding plan (monthly) or pay-per-token", "model"),
    # -- swarm --
    "swarm_turn_cap": ("swarm turn cap", "0 = no cap (agents run until done)", "swarm"),
    "swarm_autopilot": ("swarm autopilot", "queue follow-up work when everything idles", "swarm"),
    "sandbox_pool_size": ("warm pile size", "idle boxes kept ready for the next engagement", "swarm"),
    "ledger_retest_days": ("ledger retest days", "dead verdicts older than this invite retesting", "swarm"),
    "routing_worker_model": ("worker model", "cheap model for recon/parsing volume (blank = same as main)", "model"),
    "routing_planner_model": ("planner model", "frontier model for finding analysis (blank = same as main)", "model"),
    "routing_escalate_chars": ("escalate at chars", "observations longer than this go to the planner model", "model"),
    "guardrail_rate_per_sec": ("max req/s per host", "network-layer rate cap (0 = off)", "limits"),
    "ingest_port": ("ingest port", "the suijin ingest proxy port", "integrations"),
    "ingest_upstream": ("ingest upstream", "chain ingest through a proxy (host:port, blank = direct)", "integrations"),
    # -- how far it may run --
    "max_iterations": ("Iteration cap", "hard ceiling on think→act→respond cycles", "limits"),
    "max_tokens_per_request": ("Reply size", "max tokens per model response", "limits"),
    "context_window": ("Context window", "0 = ask the model registry (1M fallback)", "limits"),
    "librarian_interval": ("Memory digest every", "how often observations are distilled", "limits"),
    "temperature": ("Creativity", "0 = strict and literal, 2 = loose", "limits"),
    "posture": ("Posture", "recon watches; assertive acts", "limits"),
    # -- what it may do --
    "mode_hitl": ("Check with me first", "ask before irreversible actions", "conduct"),
    "mode_deploy_subagent": ("Hire subagents", "let the agent delegate in parallel", "conduct"),
    "mode_audit_trail": ("Audit trail", "record every decision and action", "conduct"),
    "subagent_count": ("Subagents at once", "1–5 parallel workers", "conduct"),
    "proxy_url": ("Proxy", "route traffic through http://host:port", "conduct"),
    # -- what it may spend --
    "cost_alert_usd": ("Warn me at", "off means it never warns you", "spend"),
    "cost_budget_usd": ("Soft cap", "off means the agent is told, not stopped", "spend"),
    "cost_hard_cap_usd": ("Hard cap", "off means nothing can stop a runaway", "spend"),
    # -- System One decisions (the reflex layer) --
    "decision_enabled": (
        "System One decisions",
        "classify supervisor/oracle/drift in ms instead of LLM prose",
        "decisions",
    ),
    "decision_engine": ("Decision engine", "laya-mlx (local model) · http (server) · local (rules)", "decisions"),
    "decision_model_path": ("Model location", "the laya-mlx checkpoint folder on disk", "decisions"),
    "decision_endpoint": ("Decision endpoint", "the http engine's server URL", "decisions"),
    "decision_on_fail": ("On engine failure", "local (deterministic rules) or legacy (LLM path)", "decisions"),
    # -- plumbing --
    "metasploit_rpc_host": ("Metasploit host", "where the Metasploit RPC server listens", "advanced"),
    "metasploit_rpc_port": ("Metasploit port", "its TCP port", "advanced"),
}

#: section → (title, one-line purpose)
SECTIONS = [
    ("model", "Model", "which company and which model"),
    ("limits", "Limits", "how far and how long a run may go"),
    ("conduct", "Conduct", "what the agent may do on its own"),
    ("spend", "Spending", "what the run may cost"),
    ("decisions", "Decisions", "the System One engine for supervisor/oracle/drift"),
    ("advanced", "Advanced", "plumbing you rarely touch"),
]


MODEL_LABEL = "model"


def human_label(key: str) -> str:
    # A synthesized `<provider>_model` row renders as plain "model" (the
    # redesign shows exactly one); the label must say the same thing or the
    # row reads as a different field (audit 2026-12-03).
    if key not in FIELD_INFO and is_model_field(key):
        return MODEL_LABEL
    return FIELD_INFO.get(key, (key.replace("_", " "), "", "advanced"))[0]


def human_help(key: str) -> str:
    return FIELD_INFO.get(key, (key, "", ""))[1]


def human_value(key: str, config: dict) -> str:
    """The value, said the way a person says it. The zero-means cases are
    the whole point: '0.0' reads as free, it actually means unlimited."""
    raw = config.get(key)
    if key == "decision_engine":
        # the engine row doubles as the live model-status line
        eng = str(raw or "laya-mlx")
        try:
            from suijin.modules.agent.lib.reflex.core.client import laya_status

            st = laya_status(config.get("decision_model_path") or "~/laya-mlx")
            return f"{eng}  [{st}]"
        except Exception:  # noqa: BLE001 — status is cosmetic, never fatal
            return eng
    fdef = ALL_FIELDS.get(key, ("string",))
    kind = fdef[0]
    if kind == "bool":
        return "on" if raw else "off"
    if raw is None or raw == "":
        return "not set"
    if key in ("cost_alert_usd", "cost_budget_usd", "cost_hard_cap_usd"):
        try:
            v = float(raw)
        except (TypeError, ValueError):
            return str(raw)
        if v > 0:
            return f"${v:,.2f}"
        # each zero means something different — say which
        return {
            "cost_alert_usd": "off — never warn",
            "cost_budget_usd": "off — no soft stop",
            "cost_hard_cap_usd": "off — nothing stops a runaway",
        }.get(key, "off")
    if key == "context_window":
        try:
            v = int(raw)
        except (TypeError, ValueError):
            return str(raw)
        return "auto (from the model registry)" if v <= 0 else f"{v:,} tokens"
    if key == "max_iterations":
        try:
            return f"{int(raw):,} cycles"
        except (TypeError, ValueError):
            return str(raw)
    if key in ("max_tokens_per_request", "librarian_interval", "subagent_count", "metasploit_rpc_port"):
        try:
            return f"{int(raw):,}"
        except (TypeError, ValueError):
            return str(raw)
    if key == "temperature":
        try:
            return f"{float(raw):.2f}"
        except (TypeError, ValueError):
            return str(raw)
    if key == "posture":
        return "act on its own" if str(raw) == "assertive" else "watch and report"
    if key == "zai_endpoint":
        return "coding plan (monthly)" if str(raw) == "coding" else "pay per token"
    if key == "mode_hitl":
        return "asks first" if raw else "acts on its own"
    return str(raw)


def running_summary(config: dict) -> str:
    """The one line a person actually came for: what is running, how far
    it can go, and whether anything can stop the bill. A cap of 1,000,000
    is a de-facto 'until it finishes', so it is said as that."""
    provider = human_value("provider", config)
    model = ""
    for key in (f"{provider}_model", "final_model_id", "anthropic_model", "gemini_model", "deepseek_model"):
        if key in ALL_FIELDS and config.get(key):
            model = str(config[key])
            break
    bits = [f"{provider} · {model or 'default model'}"]
    with contextlib.suppress(TypeError, ValueError):
        iters = int(config.get("max_iterations") or 0)
        bits.append("runs until it finishes" if iters >= 1_000_000 else f"stops at {iters:,} cycles")
    caps = [float(config.get(k) or 0) for k in ("cost_budget_usd", "cost_hard_cap_usd")]
    if all(c <= 0 for c in caps):
        bits.append("nothing stops the bill")
    else:
        hard = next((f"${c:,.0f}" for c in caps if c > 0), "")
        bits.append(f"bill stops at {hard}" if hard else "soft budget only")
    return " · ".join(bits)


def section_items(visible, section: str):
    """[(group, key)] for one section, in field order."""
    out = []
    for key, fdef in visible.items():
        if FIELD_INFO.get(key, (key, "", "advanced"))[2] == section:
            out.append((human_label(key), key))
    return out


def screen_lines(
    config: dict,
    visible=None,
    items=None,
    cursor: int = 0,
    note: str = "",
    status: str = "ok",
    section: str | None = None,
) -> list[tuple[str, str]]:
    """The whole screen as [(text, role)] — a PURE function of state, so it
    is asserted without a terminal.

    2026-11-01 REDESIGN (operator-approved concept): lowercase throughout,
    the file being edited NAMED in the header with a dirty dot, ONE model
    row for the active provider carrying its models.dev metadata, key
    status beside it, and the effort picker row. The eight-provider wall
    is gone; provenance is always visible.

    roles: title | head | group | cursor | row | blank | status | warn | legend | path
    """
    visible = visible if visible is not None else _visible_fields(config)
    items = items if items is not None else _row_items(visible)
    dirty = "  ● unsaved" if config.get("__dirty__") else ""
    lines: list[tuple[str, str]] = [
        ("suijin settings", "title"),
        (f"editing: {CONFIG_PATH}{dirty}", "path"),
        ("", "blank"),
    ]
    prov = active_provider(config)
    meta = model_meta_line(config)
    width = max((len(model_display_label(k, config)) if is_model_field(k) else len(k) for _g, k in items), default=10)
    for idx, (group, key) in enumerate(items):
        if idx == 0 or group != items[idx - 1][0]:
            lines.append((group.lower(), "group"))
        marker = "› " if idx == cursor else "  "
        label = (
            key if key == API_KEY_ROW else model_display_label(key, config) if is_model_field(key) else human_label(key)
        )
        value = api_key_state(config) if key == API_KEY_ROW else _fmt_plain(key, config.get(key, ""))
        suffix = "  · M: picker" if is_model_field(key) else ""
        lines.append((f"{marker}{label.ljust(width)}  {value}{suffix}", "cursor" if idx == cursor else "row"))
        # metadata + key status ride DIRECTLY under the model row
        if is_model_field(key):
            if meta:
                lines.append((f"{' ' * (width + 4)}{meta}", "path"))
            if prov:
                lines.append((f"{' ' * (width + 4)}{prov} · {provider_key_status(prov, config)}", "path"))
    lines.append(("", "blank"))
    mig = config.get("__migration_note__")
    if mig:
        lines.append((mig, "warn"))
    lines.append((note or visible_provider_note(config), "warn" if status == "warn" else "status"))
    return lines


def _fit(text: str, width: int) -> str:
    """Truncate with an ellipsis so a line NEVER runs off the screen."""
    width = max(1, width)
    if len(text) <= width:
        return text
    return text[: max(0, width - 1)] + "…"


def _legend(section: str | None = None) -> str:
    return "↑↓/jk move · Enter edit · M model · P provider · F effort · s save · q save & quit"


def _fmt_plain(key: str, value) -> str:
    """Render one value for the curses screen — plain text, no Rich markup
    (markup tags printed literally on a terminal)."""
    if key == "decision_engine":
        # the engine row doubles as the live model-status line (the model
        # path from the config being edited, when present)
        eng = str(value or "laya-mlx")
        try:
            from suijin.modules.agent.lib.reflex.core.client import laya_status

            cfg = load_config()
            st = laya_status((cfg.get("decision") or {}).get("model_path") or "~/laya-mlx")
            return f"{eng}  [{st}]"
        except Exception:  # noqa: BLE001 — status is cosmetic
            return eng
    fdef = ALL_FIELDS.get(key, ("string",))
    if fdef[0] == "bool":
        return "on" if value else "off"
    if value is None or value == "":
        return "(not set)"
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e6:
        return f"{value:g}"
    if isinstance(value, (dict, list)):
        import json as _json

        return _json.dumps(value, default=str)[:60]
    return str(value)


def _render(console: Console, config: dict, visible, items, cursor: int, note: str = "") -> None:
    """Non-curses renderer (CI, piped output, and the `--dump` style paths).
    The interactive editor uses the curses screen instead — reprinting a
    table per keystroke scrolls the terminal away.

    2026-11-01 REDESIGN: header names THE FILE (the split can never hide
    again); the model row carries price/window/source; key status sits in
    the Provider block; the label is plain 'model'."""
    from rich.panel import Panel as _Panel

    prov = active_provider(config)
    meta = model_meta_line(config)
    dirty = "  [bold red]● unsaved changes[/bold red]" if config.get("__dirty__") else ""
    console.print(
        _Panel(
            f"editing: [bold]{CONFIG_PATH}[/bold]{dirty}",
            title=" SUIJIN — Settings ",
            title_align="left",
        )
    )
    table = Table(header_style="dim", expand=False, pad_edge=False)
    table.add_column("field", style="cyan", no_wrap=True)
    table.add_column("value", overflow="fold")
    for idx, (_group, key) in enumerate(items):
        marker = "[bold #e6b47c]›[/] " if idx == cursor else "  "
        label = model_display_label(key, config)
        name = f"{marker}{label}"
        if idx == cursor:
            name = f"[reverse]{name}[/reverse]"
        suffix = " [dim]· live ids (m)[/dim]" if is_model_field(key) else ""
        table.add_row(f"{name}{suffix}", _fmt(key, config.get(key, "")))
        # metadata + key status ride DIRECTLY under the model row
        if is_model_field(key):
            if meta:
                table.add_row("", f"[dim]{meta}[/dim]")
            if prov:
                table.add_row("", f"[dim]{prov} · {provider_key_status(prov, config)}[/dim]")
        if key == "provider":
            pass  # provider row: the picker hint rides in the legend
    console.print(table)
    mig = config.get("__migration_note__")
    if mig:
        console.print(f"  [yellow]{mig}[/yellow]")
    if visible_provider_note(config):
        console.print(f"  [dim]{visible_provider_note(config)}[/dim]")
    if note:
        console.print(f"  [dim]{note}[/dim]")
    console.print(
        "  [dim]↑/↓ or j/k move · Enter edit · M model picker · P provider picker · m live ids · s save · q quit[/dim]"
    )


def active_provider(config: dict) -> str:
    """The provider the run actually uses."""
    return str(config.get("provider") or "").strip()


def model_meta_line(config: dict) -> str:
    """The metadata line under the model row: price in/out per 1M, the
    context window, and WHERE each came from (models.dev | config |
    approx) — 'what will this cost / how much window' answered on sight
    (2026-11-01 redesign)."""
    prov = active_provider(config)
    model = str(config.get(f"{prov}_model") or "").strip()
    if not prov:
        return ""
    with contextlib.suppress(Exception):
        from suijin.modules.providers.lib import model_meta as _mm

        price = _mm.resolve_pricing(prov, model, config)
        win = _mm.resolve_context_window(prov, model, config)
        price_s = f"${price[0]:.2f}/${price[1]:.2f} per 1M" if price else "price unknown"
        win_s = (
            (f"{(win or 0) // 1_000_000}M ctx" if win >= 1_000_000 else f"{(win or 0) // 1000}k ctx")
            if win
            else "ctx unknown"
        )
        src = "models.dev" if price else "approx"
        note = f"(registry default: {model})" if not model else ""
        parts = [p for p in (note, price_s, win_s) if p]
        return f"{' '.join(parts)} · source: {src}"
    return ""


def provider_key_status(provider: str, config: dict) -> str:
    """✓ key on file / ✗ no key — checked live (env + .env)."""
    with contextlib.suppress(Exception):
        from suijin.modules.providers.lib import get_provider_key

        return "✓ key on file" if get_provider_key(provider) else "✗ no key"
    return "key: unknown"


def visible_provider_note(config: dict) -> str:
    """A one-line hint about the current provider: where its model ids come
    from, and whether a key is on file (asked of the provider layer).
    System One state rides ALONGSIDE — the operator must see at a glance
    whether the decision engine is armed, without scrolling anywhere."""
    provider = str(config.get("provider") or "")
    sysone = ""
    with contextlib.suppress(Exception):
        from suijin.modules.agent.lib.reflex.core.client import decision_config as _dc
        from suijin.modules.agent.lib.reflex.core.client import laya_status

        _d = _dc(config)
        # in the editor, the block is UNPACKED to flat keys — the flat
        # decision_enabled is the live toggle the operator just flipped
        if "decision_enabled" in config:
            _d["enabled"] = bool(config.get("decision_enabled"))
        if _d.get("enabled"):
            _eng = str(_d.get("engine") or "laya-mlx")
            _st = laya_status(_d.get("model_path")) if _eng == "laya-mlx" else "remote"
            sysone = f"  ·  system one: {_eng} [{_st}]"
        else:
            sysone = "  ·  system one: off"
    if not provider:
        return (f"no provider selected{sysone}").strip(" ·")
    with contextlib.suppress(Exception):
        from suijin.modules.providers.lib import provider_models_endpoint

        base, headers = provider_models_endpoint(provider, config)
        if not base:
            return f"{provider} — {headers}{sysone}"
        keyed = bool((headers or {}).get("Authorization"))
        return (
            f"{provider} — live ids at {str(base).rstrip('/')}/models "
            f"({'key on file' if keyed else 'no key sent'}){sysone}"
        )
    return f"{provider} — model source unknown{sysone}"


# ── the curses editor ───────────────────────────────────────────────────
#
# The screen is redrawn IN PLACE (no scroll spam), a status line carries
# every outcome, and all editing happens on one input line at the bottom.
# The screen model above is pure, so the drawing here is thin and the
# whole thing is testable without a terminal.

_ROLE_ATTRS = {
    "title": ("bold",),
    "head": ("reverse",),
    "group": ("bold",),
    "cursor": ("reverse",),
    "row": (),
    "status": ("reverse",),
    "warn": ("bold",),
    "legend": ("dim",),
}


def _init_colors(stdscr=None) -> bool:
    """Real curses colors. Returns whether color is available (dumb
    terminals fall back to attributes only)."""
    import curses

    with contextlib.suppress(Exception):
        if not curses.has_colors():
            return False
        curses.start_color()
        with contextlib.suppress(Exception):
            curses.use_default_colors()  # -1 = the terminal's own bg/fg
        # A QUIET palette: the terminal's own foreground everywhere, two
        # accents (dim for chrome, red for trouble). The old mix (magenta
        # hints, green status, blue legend, colored title bar) was noise.
        # pair id → (fg, bg, attr)
        _COLOR_PAIRS.update(
            {
                1: (-1, -1, curses.A_BOLD),  # the field names
                2: (-1, -1, curses.A_BOLD),  # group headers
                3: (-1, -1, curses.A_DIM),  # status / rules
                4: (curses.COLOR_RED, -1, curses.A_BOLD),  # trouble
                5: (-1, -1, curses.A_BOLD),  # the input line (no fill — it sat ON the typing area)
                6: (-1, -1, curses.A_DIM),  # legend + hints
                7: (-1, curses.COLOR_CYAN, curses.A_BOLD),  # picker highlight
                8: (-1, -1, curses.A_BOLD),  # title
                9: (-1, -1, curses.A_DIM),  # live-ids hint
                10: (-1, -1, curses.A_DIM),  # the config path
                12: (-1, -1, curses.A_BOLD),  # the summary
                13: (-1, -1, curses.A_BOLD),  # the live model
            }
        )
        for pid, (fg, bg, attr) in list(_COLOR_PAIRS.items()):
            with contextlib.suppress(Exception):
                curses.init_pair(pid, fg, bg)
        return True
    return False


#: color pair ids (filled by _init_colors; empty → attributes only)
_COLOR_PAIRS: dict[int, tuple] = {}


def _role_attr(role: str) -> int:
    import curses

    return {
        "label": curses.A_NORMAL,
        "value": curses.A_NORMAL,
        "group": curses.A_BOLD,
        "cursor": curses.A_REVERSE,
        "status": curses.A_NORMAL,
        "warn": curses.A_BOLD,
        "legend": curses.A_DIM,
        "title": curses.A_BOLD,
        "path": curses.A_DIM,
        "hint": curses.A_BOLD,
        "input": curses.A_BOLD,
        "pick": curses.A_REVERSE,
    }.get(role, curses.A_NORMAL)


_ROLE_PAIR = {
    "summary": 12,
    "model": 13,
    "blank": 1,
    "rule": 6,
    "label": 1,
    "group": 2,
    "status": 3,
    "warn": 4,
    "input": 5,
    "legend": 6,
    "pick": 7,
    "title": 8,
    "path": 10,
    "hint": 9,
}


def _put(stdscr, y: int, x: int, text: str, role: str, width: int | None = None) -> None:
    """One styled write at (y, x). Never raises (the bottom-right cell and
    a stale layout must not kill the editor)."""
    import curses

    if not text:
        return
    limit = max(1, (width or (stdscr.getmaxyx()[1] - x)) - 1)
    line = text[:limit]
    attr = _role_attr(role)
    pair = _ROLE_PAIR.get(role)
    if pair and pair in _COLOR_PAIRS:
        attr |= curses.color_pair(pair)
    with contextlib.suppress(curses.error):
        stdscr.addstr(y, x, line, attr)


def _fit(text: str, width: int) -> str:
    """Truncate to width with an ellipsis so a line NEVER runs off the
    screen (the old legend was cut mid-word)."""
    width = max(1, width)
    if len(text) <= width:
        return text
    return text[: max(0, width - 1)] + "…"


def _draw(stdscr, config: dict, items, cursor: int, note: str, status: str, section: str | None = None) -> None:
    """One full repaint, IN PLACE. ONE frame, sized to the content, with
    the status line and the key legend INSIDE it — a screen with a second
    border under the first reads as broken."""
    import curses

    stdscr.erase()
    h, w = stdscr.getmaxyx()
    if h < 10 or w < 40:  # tiny window: say so instead of drawing garbage
        _put(stdscr, 0, 0, _fit("terminal too small — resize to edit settings", w - 1), "warn", w)
        stdscr.refresh()
        return

    body = screen_lines(config, items=items, cursor=cursor, note=note, status=status, section=section)
    content = [ln for ln in body if ln[0] != "" and ln[1] not in ("status", "warn")]
    status_line = next((ln for ln in body if ln[1] in ("status", "warn")), ("", "status"))
    legend = _fit(_legend(section), w - 6)

    # fit the content to the window: frame(2) + status(1) + legend(1) + a
    # spare row, so a long section scrolls and keeps the cursor visible
    max_rows = max(3, h - 6)
    room = min(len(content), max_rows)
    cursor_pos = next((i for i, (_t, role) in enumerate(content) if role == "cursor"), 0)
    top = 0
    if len(content) > room:
        top = max(0, min(cursor_pos - room // 2, len(content) - room))
    window = content[top : top + room]

    # ONE frame: top border, content, rule, status, legend, bottom border
    inner = len(window)
    box_h = inner + 5
    sub = None
    with contextlib.suppress(curses.error):
        sub = stdscr.subwin(min(box_h, h - 1), w, 0, 0)
        sub.border()
        _put(stdscr, 0, max(1, (w - len(" suijin settings ")) // 2), " suijin settings ", "title", w)

    for i, (text, role) in enumerate(window):
        if role == "title":
            continue  # the frame border carries it
        _put(stdscr, 1 + i, 2, _fit(text, w - 4), role, w)
    if len(content) > room:  # only when rows are actually hidden
        more = f" {top + room}/{len(content)} "
        _put(stdscr, 1 + inner, max(2, w - len(more) - 3), more, "legend", w)
    # rule + status + legend, inside the frame
    _put(stdscr, 1 + inner + 1, 2, _fit("─" * max(4, w - 6), w - 4), "rule", w)
    _put(stdscr, 1 + inner + 2, 2, _fit(status_line[0], w - 5), status_line[1], w)
    _put(stdscr, 1 + inner + 3, 2, _fit(" " + legend, w - 5), "legend", w)

    stdscr.refresh()
    with contextlib.suppress(Exception):
        if sub is not None:
            sub.delete()
    with contextlib.suppress(curses.error):
        stdscr.move(min(h - 1, 1 + inner + 3), 2)


def _draw_popup(stdscr, title: str, options: list[str], picked: int, height_cap: int) -> None:
    """A framed picker ABOVE the input line. It draws into the list area
    only and the caller repaints the frame afterwards, so nothing is left
    smeared over the table."""
    import curses

    if not options:
        return
    h, w = stdscr.getmaxyx()
    rows = max(3, min(len(options) + 2, height_cap, h - 6))
    width = min(max(len(o) for o in options) + 6, w - 4)
    top = max(1, (h - 3) - rows - 1)
    left = max(1, (w - width) // 2)
    inner = rows - 2
    first = max(0, min(picked - inner // 2, len(options) - inner))

    with contextlib.suppress(curses.error):
        sub = stdscr.subwin(rows, width, top, left)
        sub.border()
    with contextlib.suppress(curses.error):
        stdscr.addstr(top, left + 2, _fit(f" {title} ", width - 4), _role_attr("title"))
    for i, opt in enumerate(options[first : first + inner]):
        idx = first + i
        line = f" {'›' if idx == picked else ' '} {opt} "
        _put(
            stdscr,
            top + 1 + i,
            left + 1,
            _fit(line.ljust(width - 2), width - 2),
            "pick" if idx == picked else "label",
            width,
        )
    if len(options) > inner:
        _put(stdscr, top + rows - 1, left + width - 9, f" {first + 1}-{first + inner}/{len(options)} ", "legend", width)


def _get_key(stdscr):
    """getch() that survives untranslated arrow keys.

    curses keypad() only translates the sequences terminfo declares.
    With TERM=xterm-256color the terminal is switched to application
    cursor mode (arrows = ESC O A), but plenty of terminals/multiplexers
    still send ESC [ A — which reads as bare ESC (prompt cancels, editor
    quits) with the trailing '[A' typed into the field as garbage (the
    'arrow keys render as something else' bug). Recognize BOTH forms
    explicitly; a lone ESC stays ESC.
    """
    import curses

    ch = stdscr.getch()
    if ch != 27:
        return ch
    stdscr.nodelay(True)
    try:
        nxt = stdscr.getch()
    except curses.error:
        nxt = -1
    finally:
        stdscr.nodelay(False)
    if nxt < 0:
        return 27  # a real ESC
    if chr(nxt) not in "[O":
        return 27  # ESC + something we don't track
    stdscr.nodelay(True)
    try:
        last = stdscr.getch()
    except curses.error:
        last = -1
    finally:
        stdscr.nodelay(False)
    if last < 0:
        return 27
    seq = bytes([nxt, last])
    mapping = {
        b"[A": curses.KEY_UP,
        b"[B": curses.KEY_DOWN,
        b"[C": curses.KEY_RIGHT,
        b"[D": curses.KEY_LEFT,
        b"[H": curses.KEY_HOME,
        b"[F": curses.KEY_END,
        b"OA": curses.KEY_UP,
        b"OB": curses.KEY_DOWN,
        b"OC": curses.KEY_RIGHT,
        b"OD": curses.KEY_LEFT,
        b"OH": curses.KEY_HOME,
        b"OF": curses.KEY_END,
    }
    return mapping.get(seq, 27)


def _prompt(
    stdscr, label: str, default: str = "", choices: list[str] | None = None, secret: bool = False
) -> str | None:
    """One input line at the bottom, with a filtering picker above it.

    A human facing 55 providers does NOT arrow through them — they type.
    So typing FILTERS the list live ("op" → openai, openrouter, opencode),
    ↑/↓ move within what is left, Enter takes the highlight, Esc cancels.

    The buffer starts EMPTY: pre-filling it with the current value made
    Enter return that same value, so arrowing and pressing Enter appeared
    to do nothing at all.
    """
    import curses

    opts_all = list(choices or [])
    typed = ""
    picked = 0
    h, w = stdscr.getmaxyx()
    stdscr.keypad(True)
    repaint = getattr(stdscr, "_suijin_repaint", None)

    def matches() -> list[str]:
        if not typed:
            return list(opts_all)
        low = typed.lower()
        return [o for o in opts_all if low in o.lower()]

    def reset_highlight(rows: list[str]) -> None:
        """Keep the current value under the cursor when it still matches."""
        nonlocal picked
        picked = rows.index(default) if (default and default in rows) else 0

    while True:
        rows = matches()
        if not rows:
            rows = [""]
        picked = max(0, min(picked, len(rows) - 1))
        if opts_all:
            hint = f"matching {len(rows)} of {len(opts_all)}" if typed else f"{len(opts_all)} options · type to filter"
            _draw_popup(stdscr, f"{label} — {hint}", rows, picked, max(5, h - 8))
        # ONE quiet input line: the label, then what you typed, on the
        # terminal's own background. (It used to be a full-width cyan BAR
        # across the bottom row — the "blue strip" over the typing area.)
        # The caret sits exactly where the text ends.
        _put(stdscr, h - 1, 0, " " * max(1, w - 1), "input", w)
        # a secret is NEVER echoed — only a dot per character
        shown = ("*" * len(typed)) if secret else typed
        text = f"{label}: {shown}"
        _put(stdscr, h - 1, 1, _fit(text, w - 2), "input", w)
        stdscr.refresh()
        with contextlib.suppress(curses.error):
            stdscr.move(h - 1, min(w - 2, 1 + len(text)))

        ch = _get_key(stdscr)
        if ch in (curses.KEY_ENTER, 10, 13):
            if not opts_all:  # free text
                value = typed.strip()
                if repaint:
                    repaint()
                return value or None
            if not rows or rows == [""]:
                continue
            choice = rows[picked]
            if repaint:
                repaint()
            return choice
        if ch == 27:  # Esc cancels
            if repaint:
                repaint()
            return None
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            if typed:
                typed = typed[:-1]
                reset_highlight(matches())
        elif opts_all and ch in (curses.KEY_UP, ord("k")):
            picked = max(0, picked - 1)
        elif opts_all and ch in (curses.KEY_DOWN, ord("j")):
            picked = min(len(rows) - 1, picked + 1)
        elif 32 <= ch < 127:
            typed += chr(ch)
            picked = 0
        elif repaint and ch == curses.KEY_RESIZE:
            repaint()


def edit_api_key_curses(stdscr, config: dict) -> tuple[str, bool]:
    """Enter a provider API key. MASKED while typing, written to the .env
    file by the provider layer, and never displayed again — the row only
    ever says whether a key is on file."""
    from suijin.modules.providers.lib import set_provider_key

    provider = str(config.get("provider") or "")
    raw = _prompt(stdscr, f"{provider} API key (hidden)", default="", secret=True)
    if raw is None:
        return "", False
    ok, message = set_provider_key(provider, raw)
    return (message if ok else f"key not saved — {message}"), ok


def edit_field_curses(stdscr, config: dict, key: str) -> tuple[str, bool]:
    """Edit one field on the curses screen. Returns (note, changed)."""
    if key == API_KEY_ROW:
        return edit_api_key_curses(stdscr, config)
    fdef = ALL_FIELDS.get(key, ("string",))
    kind = fdef[0]
    current = str(config.get(key, "") or "")
    try:
        if kind == "bool":
            # A checkbox flips on Enter. It must never open a prompt where
            # Enter means "cancel" — that made every bool un-togglable.
            flipped = "off" if config.get(key) else "on"
            changed = _apply(config, key, flipped)
            return f"{key}: {flipped}" + ("" if changed else "  (unchanged)"), changed
        if kind == "provider":
            choices = provider_choices(config)
            if current and current not in choices:
                choices = [current] + choices
            raw = _prompt(stdscr, f"provider ({len(choices)})", default=current, choices=choices)
            if raw is None:
                return "", False
            return _commit(config, key, raw, f"{key} = {raw}")
        if kind == "choice":
            choices = list(fdef[1] or [])
            if current and current not in choices:
                choices = [current] + choices
            raw = _prompt(stdscr, key, default=current, choices=choices)
            if raw is None:
                return "", False
            return _commit(config, key, raw, f"{key} = {raw}")
        if kind == "model":
            hint = _default_model_hint(str(config.get("provider") or ""))
            label = f"{key} (m=fetch live ids{'; default ' + hint if hint else ''})"
            raw = _prompt(stdscr, label, default=current or hint)
            if raw is None:
                return "", False
            return _commit(config, key, raw, f"{key} = {raw}")
        raw = _prompt(stdscr, f"{key} [{_fmt_plain(key, current)}]", default=current)
        if raw is None:
            return "", False
        return _commit(config, key, raw, f"{key} = {raw}")
    except (ValueError, TypeError):
        return f"{key}: value rejected — keeping the current one", False


def _commit(config: dict, key: str, raw: str, note: str) -> tuple[str, bool]:
    changed = _apply(config, key, raw)
    return note + ("  (changed)" if changed else "  (unchanged)"), changed


def _picker_screen(stdscr, title: str, rows: list[tuple[str, str]], start: int = 0) -> int | None:
    """A FULL-FRAME picker (2026-11-01): the whole screen is the list —
    no popup floating over the frame (the 'weird window' that smeared on
    typing). rows = [(text, marker)] where marker rides right-aligned
    (e.g. '[current]'). Type narrows live, ↑↓ move within what's left,
    Enter returns the index, Esc returns None. Every keystroke = one
    full-frame redraw: erase → border → title → filter → rows → legend."""
    import curses

    typed = ""
    picked = start
    stdscr.keypad(True)
    h, w = stdscr.getmaxyx()

    def matches() -> list[int]:
        if not typed:
            return list(range(len(rows)))
        low = typed.lower()
        return [i for i, (t, _m) in enumerate(rows) if low in t.lower()]

    while True:
        idxs = matches()
        if not idxs:
            idxs = []
        picked = max(0, min(picked, len(idxs) - 1)) if idxs else 0

        # ── one full frame ──
        stdscr.erase()
        with contextlib.suppress(curses.error):
            sub = stdscr.subwin(min(h - 1, len(idxs) + 7), w, 0, 0)
            sub.border()
        _put(stdscr, 0, max(1, (w - len(title) - 2) // 2), f" {title} ", "title", w)
        flt = f"filter: {typed}" if typed else "type to filter · ↑↓ move · Enter pick · Esc cancel"
        _put(stdscr, 1, 2, _fit(flt, w - 4), "input", w)
        _put(stdscr, 2, 2, "─" * max(4, w - 6), "rule", w)
        visible = idxs[: max(3, h - 9)]
        for vi, ii in enumerate(visible):
            text, marker = rows[ii]
            role = "cursor" if ii == (idxs[picked] if idxs else -1) else "row"
            line = f"  {text}" if role == "row" else f"› {text}"
            if marker:
                pad = max(1, w - 6 - len(line) - len(marker))
                line = line + " " * pad + marker
            _put(stdscr, 3 + vi, 2, _fit(line, w - 4), role, w)
        if len(idxs) > len(visible):
            _put(stdscr, 3 + len(visible), 2, f"… {len(idxs) - len(visible)} more (filter narrows)", "legend", w)
        if not idxs:
            _put(stdscr, 3, 2, "no matches — Backspace to widen", "warn", w)
        count = f"{len(idxs)}/{len(rows)}" if typed else ""
        _put(stdscr, min(h - 2, 3 + max(len(visible), 1) + 1), 2, _fit(count, w - 4), "legend", w)
        # park the hardware cursor ON the filter line (where typing goes) —
        # left alone it blinks at the end of the last row drawn ('128k')
        with contextlib.suppress(curses.error):
            stdscr.move(1, min(w - 2, 2 + len("filter: ") + len(typed)))
        stdscr.refresh()

        ch = _get_key(stdscr)
        if ch in (curses.KEY_ENTER, 10, 13):
            if not idxs:
                continue
            return idxs[picked]
        if ch == 27:
            return None
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            if typed:
                typed = typed[:-1]
                picked = 0
        elif ch in (curses.KEY_UP, ord("k")):
            picked = max(0, picked - 1)
        elif ch in (curses.KEY_DOWN, ord("j")):
            picked = min(len(idxs) - 1, picked + 1)
        elif ch == curses.KEY_RESIZE:
            h, w = stdscr.getmaxyx()
        elif 32 <= ch < 127:
            typed += chr(ch)
            picked = 0


def pick_model_screen(stdscr, config: dict, key: str) -> str:
    """The model picker — SIMPLE (2026-11-03, operator ruling after the
    malformed-mess report): plain model ids, type-to-filter, current
    marked. NO live metadata columns, NO models.dev resolution, NO FTS
    formatting — those made the screen a mess. A typed/pasted id is also
    accepted (the filter line doubles as free entry)."""
    provider = str(config.get("provider") or "")
    if not provider:
        return "no provider selected — set provider first"
    ids, fetch_note = fetch_model_ids(provider, config)
    if not ids:
        return fetch_note
    current = str(config.get(key) or "")
    shown = ids[:MODEL_LIST_CAP]
    if current and current not in shown:
        shown = [current] + shown
    rows = [(mid, "[current]" if mid == current else "") for mid in shown]
    start = next((i for i, mid in enumerate(shown) if mid == current), 0)
    picked = _picker_screen(stdscr, f"model for {provider}", rows, start=start)
    if picked is None:
        return "model unchanged"
    raw = shown[picked]
    changed = _apply(config, key, raw)
    config["__dirty__"] = True
    return f"model = {raw}" + ("  (changed)" if changed else "")


def pick_provider_screen(stdscr, config: dict) -> str:
    """The provider picker as a full-frame screen with key status."""
    from suijin.modules.providers.lib.registry import PROVIDER_REGISTRY

    cur = active_provider(config)
    entries = list(PROVIDER_REGISTRY.items())
    rows = []
    for pid, spec in entries:
        marker = "[active]" if pid == cur else ""
        note = str(getattr(spec, "note", "") or "")[:48]
        key_s = provider_key_status(pid, config)
        rows.append((f"{pid:<14} {key_s}  {note}".rstrip(), marker))
    start = next((i for i, (pid, _s) in enumerate(entries) if pid == cur), 0)
    picked = _picker_screen(stdscr, "provider", rows, start=start)
    if picked is None:
        return "provider unchanged"
    pid = entries[picked][0]
    _apply(config, "provider", pid)
    config["__dirty__"] = True
    return f"provider = {pid}  (changed)"


def pick_effort_screen(stdscr, config: dict) -> str:
    """The effort picker — tiers filtered to what the current model
    supports (falls back to the universal four)."""
    prov = active_provider(config)
    model = str(config.get(f"{prov}_model") or "")
    tiers = ["low", "medium", "high", "max"]
    with contextlib.suppress(Exception):
        from suijin.modules.providers.lib.model_meta import supported_effort_levels

        supported = [str(v).lower() for v in supported_effort_levels(prov, model) or []]
        if supported:
            tiers = supported
    cur = str(config.get("intelligence") or "")
    rows = [(t, "[current]" if t == cur else "") for t in tiers]
    start = next((i for i, t in enumerate(tiers) if t == cur), 0)
    picked = _picker_screen(stdscr, "effort", rows, start=start)
    if picked is None:
        return "effort unchanged"
    _apply(config, "intelligence", tiers[picked])
    config["__dirty__"] = True
    return f"effort = {tiers[picked]}"


def pick_model_curses(stdscr, config: dict, key: str) -> str:
    """Fetch the provider's LIVE model ids and pick one, on-screen."""
    if not is_model_field(key):
        return f"{key} is not a model field (Enter to type an id)"
    provider = str(config.get("provider") or "")
    if not provider:
        return "no provider selected — set `provider` first"
    ids, note = fetch_model_ids(provider, config)
    if not ids:
        return note
    shown = ids[:MODEL_LIST_CAP]
    current = str(config.get(key, "") or "")
    if current and current not in shown:
        shown = [current] + shown
    raw = _prompt(stdscr, f"{provider} models ({len(ids)}) — Enter picks, Esc cancels", default="", choices=shown)
    if raw is None:
        return note
    changed = _apply(config, key, raw)
    return f"{key} = {raw}" + ("  (changed)" if changed else "  (unchanged)") + f" — {note}"


def _apply(config: dict, key: str, raw: str) -> bool:
    """Parse+clamp one raw value into config. True when it changed.

    The ONLY writer in the editor: a value changes here or not at all, so
    navigation can never touch config."""
    fdef = ALL_FIELDS.get(key, ("string",))
    kind = fdef[0]
    raw = str(raw).strip()
    if kind == "bool":
        val = raw.lower() in ("1", "true", "on", "yes", "enable", "enabled")
    elif kind == "int":
        lo, hi = fdef[1]
        val = max(lo, min(hi, int(raw)))
    elif kind == "float":
        lo, hi = fdef[1]
        val = max(lo, min(hi, float(raw)))
    else:
        val = raw
    changed = not _eq(config.get(key), val)
    config[key] = val
    return changed


def _provider_onboarding_curses(stdscr) -> str:
    """First-run provider selection INSIDE curses (arrow-navigable popup
    + masked key entry) — the old flow printed the Rich wizard and a
    blocking input() straight over the curses screen: the screen
    garbled, arrow keys echoed escape garbage, nothing navigated.

    Returns a status note for the editor's status line. Custom
    providers defer to the CLI flow — their multi-field setup stays
    outside curses by design."""
    from suijin.modules.platform.lib.config_loader import ENV_PATH, _write_config, load_config

    options = [
        ("Z.ai (GLM)", "zai", "ZAI_API_KEY"),
        ("OpenRouter (one key → every major model)", "openrouter", "OPENROUTER_API_KEY"),
        ("DeepSeek", "deepseek", "DEEPSEEK_API_KEY"),
        ("OpenAI", "openai", "OPENAI_API_KEY"),
        ("Gemini", "gemini", "GEMINI_API_KEY"),
        ("AMD Cloud", "amd", "AMD_API_KEY"),
        ("Hugging Face", "huggingface", "HF_TOKEN"),
        ("Local (Ollama — no key, free)", "ollama", ""),
        ("Custom OpenAI-compatible → finish in the terminal", "_custom", ""),
    ]
    labels = [o[0] for o in options]
    picked = _prompt(stdscr, "Select AI Provider (↑↓ + Enter)", choices=labels, default=labels[0])
    if picked is None:
        return "onboarding skipped — Settings still works; add a key any time"
    label, provider, env_name = next(o for o in options if o[0] == picked)

    config = load_config()
    if provider == "_custom":
        return "custom provider: quit Settings (q) and run: suijin config"
    if env_name:
        key = _prompt(stdscr, f"{provider} API key (hidden, Enter = skip)", default="", secret=True)
        if key is None:
            key = ""
        config["provider"] = provider
        _write_config(config)
        try:
            ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
            ENV_PATH.write_text(f"{env_name}={key}\n" if key else "")
            if key:
                os.environ[env_name] = key
        except OSError:
            return f"provider set, but .env write failed — export {env_name} by hand"
        return f"provider: {provider}" + (" — key saved" if key else " — key still needed")
    config["provider"] = provider
    _write_config(config)
    try:
        ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
        ENV_PATH.write_text("")
    except OSError:
        pass
    return "local mode: ollama serve + ollama pull <model>"


def _curses_loop(stdscr):
    # blank the alternate screen IMMEDIATELY on entry — terminals restore
    # the PREVIOUS curses session's frame when re-entering the alt screen
    # (the 'box menu flashes before settings' report: stale box-manager
    # frame painted for an instant before this screen drew)
    with contextlib.suppress(Exception):
        stdscr.erase()
        stdscr.refresh()

    import curses

    config, status = load_state()
    if status == "corrupt":
        _put(
            stdscr,
            0,
            0,
            _fit(f"config.json is CORRUPT — refusing to overwrite. Fix it by hand: {CONFIG_PATH}", 120),
            "warn",
        )
        stdscr.refresh()
        stdscr.getch()  # any key dismisses
        return 1
    with contextlib.suppress(Exception):
        # First run (no .env): provider onboarding runs INSIDE curses as
        # an arrow-navigable popup — the CLI wizard's Rich prints and
        # blocking input() used to land on top of the curses screen and
        # garble everything. With .env present this is a silent load.
        from suijin.modules.platform.lib.config_loader import ENV_PATH, load_env

        if not ENV_PATH.exists() and sys.stdin.isatty():
            note = _provider_onboarding_curses(stdscr)
            _draw(stdscr, config, None, 0, note, "ok")
        else:
            load_env()
    _init_colors(stdscr)
    stdscr.keypad(True)
    cursor = 0
    note = ""
    loop_status = "ok"

    def _repaint() -> None:
        _draw(stdscr, config, None, cursor, note, loop_status)

    with contextlib.suppress(Exception):
        stdscr._suijin_repaint = _repaint

    while True:
        items = _row_items(_visible_fields(config))
        if not items:
            return 0
        cursor = max(0, min(cursor, len(items) - 1))
        _repaint()
        note, loop_status = "", "ok"
        ch = _get_key(stdscr)
        key = items[cursor][1]

        if ch in (ord("q"), ord("Q"), 27):  # q / Esc leave (after saving)
            _save_line_quiet(config, status)
            return 0
        if ch in (curses.KEY_UP, ord("k")):
            cursor = (cursor - 1) % len(items)
        elif ch in (curses.KEY_DOWN, ord("j")):
            cursor = (cursor + 1) % len(items)
        elif ch in (curses.KEY_ENTER, 10, 13, ord("e")):  # edit this field
            note, _ = edit_field_curses(stdscr, config, key)
        elif ch == ord("M"):  # model picker — uppercase M only (lowercase m is dead)
            mkey = key if is_model_field(key) else f"{active_provider(config)}{MODEL_KEY_SUFFIX}"
            note = pick_model_screen(stdscr, config, mkey)
        elif ch in (ord("p"), ord("P")):  # provider picker
            note = pick_provider_screen(stdscr, config)
        elif ch in (ord("f"), ord("F")):  # effort picker
            note = pick_effort_screen(stdscr, config)
        elif ch in (ord("s"), ord("S")):
            ok = _save_line(stdscr, config, status)
            note, loop_status = ("saved — " + CONFIG_PATH, "ok") if ok else (f"save failed — {CONFIG_PATH}", "warn")


def _save_line_quiet(config: dict, status: str) -> bool:
    """q saves and quits (the operator never loses an edit they made)."""
    return _save_line(None, config, status)


def _save_line(stdscr, config: dict, status: str) -> bool:
    """Save from the curses screen. True = saved.

    This used to return an exit CODE (0 = ok) while the caller read it as
    a truthy "ok", so every single save reported "save failed" even though
    the file was written. It returns a bool now."""
    if status == "corrupt":
        return False
    try:
        save_config(config)
    except Exception as e:  # noqa: BLE001
        print(f"save error: {e}", file=sys.stderr)
        return False
    return True


def run_editor(console: Console) -> int:
    """Launch the curses editor. Falls back to the Rich print path when
    curses cannot start (a dumb terminal, a CI pty) — Settings always
    opens, never tracebacks."""
    import curses

    try:
        return int(curses.wrapper(_curses_loop) or 0)
    except Exception:  # noqa: BLE001 — no TERM, no terminfo, a broken pty
        # line-mode fallback (also the off-TTY test path)
        return _run_line_mode(console)


def pick_provider(console: Console, config: dict) -> str | None:
    """The provider picker (2026-11-01): numbered, with live key status —
    replacing free-text entry for the most consequential field. Returns
    the chosen provider id or None."""
    from suijin.modules.providers.lib.registry import PROVIDER_REGISTRY

    entries = [(pid, spec) for pid, spec in PROVIDER_REGISTRY.items()]
    lines = []
    cur = active_provider(config)
    for i, (pid, spec) in enumerate(entries, 1):
        mark = " [active]" if pid == cur else ""
        key_s = provider_key_status(pid, config)
        lines.append(
            f"  {i:>2}. {pid:<14} {spec.note[:52]:<52} {key_s}{mark}"
            if spec.note
            else f"  {i:>2}. {pid:<14} {key_s}{mark}"
        )
    console.print("[bold]provider[/bold] — pick a number (blank = cancel):")
    console.print("\n".join(lines))
    try:
        raw = console.input("[dim]number[/dim] ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if raw.isdigit() and 1 <= int(raw) <= len(entries):
        return entries[int(raw) - 1][0]
    return None


def pick_model(console: Console, config: dict, field_key: str) -> str | None:
    """The model picker: live ids merged with models.dev metadata
    (price/ctx), type-to-filter in curses; numbered here. Returns the
    chosen model id or None."""
    prov = active_provider(config)
    ids, fetch_note = fetch_model_ids(prov, config)
    if not ids:
        console.print(f"[yellow]no live ids[/yellow] — {fetch_note}")
        return None
    from suijin.modules.providers.lib import model_meta as _mm

    console.print(f"[bold]model for {prov}[/bold] — pick a number (blank = cancel):")
    cur = str(config.get(field_key) or "")
    shown = ids[:MODEL_LIST_CAP]
    for i, mid in enumerate(shown, 1):
        with contextlib.suppress(Exception):
            price = _mm.resolve_pricing(prov, mid, config)
            win = _mm.resolve_context_window(prov, mid, config)
            meta = (
                f"${price[0]:.2f}/${price[1]:.2f} · {(win or 0) // 1000}k"
                if price
                else f"{(win or 0) // 1000}k ctx"
                if win
                else ""
            )
        mark = " [current]" if mid == cur else ""
        console.print(f"  {i:>2}. {mid:<48} {meta}{mark}")
    try:
        raw = console.input("[dim]number (or paste any id)[/dim] ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if raw.isdigit() and 1 <= int(raw) <= len(shown):
        return shown[int(raw) - 1]
    return raw or None


def _run_line_mode(console: Console) -> int:
    """The no-curses fallback: a printed table + a command line. Used by CI
    and by terminals curses can't drive."""
    config, status = load_state()
    cursor = 0
    note = ""
    while True:
        visible = _visible_fields(config)
        items = _row_items(visible)
        cursor = max(0, min(cursor, len(items) - 1))
        _render(console, config, visible, items, cursor, note)
        note = ""
        try:
            line = console.input("[dim]n next · e <field> <value> · m <field> · s save · q quit[/] ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        low = line.lower()
        if low in ("q", "quit", ""):
            return 0
        if low == "s":
            config.pop("__dirty__", None)
            return _save(console, config, status)
        if low in ("p", "provider"):
            picked = pick_provider(console, config)
            if picked:
                _apply(config, "provider", picked)
                config["__dirty__"] = True
                note = f"provider = {picked} — 's' to save"
            else:
                note = "provider unchanged"
        elif low in ("m",) or low.startswith("m "):
            mkey = f"{active_provider(config)}{MODEL_KEY_SUFFIX}"
            picked = pick_model(console, config, mkey)
            if picked:
                _apply(config, mkey, picked)
                config["__dirty__"] = True
                note = f"{mkey} = {picked} — 's' to save"
            else:
                note = "model unchanged"
        elif low.startswith("e "):
            parts = (line.split(" ", 2) + ["", ""])[:3]
            try:
                _apply(config, parts[1].strip(), parts[2])
            except Exception as e:  # noqa: BLE001
                note = f"{parts[1]}: {e}"
        elif low == "n":
            cursor += 1
        else:
            note = "unknown command — n / e <field> <value> / m model picker / p provider picker / s / q"
        if low == "n" and items:
            pass
    return 0


def _save(console: Console, config: dict, status: str) -> int:
    if status == "corrupt":
        console.print(f"[bold red]refusing to save[/] — config.json is corrupt; fix it by hand: {CONFIG_PATH}")
        return 1
    try:
        save_config(config)
    except Exception as e:  # noqa: BLE001
        console.print(f"[bold red]save failed[/] — {type(e).__name__}: {e}")
        return 1
    console.print(f"[green]saved[/] → {CONFIG_PATH}")
    return 0


def main() -> int:
    if not sys_stdin_tty():
        # Non-interactive (CI, pipes): print the summary, never start a TUI
        cfg = load_config()
        model = cfg.get(f"{cfg.get('provider', '')}_model", "—")
        print(f"settings: {CONFIG_PATH}")
        print(f"  provider: {cfg.get('provider', '—')}   model: {model}")
        print("non-interactive — edit config.json directly or run in a terminal")
        return 0
    console = Console()
    try:
        return run_editor(console)
    except KeyboardInterrupt:  # Ctrl+C at the prompt — quiet exit
        console.print("\n[dim]cancelled[/dim]")
        return 130
    except Exception as e:  # noqa: BLE001 — Settings must never traceback
        console.print(f"[bold red]settings error[/] — {type(e).__name__}: {e}")
        return 1


def sys_stdin_tty() -> bool:
    try:
        return sys.stdin.isatty()
    except Exception:  # noqa: BLE001
        return False


if __name__ == "__main__":
    raise SystemExit(main())
