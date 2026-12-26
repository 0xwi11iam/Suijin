"""Engagement metadata + index helper: writes engagement.json on boot, keeps
the engagement index rebuilt, and records the target. The swarm.db agent
rows and roster status flips that used to live here were archived with the
swarm subsystem (2026-12-26), so agent registration/heartbeat are no-ops."""

from __future__ import annotations

import contextlib
from datetime import datetime, timezone
from pathlib import Path


def boot(eng_dir: Path, objective: str) -> str:
    """Write the engagement metadata the sidebar reads, register the live
    agent row the GUI's liveness list reads, rebuild the index. Returns the
    agent id (empty string when registration was impossible — callers treat
    that as "parity off", never as an error)."""
    _write_metadata(eng_dir, objective)
    agent_id = _register_agent(eng_dir, objective)
    rebuild_index()
    return agent_id


def heartbeat(agent_id: str) -> None:
    """No-op: swarm agent rows were archived with the swarm subsystem."""
    del agent_id


def stop(agent_id: str) -> None:
    """No swarm agent row to stop; refresh the index so the ended run is current."""
    del agent_id
    rebuild_index()


def _write_metadata(eng_dir: Path, objective: str) -> None:
    with contextlib.suppress(Exception):
        import json

        (Path(eng_dir) / "engagement.json").write_text(
            json.dumps(
                {
                    "name": str(objective)[:120],
                    "description": "Red team engagement — one agent, one target, deep.",
                    "target": "",
                    "permissions": "",
                    "mode": "",
                    "createdAt": datetime.now(timezone.utc).isoformat(),
                    "revision": 1,
                    "structured": False,
                    "source": "tui-redteam",
                },
                indent=2,
            )
        )


def _register_agent(eng_dir: Path, objective: str) -> str:
    """No agent row: the swarm coordinator/db was archived."""
    del eng_dir, objective
    return ""


def set_target(target: str, eng_dir: Path | None = None) -> None:
    """Record the engagement's target in engagement.json (the GUI matches
    findings by this field — swarm.db keys findings by target string) and
    refresh the index. The TUI's homing moment is the operator settling
    scope at boot; the chat path fills the same field from its own flow.
    eng_dir defaults to the process's current engagement (the redteamer's
    case)."""
    if not str(target or "").strip():
        return
    with contextlib.suppress(Exception):
        import json

        from suijin.server.platform.lib.workspace import engagement_dir

        folder = Path(eng_dir) if eng_dir is not None else Path(engagement_dir())
        path = folder / "engagement.json"
        meta: dict = {}
        with contextlib.suppress(Exception):
            meta = json.loads(path.read_text())
        if not isinstance(meta, dict):
            meta = {}
        meta["target"] = str(target)[:200]
        path.write_text(json.dumps(meta, indent=2))
    rebuild_index()


def rebuild_index(root: str | None = None) -> None:
    with contextlib.suppress(Exception):
        from suijin.server.platform.lib.engagement_index import rebuild

        rebuild(Path(root) if root else None)
