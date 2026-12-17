"""console_api · metrics_health — moved out of the one file, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Body, HTTPException  # noqa: E402,F401
from fastapi.responses import JSONResponse  # noqa: E402,F401

import suijin.server.web.console_api as _facade  # the shared core + state

router = APIRouter()  # this domain's routes; assembled into the console router

@router.get("/api/dashboard")
def dashboard():
    intents = _facade._intents()
    fs = _facade._findings()
    agents = _facade._live_agents()
    scans = [_facade._scan_shape(i) for i in intents[:50]]
    cases = []
    for name in _facade._swarm_names():
        cases.append({
            "id": name, "target": name, "targetType": "web-app",
            "latestScanId": "", "scanCount": sum(1 for i in intents if (i.get("swarm") or "default") == name),
            "familyCount": 0, "activeRunCount": sum(
                1 for a in agents if a["swarm"] == name and not a["dead"]),
            "reviewCount": 0, "openWorkItemCount": 0,
        })
    queue = {
        "runnable": sum(1 for i in intents if i.get("state") == "open"),
        "active": sum(1 for i in intents if i.get("state") == "running"),
        "blockedByDependency": sum(1 for i in intents if i.get("state") == "blocked"),
        "manualReview": 0, "staleWorkers": 0, "recoveredClaims": 0,
    }
    workers = [{
        "id": a["id"], "role": "orchestrator",
        "status": "running" if not a["dead"] else "stopped",
        "label": a["lane"][:60], "currentCaseId": a["swarm"],
        "currentCaseTarget": a["swarm"], "currentWorkItemId": None,
        "currentWorkItemTitle": None, "currentWorkItemKind": None,
        "currentScanId": None, "pid": None, "host": None, "lastError": None,
        "heartbeatAt": _facade._now_iso(), "startedAt": _facade._now_iso(), "updatedAt": _facade._now_iso(),
        "isActive": not a["dead"],
    } for a in agents]
    return {"cases": cases, "scans": scans,
            "groups": _facade._merged_groups(fs)[:40],
            "workers": workers, "queue": queue}

@router.post("/api/control/stop-daemon")
def stop_daemon():
    """The dashboard's Stop engine — stop every agent for real.

    KILL BEFORE THE ROWS GO (field 2026-12-07, same lesson as ops_swarm_delete): this
    used to publish /cmd/stop fire-and-forget, flip the table to 'stopped', and answer
    {"ok": true, "stopped": true} without touching a single process. The processes are
    named in the roster while it still exists — read them, SIGTERM each, then update."""
    _facade._publish("/cmd/stop", {})
    killed = 0
    with _facade.contextlib.suppress(Exception):
        db = sqlite3.connect(str(_facade._swarm_db()), timeout=5)
        try:
            # pids live in the lifecycle's per-identity files — the roster has no pid column
            from suijin.server.swarm.lifecycle import kill_agent as _kill_agent

            identities = [r[0] for r in db.execute("SELECT id FROM agents WHERE status != 'dead'").fetchall()]
            for identity in identities:
                if _kill_agent(str(identity), 15):
                    killed += 1
            db.execute("UPDATE agents SET status = 'stopped' WHERE status != 'dead'")
            db.commit()
        finally:
            db.close()
    return {"ok": True, "stopped": True, "signalled": killed}

@router.post("/api/control/recover-stale-workers")
def recover_stale():
    return {"ok": True, "recovered": 0}

@router.post("/api/control/prune-stopped-workers")
def prune_stopped():
    """Delete stopped and stale agent rows, and SAY the real count.

    The facade does not re-export the stdlib modules, so ``sqlite3`` was
    an AttributeError the suppress hid - the prune deleted nothing and always
    answered 0 (test_subsystem_truth caught it). Import the stdlib here."""
    import sqlite3
    import time

    deleted = 0
    error = ""
    try:
        db = sqlite3.connect(str(_facade._swarm_db()), timeout=5)
        try:
            cur = db.execute("DELETE FROM agents WHERE status = 'stopped' OR last_heartbeat < ?", (time.time() - 300,))
            deleted = max(0, cur.rowcount or 0)
            db.commit()
        finally:
            db.close()
    except Exception as cause:  # noqa: BLE001 - reported, never hidden
        error = f"{type(cause).__name__}: {cause}"
    return {"ok": not error, "deleted": deleted, **({"error": error} if error else {})}

@router.get("/api/console/doctor")
def doctor():
    provs = _facade.providers()
    zai = _facade._zai_configured()
    doc_provs = []
    for p in provs["providers"]:
        doc_provs.append({**p, "diagnostics": _facade._cached_diagnostics(str(p["id"]), bool(p["configured"]))})
    import platform as _platform

    import suijin
    from suijin.server.web import box_status

    runtime = _facade._runtime() or {}
    leader = str(runtime.get("model") or "")
    owner = next((p for p in provs["providers"] if str(p.get("id")) == str(runtime.get("providerId"))), {}) or {}
    provider_label = " · ".join(part for part in (str(owner.get("label") or ""), leader) if part)
    version = str(getattr(suijin, "__version__", "") or "unknown")
    return {
        "version": version,
        "runtime": {
            "node": "24",
            "nodeSupported": True,
            "platform": "host",
            "arch": _platform.machine() or "unknown",
            "engine": "suijin",
            "engineVersion": version,
            "releaseChannel": "stable",
        },
        "availability": {
            "hasApiKey": zai,
            "availableRuntimes": ["z-ai"],
            "apiRuntime": {"configured": bool(leader), "valid": bool(leader), "providerLabel": provider_label},
        },
        "providers": doc_provs,
        "prerequisites": [
            {"id": "coordinator", "available": bool(_facade._bus()), "required": False},
            {"id": "sandbox-engine", "available": box_status.snapshot().get("engine") == "running", "required": False},
        ],
        "settings": {"onboardingCompleted": True, "analyticsLevel": "off",
                     "diagnosticReporting": "off", "executionProfile": "local"},
    }


__all__ = ['dashboard', 'doctor', 'prune_stopped', 'recover_stale', 'stop_daemon']
