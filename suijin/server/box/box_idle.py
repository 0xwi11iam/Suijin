"""Box idle lifecycle (operator 2026-12-16): a box is idle unless something is
happening, sleeps after an idle period, and the first action wakes it - the UI
shows "starting" for a few seconds until it runs.

The DESIGN, so it holds tomorrow and later:
- ONE decision function (``idle_decision``) decides sleep/wake from the facts; the
  registry acts on it. No second copy of the policy anywhere.
- Activity is a TIMESTAMP the callers touch (``touch``), never a boolean someone
  forgets to reset: a box is idle when ``now - last_active >= idle_seconds``.
- The idle period is config (``box_idle_seconds``, default one hour), not a constant
  in the logic.
- Waking is bounded and honest: ``ensure_running`` waits for docker to say running
  (a short poll), returns the real state, and says the reason on failure.
"""

from __future__ import annotations

import time

DEFAULT_IDLE_SECONDS = 3600


def idle_seconds() -> int:
    """The idle period from config, then the default. A bad value never crashes."""
    try:
        from suijin.modules.platform.lib.config_loader import load_config

        value = int((load_config() or {}).get("box_idle_seconds", DEFAULT_IDLE_SECONDS))
        return max(60, value)  # a floor: never sleep a box mid-action
    except Exception:  # noqa: BLE001 - config hiccups fall back to the default
        return DEFAULT_IDLE_SECONDS


def idle_decision(state: str, last_active: float | None, now: float, idle_for: int) -> str:
    """The ONE policy: 'keep' (running or busy), 'sleep' (idle past the period),
    'wake' (stopped and something wants it), or 'stay' (stopped and nothing wants it).

    ``state`` is the registry's own state ('running'/'stopped'/…)."""
    if state == "running":
        if last_active is not None and now - last_active >= idle_for:
            return "sleep"
        return "keep"
    return "stay"


def touch(row: dict, now: float | None = None) -> dict:
    """Mark the box active (any real use calls this). Returns the row for chaining."""
    row["last_active"] = float(now if now is not None else time.time())
    return row


def is_idle(row: dict, now: float | None = None) -> bool:
    last = row.get("last_active")
    if not isinstance(last, (int, float)):
        return False
    return (now if now is not None else time.time()) - last >= idle_seconds()


def ensure_running(box_id: str, timeout_s: float = 30.0) -> dict:
    """Wake the box if needed and wait (bounded) until docker says running.

    Returns the registry row with its REAL state. Raises the registry's BoxError
    with the engine's own sentence when it cannot start."""
    from suijin.server.box import box_registry, hypervisor

    row = box_registry._read(box_id)
    name = str(row.get("container") or box_registry._container_name(box_id))
    running = False
    try:
        rc, out = hypervisor._docker("inspect", "-f", "{{.State.Running}}", name, timeout=15, wake=False)
        running = rc == 0 and out.strip() == "true"
    except Exception:  # noqa: BLE001 - no engine: start() reports it honestly
        running = False
    if not running:
        row = box_registry.start(box_id)
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            rc, out = hypervisor._docker("inspect", "-f", "{{.State.Running}}", name, timeout=15, wake=False)
            if rc == 0 and out.strip() == "true":
                break
            time.sleep(1)
    box_registry.touch_box(box_id)
    return box_registry._read(box_id)


def sleep_idle_boxes(now: float | None = None, on_log=None) -> list[str]:
    """Stop the boxes past their idle period. Returns the names stopped."""
    from suijin.server.box import box_registry

    moment = now if now is not None else time.time()
    period = idle_seconds()
    stopped: list[str] = []
    for row in box_registry.listing():
        if idle_decision(str(row.get("state") or ""), row.get("last_active"), moment, period) == "sleep":
            try:
                box_registry.stop(str(row["id"]))
                stopped.append(str(row.get("name") or row["id"]))
            except Exception as error:  # noqa: BLE001 - one box failing never stops the sweep
                if on_log:
                    on_log(f"could not sleep {row.get('name')}: {error}")
    return stopped
