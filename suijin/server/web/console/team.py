"""console_api · team — moved out of misc_routes, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

import suijin.server.web.console_api as _facade  # the shared core + state

from fastapi import APIRouter, Body, HTTPException  # noqa: F401
from fastapi.responses import JSONResponse  # noqa: F401

router = APIRouter()  # this domain's routes; assembled into the console router

@router.get("/api/team/session")
def team_session():
    return {"enabled": False, "sso": False}

@router.get("/api/team/users")
def team_users():
    return {"users": []}

__all__ = ['team_session', 'team_users']
