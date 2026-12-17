"""console_api · intents — moved out of misc_routes, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException  # noqa: F401
from fastapi.responses import JSONResponse  # noqa: F401

import suijin.server.web.console_api as _facade  # the shared core + state

router = APIRouter()  # this domain's routes; assembled into the console router

def _intents(session: str | None = None) -> list[dict]:
    conn = _facade._db()
    if not conn:
        return []
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(intents)").fetchall()]
        want = [c for c in ("id", "text", "title", "state", "created_at", "swarm", "updated_at", "engagement", "agent_id") if c in cols]
        if not want:
            return []
        q = f"SELECT {','.join(want)} FROM intents ORDER BY created_at DESC LIMIT 200"
        out = []
        for r in conn.execute(q).fetchall():
            d = dict(r)
            if not d.get("title"):
                d["title"] = d.get("text") or ""
            sw = d.get("swarm") or "default"
            if session and sw != session:
                continue
            out.append(d)
        return out
    finally:
        conn.close()

__all__ = ['_intents']
