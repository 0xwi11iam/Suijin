"""console_api · scans — moved out of misc_routes, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

import suijin.server.web.console_api as _facade  # the shared core + state

from fastapi import APIRouter, Body, HTTPException  # noqa: F401
from fastapi.responses import JSONResponse  # noqa: F401

router = APIRouter()  # this domain's routes; assembled into the console router

def _scan_shape(i: dict) -> dict:
    state = (i.get("state") or "open").lower()
    status = {"running": "running", "done": "completed", "blocked": "failed",
              "exhausted": "failed", "open": "queued"}.get(state, state)
    started = float(i.get("created_at") or _facade.time.time())
    done = status == "completed"
    return {
        "id": str(i.get("id") or ""), "target": (i.get("title") or "")[:120],
        "depth": "default", "runtime": "api", "mode": "hunt", "status": status,
        "startedAt": _facade.time.strftime("%Y-%m-%dT%H:%M:%SZ", _facade.time.gmtime(started)),
        "completedAt": _facade.time.strftime("%Y-%m-%dT%H:%M:%SZ", _facade.time.gmtime(started)) if done else None,
        "durationMs": None, "summary": _facade._scan_summary(),
    }

def _scan_summary() -> dict:
    fs = _facade._findings()
    sev = {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
    for f in fs:
        s = (f["severity"] or "info").lower()
        sev[s if s in sev else "info"] += 1
    # An attack is an exploit that was built and run — one catalog entry each. This used to be
    # findings × 3, a number with nothing behind it (2026-11-28).
    attacks = 0
    with _facade.contextlib.suppress(Exception):
        attacks = sum(len(entries) for entries in _facade._catalog_index().values())
    return {"totalFindings": len(fs), "totalAttacks": attacks, **sev}

@router.get("/api/scans")
def scans():
    return {"scans": [_facade._scan_shape(i) for i in _facade._intents()[:100]]}

@router.get("/api/scans/{scan_id}")
def scan_one(scan_id: str):
    for i in _facade._intents():
        if str(i.get("id")) == scan_id:
            return {"scan": _facade._scan_shape(i)}
    return JSONResponse({"scan": _facade._scan_shape({"id": scan_id, "title": scan_id, "state": "open", "created_at": _facade.time.time()})})

__all__ = ['_scan_shape', '_scan_summary', 'scan_one', 'scans']
