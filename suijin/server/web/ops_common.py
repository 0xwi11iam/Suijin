"""ops_common — ONE home for the helpers both web APIs shared as twins.

Field 2026-12-06 (review, rule 4 of LOCAL-AGENT-RULES): ops_api and
data_stores each carried their own `_cfg`/`_rt`/`ENGAGEMENT_SKIP`/`_jobs`
and their own mesh-chat parsing — "one opinion per mechanism" says these
exist once. When one copy gets fixed, both are.
"""

from __future__ import annotations

import contextlib
import re
from pathlib import Path

SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,159}$")
ENGAGEMENT_SKIP = {"home", "tmp"}  # the agent's userland and scratch: big, and it can hold secrets
#: ONE liveness opinion (rule 4; the drift was 30s in console_api vs 90 in
#: ops_api/data_stores — the same agent flipped between live and dead by page)
LIVE_HEARTBEAT_S = 90


def cfg() -> Path:
    from suijin.server.platform.lib.workspace import WORKSPACE_DIR

    return Path(WORKSPACE_DIR)


def rt() -> Path:
    base = cfg()
    return base.parent if base.name == "config" else base


def parse_mesh_chat(payload) -> dict:
    """The mesh chat envelope both APIs render: {'text': …} or {'chat': …}."""
    text = ""
    try:
        if isinstance(payload, dict):
            text = str(payload.get("text") or payload.get("chat") or "")
    except Exception:  # noqa: BLE001 — a malformed envelope is not a 500
        text = ""
    return {"text": text}


def jobs() -> list[dict]:
    """Background jobs started in THIS process (the registry is in-memory per
    process) — the one version of what both APIs used to parse separately."""
    with contextlib.suppress(Exception):
        from suijin.server.tools.lib import job_registry

        rows = [{k: v for k, v in job.items() if not str(k).startswith("_")} for job in job_registry.list_jobs()]
        rows.sort(key=lambda r: r.get("started_at") or 0, reverse=True)
        return rows
    return []


def gc_chat_rows(file: Path, max_lines: int = 400) -> list[dict]:
    """The mesh group chat, newest first: `ts|src|eng|…|msg` lines."""
    rows: list[dict] = []
    if not file.is_file():
        return rows
    with contextlib.suppress(OSError):
        for line in file.read_text(errors="replace").splitlines()[-max_lines:]:
            parts = line.split("|")
            if len(parts) >= 3:
                rows.append(
                    {"ts": parts[0], "src": parts[1], "engagement": parts[2], "message": "|".join(parts[3:])[:400]}
                )
    rows.reverse()
    return rows
