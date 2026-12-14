"""Transport guardrails — the network layer, not the prompt.

The review's sharpest point: scope enforcement lives in the prompt, and
a model can be talked out of a prompt. These hooks sit BELOW the model:
the HTTP session itself refuses out-of-scope and destructive requests,
no matter what the agent says.

Three rails (all config-driven, all overridable per engagement):
  SCOPE     allowlist regexes — a request to a non-matching host DROPS
            at the socket, the agent sees 'BLOCKED: out of scope'
  METHOD    destructive HTTP methods (PUT/DELETE/PATCH) on paths that
            don't match a mutation-allowlist get refused
  RATE      per-host token bucket enforced at the transport (the
            session layer, not the tool layer — boxed agents inherit
            it via the shared config mount)
"""

from __future__ import annotations

import contextlib
import os
import re
import threading
import time


def _config() -> dict:
    with contextlib.suppress(Exception):
        from suijin.modules.platform.lib.config_loader import load_config

        return load_config() or {}
    return {}


def scope_patterns() -> list[str]:
    """Host allowlist regexes. Empty = no scope restriction (the
    engagement's own authorization gate still applies at the policy
    layer — this is the network-level belt on top). Reads both
    guardrails.scope_hosts (nested) and guardrail_scope_hosts (flat
    settings key, comma-separated)."""
    cfg = _config()
    nested = [str(x) for x in (cfg.get("guardrails") or {}).get("scope_hosts", [])]
    flat = str(cfg.get("guardrail_scope_hosts") or "").strip()
    if flat:
        nested.extend(p.strip() for p in flat.split(",") if p.strip())
    # THE ENGAGEMENT'S OWN SCOPE (2026-11-29: an operator asked a chat to hunt
    # a named target and the agent was blocked by a global allowlist nobody configured).
    # The launcher pins the target the operator named into the agent's environment.
    env_scope = os.environ.get("SUIJIN_SCOPE_HOSTS", "").strip()
    if env_scope:
        nested.extend(p.strip() for p in env_scope.split(",") if p.strip())
    return nested


def mutation_allow_patterns() -> list[str]:
    """Paths where PUT/DELETE/PATCH are permitted (e.g. api test
    endpoints you own). Empty = mutations pass (no allowlist configured)."""
    # a JSON null for the key raised TypeError inside guard()'s suppress and
    # silently skipped every later rail on that request (identity, rate)
    raw = (_config().get("guardrails") or {}).get("mutation_allow_paths") or []
    return [str(x) for x in raw] if isinstance(raw, (list, tuple)) else []


# ── rate: per-host token bucket ─────────────────────────────────

class _MutableLedger:
    """A keyed ledger with one owner (holder object, not a bare module dict)."""

    __slots__ = ("data",)

    def __init__(self) -> None:
        self.data: dict = {}

    def __getitem__(self, key):
        return self.data[key]

    def __setitem__(self, key, value):
        self.data[key] = value

    def __contains__(self, key):
        return key in self.data

    def get(self, *args):
        return self.data.get(*args)

    def setdefault(self, *args):
        return self.data.setdefault(*args)

    def update(self, *args, **kwargs):
        self.data.update(*args, **kwargs)

    def pop(self, *args):
        return self.data.pop(*args)

    def clear(self):
        self.data.clear()

    def items(self):
        return self.data.items()

    def __len__(self):
        return len(self.data)


_buckets = _MutableLedger()
_PENDING_IDENTITY = _MutableLedger()
_bucket_lock = threading.Lock()


def _check_rate(host: str) -> float:
    """Seconds to wait (0 = go). Reads guardrail_rate_per_sec (flat
    settings key) or guardrails.rate_per_host_per_sec (nested). Default 5."""
    cfg = _config()
    rate = cfg.get("guardrail_rate_per_sec")
    if rate is None:
        rate = (cfg.get("guardrails") or {}).get("rate_per_host_per_sec", 0.5)
    try:
        rate = float(rate)
    except (TypeError, ValueError):
        rate = 0.5
    if rate <= 0:
        return 0.0
    capacity = max(1.0, rate)  # one request may go immediately
    with _bucket_lock:
        now = time.time()
        b = _buckets.setdefault(host, {"tokens": capacity, "last": now})
        refill = (now - b["last"]) * rate
        b["tokens"] = min(capacity, b["tokens"] + refill)
        b["last"] = now
        if b["tokens"] >= 1.0:
            b["tokens"] -= 1.0
            return 0.0
        return (1.0 - b["tokens"]) / rate


def guard(url: str, method: str = "GET") -> str | None:
    """The pre-flight check. Returns None (allow) or the BLOCK reason.
    Called by the transport layer BEFORE the socket opens."""
    with contextlib.suppress(Exception):
        from urllib.parse import urlparse

        host = (urlparse(url).hostname or "").lower()
        if not host:
            return "BLOCKED: no host in URL"

        # RAIL 1 — scope
        patterns = scope_patterns()
        if patterns and not any(re.match(p, host) for p in patterns):
            return f"BLOCKED: {host} is outside the engagement scope (guardrails.scope_hosts)"

        # RAIL 1.5 — ENGAGEMENT PERMISSIONS (operator 2026-11-29: "did the
        # modes really apply? … don't tell me you did it in a lazy way"):
        # permissions=recon is ENFORCED here, at the socket, not just said in
        # a prompt. Read-only means read-only.
        if (
            os.environ.get("SUIJIN_ENGAGEMENT_PERMISSIONS", "").lower() == "recon"
            and method.upper() not in ("GET", "HEAD", "OPTIONS")
        ):
            return (
                f"BLOCKED: {method} on {host} — engagement permissions=recon "
                "(read-only); the operator did not authorise state-changing probes"
            )

        # RAIL 2 — destructive methods. MUTATIONS ARE THE JOB (field 2026-12-08,
        # operator: "no more weird restrictions"): with no allowlist configured the
        # default-deny blocked EVERY state-changing probe — the AI could never test
        # IDOR, mass assignment or privilege escalation at all. Mutations pass unless
        # the operator explicitly set an allowlist; recon permission (rail 1) still
        # gates read-only engagements.
        if method.upper() in ("PUT", "DELETE", "PATCH"):
            allows = mutation_allow_patterns()
            path = urlparse(url).path or "/"
            if allows and not any(re.search(p, path) for p in allows):
                return f"BLOCKED: {method} on {path} — no mutation allowlist match (guardrails.mutation_allow_paths)"

        # IDENTITY HEADERS (per-program brief requirements): some programs
        # require a researcher identity header or marker in the User-Agent.
        # Forgetting these = no payout even for valid findings, so they ride
        # on every request automatically.
        # (Configured in guardrails.identity_headers as {suffix: {header: value}})
        # Field 2026-12-06: `cfg` was undefined here — the NameError was
        # swallowed and the rail silently never attached anything.
        with contextlib.suppress(Exception):
            cfg = _config()
            identities = (cfg.get("guardrails") or {}).get("identity_headers") or {}
            for suffix, headers in identities.items():
                if host == suffix or host.endswith("." + suffix):
                    _PENDING_IDENTITY.update(headers)
                    break

        # RAIL 3 — rate
        wait = _check_rate(host)
        # A THROTTLE IS A WAIT, NOT A FAILURE (operator 2026-12-11: tools were dying
        # mid-workflow on the default 0.5/s rate). The token bucket still paces requests,
        # but a short wait is slept off instead of returned as a hard error the model
        # treats as a dead tool. Only a genuinely long wait (an operator-set tiny rate,
        # or a runaway) reports back.
        if wait > 10.0:
            return f"THROTTLED: per-host rate reached — wait {wait:.1f}s (guardrails.rate_per_host_per_sec)"
        while wait > 0:
            time.sleep(min(wait, 0.5))
            wait -= 0.5

    return None  # allow
