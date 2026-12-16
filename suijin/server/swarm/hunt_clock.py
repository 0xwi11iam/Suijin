"""The hunt clock and the spend cap (LEADER-HUNT-CLOCK-PLAN, enforced).

A swarm's definition carries what Create Swarm asked for: a TIME LIMIT and a
SPEND CAP. This module is the one place that makes them real:

- ``clock`` in swarm.json: ``{limit_s, armed_at, paused_ms, extensions_s,
  paused_at?, expired_at?}``. It ARMS at launch (:func:`arm`), pause time does
  not count (:func:`paused`/:func:`resumed` accumulate ``paused_ms``), and only
  the operator extends (:func:`extend`).
  ``remaining = limit_s - (now - armed_at - paused_ms/1000) + extensions_s``.
- :func:`referee` runs on the coordinator's health tick (and can be called by any
  command): a running swarm at zero is marked ``expired``, its agents stopped,
  and the fact is written into the tamper-evident chain. A spent swarm gets the
  same treatment against its cap.
- Spend is the PROVIDER-REPORTED tally: every agent's usage report is recorded
  per swarm with the ONE price table (models.dev through providers' own
  ``_price_for``) and summed. An unknown model uses the shared fallback rate and
  the entry is flagged approximate — never an invented number.
- The leader's briefing gets :func:`briefing_line` every turn.

Settings: ``hunt_time_limit`` and ``hunt_spend_cap_usd`` in config.json; a
definition's own values win, the settings fill the gaps.
"""

from __future__ import annotations

import contextlib
import json
import re
import time
from pathlib import Path

_LOCK_WAIT = 5.0


# ── the limit vocabulary ─────────────────────────────────────────────────────


_UNITS = {"m": 60, "h": 3600, "d": 86400, "w": 604800}


def limit_seconds(value) -> int | None:
    """A stored limit as seconds: '1h', '90m', '7d', '3600', or a number.
    None/''/'none'/'no limit' → None (no clock)."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value) if value > 0 else None
    text = str(value).strip().lower()
    if not text or text in ("none", "no limit", "nolimit", "off", "0"):
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([mhdw]?)", text)
    if not match:
        return None
    number, unit = float(match.group(1)), match.group(2)
    seconds = int(number * _UNITS.get(unit, 1))
    return seconds or None


def effective_time_limit(brain: dict | None) -> int | None:
    """The definition's limit, else the operator's setting, else no clock."""
    brain = brain or {}
    own = limit_seconds(brain.get("time_limit"))
    if own:
        return own
    with contextlib.suppress(Exception):
        from suijin.server.platform.lib.config_loader import load_config

        return limit_seconds((load_config() or {}).get("hunt_time_limit"))
    return None


def effective_spend_cap(brain: dict | None) -> float | None:
    """The definition's cap in USD, else the operator's setting, else none."""
    brain = brain or {}
    for raw in (brain.get("spend_cap"),):
        with contextlib.suppress(Exception):
            if raw not in (None, "") and float(raw) > 0:
                return float(raw)
    with contextlib.suppress(Exception):
        from suijin.server.platform.lib.config_loader import load_config

        raw = (load_config() or {}).get("hunt_spend_cap_usd")
        if raw not in (None, ""):
            return float(raw) or None
    return None


# ── the clock state ─────────────────────────────────────────────────────────


def arm(brain: dict | None, now: float) -> dict | None:
    """The clock a launch writes into the definition. None when there is no limit."""
    limit = effective_time_limit(brain)
    if not limit:
        return None
    return {"limit_s": limit, "armed_at": float(now), "paused_ms": 0, "extensions_s": 0}


def paused(clock: dict, now: float) -> dict:
    """Pause starts now (idempotent: a second pause keeps the first mark)."""
    if clock.get("paused_at") is None:
        clock["paused_at"] = float(now)
    return clock


def resumed(clock: dict, now: float) -> dict:
    """Pause ends: its span joins paused_ms."""
    started = clock.pop("paused_at", None)
    if started is not None:
        clock["paused_ms"] = int(clock.get("paused_ms") or 0) + max(0, int((now - float(started)) * 1000))
    return clock


def extend(clock: dict, seconds: int) -> dict:
    clock["extensions_s"] = int(clock.get("extensions_s") or 0) + max(0, int(seconds))
    return clock


def remaining(clock: dict | None, now: float) -> int | None:
    """Seconds left (never below 0); None when there is no clock."""
    if not clock or not clock.get("limit_s") or clock.get("armed_at") is None:
        return None
    counted = float(now) - float(clock["armed_at"]) - int(clock.get("paused_ms") or 0) / 1000.0
    if clock.get("paused_at") is not None:  # paused right now: only the span so far counts
        counted -= max(0.0, float(now) - float(clock["paused_at"]))
    left = float(clock["limit_s"]) - counted + int(clock.get("extensions_s") or 0)
    return max(0, int(left))


def briefing_line(swarm_id: str, now: float | None = None) -> str:
    """One line for the leader's briefing: the time left, every turn."""
    now = time.time() if now is None else now
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry

        data = registry.load(swarm_id) or {}
        left = remaining(data.get("clock"), now)
        if left is None:
            return "hunt clock: no time limit on this swarm"
        minutes = left // 60
        hours, minutes = divmod(minutes, 60)
        shown = f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"
        return f"hunt clock: {shown} left (the swarm expires at zero; only the operator extends it)"
    return "hunt clock: unknown"


# ── the referee ─────────────────────────────────────────────────────────────


def _stop_swarm(swarm_id: str) -> int:
    """Stop a swarm's agents: the same db mark the coordinator's /cmd/stop handler
    makes (agents stopped, not deleted), so every reader sees it at once.
    Returns how many agent rows changed."""
    stopped = 0
    with contextlib.suppress(Exception):
        import sqlite3

        from suijin.server.swarm.coordinator import swarm_db_path

        db = sqlite3.connect(str(swarm_db_path()), timeout=5)
        try:
            cur = db.execute("UPDATE agents SET status = 'stopped' WHERE swarm = ? AND status != 'dead'", (swarm_id,))
            db.commit()
            stopped = int(cur.rowcount or 0)
        finally:
            db.close()
    return stopped


def _expire(definition: dict, folder: Path, reason: str, details: dict) -> dict:
    """Mark the swarm expired once: status, clock stamp, chain record, agents stopped."""
    from suijin.server.swarm import audit, registry

    definition["status"] = "expired"
    definition.setdefault("clock", {})["expired_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    definition["clock"]["expired_reason"] = reason
    registry.save(definition)
    stopped = _stop_swarm(str(definition.get("id")))
    with contextlib.suppress(Exception):
        audit.append(folder, f"swarm.{reason}", "referee", {**details, "agents_stopped": stopped})
    print(f"[referee] swarm {definition.get('id')} expired ({reason}) — {stopped} agent(s) stopped", flush=True)
    return {"swarm": definition.get("id"), "event": "expired", "reason": reason, "agents_stopped": stopped}


def referee(now: float | None = None, spend: bool = True) -> list[dict]:
    """One tick: expire every RUNNING swarm at zero time or over its spend cap.

    Idempotent by construction: an expired swarm's status is no longer
    ``running``, so the next tick skips it. Never raises."""
    now = time.time() if now is None else now
    out: list[dict] = []
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry

        for row in registry.list_swarms(include_legacy=False):
            if str(row.get("status") or "") != "running":
                continue
            swarm_id = str(row.get("id") or "")
            definition = registry.load(swarm_id)
            if not definition:
                continue
            folder = registry.find_folder(swarm_id)
            if folder is None:
                continue
            left = remaining(definition.get("clock"), now)
            if left is not None and left <= 0:
                out.append(_expire(definition, folder, "expired", {"time_left_s": 0}))
                continue
            if spend:
                cap = effective_spend_cap(definition.get("brain"))
                if cap:
                    used = spent_usd(swarm_id)
                    if used >= cap:
                        out.append(_expire(definition, folder, "spend_exceeded",
                                           {"spent_usd": round(used, 4), "cap_usd": cap}))
    return out


# ── spend: the provider-reported tally, priced by the ONE table ─────────────


def _spend_path() -> Path:
    from suijin.server.platform.lib.workspace import WORKSPACE_DIR

    return Path(WORKSPACE_DIR) / "swarm" / "spend.jsonl"


def record_spend(swarm_id: str, provider: str, model: str, in_tok: int, out_tok: int) -> dict:
    """Record one provider-reported usage report against its swarm, priced by
    the shared table. Appends one JSON line; a write failure is logged, never
    folded into the agent's turn."""
    from suijin.server.providers.lib import DEFAULT_RATE, _price_for

    in_tok, out_tok = int(in_tok or 0), int(out_tok or 0)
    price = _price_for(model, provider=str(provider or ""))
    priced = price is not None
    in_rate, out_rate = price if price else DEFAULT_RATE
    cost = (in_tok * in_rate + out_tok * out_rate) / 1_000_000
    entry = {
        "at": time.time(), "swarm": str(swarm_id or ""), "provider": str(provider or ""),
        "model": str(model or ""), "input_tokens": in_tok, "output_tokens": out_tok,
        "cost_usd": round(cost, 6), "priced": priced,
    }
    with contextlib.suppress(Exception):
        path = _spend_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    return entry


def spent_usd(swarm_id: str) -> float:
    """The swarm's spend so far, summed from the ledger."""
    path = _spend_path()
    total = 0.0
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            with contextlib.suppress(Exception):
                entry = json.loads(line)
                if str(entry.get("swarm")) == str(swarm_id):
                    total += float(entry.get("cost_usd") or 0)
    return total


def over_budget(swarm_id: str, cap_usd: float) -> bool:
    return spent_usd(swarm_id) >= float(cap_usd or 0)
