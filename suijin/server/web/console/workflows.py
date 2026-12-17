"""console_api · workflows — moved out of misc_routes, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException  # noqa: F401
from fastapi.responses import JSONResponse  # noqa: F401

import suijin.server.web.console_api as _facade  # the shared core + state

router = APIRouter()  # this domain's routes; assembled into the console router

def _workflow(f: dict) -> dict:
    status = "human_review" if f["status"] in ("reported", "new") else "in_progress"
    fp = _facade.re.sub(r"[^a-z0-9]+", "-", (f["title"] or "finding").lower()).strip("-")[:60]
    saved = _facade._ledger("workflow").get(fp)
    persisted = (saved or {}).get("workflowStatus") or status
    assignee = (saved or {}).get("workflowAssignee") or f["agent"]
    updated = (saved or {}).get("workflowUpdatedAt")
    return {
        "status": persisted, "persistedStatus": persisted, "recommendedStatus": status,
        "phase": "in_progress" if persisted == "in_progress" else "todo",
        "reviewGate": "none", "reviewReason": None, "assignee": assignee,
        "updatedAt": updated, "consensus": "pending", "activeAgentRoles": [],
        "evidenceSignal": "medium" if f["status"] == "reported" else "weak",
        "verdictCounts": {"truePositive": 0, "falsePositive": 0, "unsure": 0, "total": 0},
    }

@router.get("/api/console/workflow-definitions")
def workflow_definitions():
    return {"definitions": []}

@router.get("/api/console/workflow-tool-catalog")
def workflow_tool_catalog():
    tools = []
    with _facade.contextlib.suppress(Exception):
        from suijin.modules.tools.lib.dispatch import list_route_tools

        tools = [{"name": n, "description": f"Suijin tool: {n}", "icon": _facade._tool_icon(n)} for n in list_route_tools()]
    return {"tools": tools}

__all__ = ['_workflow', 'workflow_definitions', 'workflow_tool_catalog']
