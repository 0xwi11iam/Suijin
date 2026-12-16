"""The operations API: Suijin's own logic, readable and controllable from the console.

Everything the terminal control hub can show or do, over HTTP:

* ``GET  /api/ops/overview``                     the whole board in one call (polled)
* ``GET  /api/ops/engagements[/{id}[/events|/file]]``  every engagement and what it holds
* ``POST /api/ops/intents`` · ``DELETE /api/ops/intents/{id}``   the work queue
* ``POST /api/ops/agents/{id}/{action}``         pause · resume · stop · steer
* ``POST /api/ops/swarm/{action}``               the same, for a swarm or the whole fleet
* ``POST /api/ops/coordinator/start`` · ``/api/ops/swarm/stop-all``
* ``/api/ops/boxes/…``                           sandboxes, the warm pile, the template image

Reading never blocks on docker (box state comes from a background cache), and every section of
the overview is gathered on its own, so one failing source is reported instead of taking the
board down. Control uses the same bus topics the terminal publishes on; nothing here kills a
process directly except the documented "stop everything", which is ``swarm stop``.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse

from suijin.server.swarm import lifecycle
from suijin.server.web import box_status, ops_common
from suijin.server.web.console_api import _clean_finding_title
from suijin.server.web.data_hub import redact

router = APIRouter(prefix="/api/ops", tags=["ops"])

SAFE_ID = ops_common.SAFE_ID
ENGAGEMENT_SKIP = ops_common.ENGAGEMENT_SKIP  # ONE home (rule 4): defined in ops_common
AGENT_ACTIONS = ("pause", "resume", "stop", "steer")
SWARM_ACTIONS = ("pause", "resume", "stop", "steer")
STEER_CAP = 500


# ── where things are ───────────────────────────────────────────────────────────────────────


def _cfg() -> Path:
    # ONE HOME (field 2026-12-06, rule 4): the twins of these helpers live in
    # ops_common — this wrapper keeps the module's call sites unchanged.
    return ops_common.cfg()


def _rt() -> Path:
    return ops_common.rt()


def _db() -> sqlite3.Connection | None:
    path = _rt() / "swarm" / "swarm.db"
    if not path.is_file():
        return None
    conn = sqlite3.connect(str(path), timeout=2)
    conn.row_factory = sqlite3.Row
    return conn


def _tail(path: Path, lines: int = 40) -> list[str]:
    """Last `lines` of a log WITHOUT loading the whole file (field
    2026-12-06, review): coordinator/mesh logs are unbounded, and this
    runs on every overview poll. Read a window from the end, split, keep
    the tail; a window shorter than the ask (few newlines) falls back to
    the full read so short files never truncate."""
    if not path.is_file():
        return []
    with contextlib.suppress(OSError):
        size = path.stat().st_size
        window = min(size, max(lines * 200, 16_384))
        with path.open("rb") as fh:
            fh.seek(size - window)
            chunk = fh.read().decode("utf-8", errors="replace")
        result = chunk.splitlines()[-lines:]
        if len(result) >= lines or window >= size:
            return result
        # window had fewer lines than asked — rare; pay the full read
        return path.read_text(errors="replace").splitlines()[-lines:]
    return []


# ── events stats: one parse per file VERSION, not per request ──────────
# (field 2026-12-06, review: engagement_detail re-read the whole unbounded
# journal on every page view to count lines/kinds/agents. Keyed by mtime+size,
# so the numbers only recompute when the journal actually changed.)
_EVENTS_STATS_CACHE: dict[str, tuple[tuple, dict]] = {}
_EVENTS_STATS_LOCK = threading.Lock()
_EVENTS_STATS_CAP = 64


def _events_stats(events: Path) -> dict:
    try:
        stamp = (events.stat().st_mtime_ns, events.stat().st_size)
    except OSError:
        return {"kinds": {}, "lines": 0, "agents": {}}
    key = str(events)
    with _EVENTS_STATS_LOCK:
        cached = _EVENTS_STATS_CACHE.get(key)
        if cached and cached[0] == stamp:
            return cached[1]
    kinds: dict[str, int] = {}
    lines = 0
    agents: dict[str, int] = {}
    with contextlib.suppress(OSError):
        for line in events.read_text(errors="replace").splitlines():
            lines += 1
            with contextlib.suppress(ValueError):
                record = json.loads(line)
                kind = str(record.get("kind") or "?")
                kinds[kind] = kinds.get(kind, 0) + 1
                agent = str(record.get("agent") or "")
                if agent:
                    agents[agent] = agents.get(agent, 0) + 1
    stats = {"kinds": kinds, "lines": lines, "agents": agents}
    with _EVENTS_STATS_LOCK:
        if len(_EVENTS_STATS_CACHE) >= _EVENTS_STATS_CAP:
            _EVENTS_STATS_CACHE.pop(next(iter(_EVENTS_STATS_CACHE)))
        _EVENTS_STATS_CACHE[key] = (stamp, stats)
    return stats


def _bus() -> tuple[str, int] | None:
    with contextlib.suppress(Exception):
        from suijin.server.mesh.bus import discover_bus

        return discover_bus(verify=True)
    return None


def _publish(topic: str, payload: dict) -> bool:
    from suijin.server.web import console_api

    return bool(console_api._publish(topic, payload))


# ── reading ─────────────────────────────────────────────────────────────────────────────────


def _agents() -> list[dict]:
    """Every row of the agents table, with what the console derives from it."""
    conn = _db()
    if conn is None:
        return []
    now = time.time()
    try:
        rows = [dict(row) for row in conn.execute("SELECT * FROM agents ORDER BY last_heartbeat DESC").fetchall()]
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    for row in rows:
        beat = float(row.get("last_heartbeat") or 0)
        row["hb_age"] = round(now - beat, 1) if beat else None
        row["alive"] = bool(beat and now - beat <= 30)
        row["boxed"] = "-sbx" in str(row.get("id") or "")
        row["lane"] = str(row.get("current_intent") or "idle")
        row["tier"] = next(
            (name for name in ("m1-leader", "m2-sup", "m3-worker") if str(row.get("id") or "").startswith(name)), ""
        )
    return redact(rows)


def _intents(limit: int = 200) -> list[dict]:
    conn = _db()
    if conn is None:
        return []
    now = time.time()
    try:
        rows = [
            dict(row)
            for row in conn.execute("SELECT * FROM intents ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        ]
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    for row in rows:
        created = float(row.get("created_at") or 0)
        row["age_s"] = round(now - created) if created else None
        row["held_s"] = round(now - float(row.get("claimed_at") or 0)) if row.get("claimed_at") else None
    return redact(rows)


def _counts(agents: list[dict], intents: list[dict]) -> dict:
    out = {
        "agents": len(agents),
        "alive": sum(1 for a in agents if a["alive"]),
        "boxed": sum(1 for a in agents if a["boxed"]),
        "paused": sum(1 for a in agents if a.get("status") == "paused"),
        "intents": len(intents),
        "open": 0,
        "running": 0,
        "blocked": 0,
        "done": 0,
    }
    for intent in intents:
        state = str(intent.get("state") or "open")
        out[state] = out.get(state, 0) + 1
    return out


def _findings_summary() -> dict:
    conn = _db()
    out = {"total": 0, "confirmed": 0, "by_severity": {}, "latest": []}
    if conn is None:
        return out
    try:
        rows = conn.execute(
            "SELECT severity, status, title, created_at FROM findings ORDER BY created_at DESC"
        ).fetchall()
    except sqlite3.Error:
        return out
    finally:
        conn.close()
    out["total"] = len(rows)
    for row in rows:
        severity = str(row["severity"] or "info")
        out["by_severity"][severity] = out["by_severity"].get(severity, 0) + 1
        if row["status"] == "confirmed":
            out["confirmed"] += 1
    out["latest"] = [
        {"severity": r["severity"], "status": r["status"], "title": _clean_finding_title(str(r["title"] or ""))[0]}
        for r in rows[:5]
    ]
    return out


def _coordinator(bus: tuple[str, int] | None) -> dict:
    log = _rt() / "logs" / "swarm-coordinator.log"
    return {
        "running": bool(bus),
        "bus": f"{bus[0]}:{bus[1]}" if bus else "",
        "log": _tail(log, 30),
        "log_updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(log.stat().st_mtime)) if log.is_file() else "",
    }


def _fleet() -> dict:
    cfg: dict = {}
    with contextlib.suppress(Exception):
        from suijin.server.platform.lib.config_loader import load_config

        loaded = load_config()
        cfg = loaded if isinstance(loaded, dict) else {}
    intents = _intents()
    busy = any(str(i.get("state")) in ("open", "running") for i in intents)
    enabled = cfg.get("swarm_autopilot", True) not in (False, 0, "false", "off")
    routing = dict(cfg.get("model_routing") or {})
    m1, m2, m3 = (str(cfg.get(k) or "") for k in ("model_1", "model_2", "model_3"))
    return {
        "pause_flag": (_rt() / "mesh" / "pause-swarm").exists(),
        "autopilot": {
            "enabled": enabled,
            "blocked": busy,
            "note": "an open or running intent anywhere holds it" if busy else "",
        },
        "turn_cap": cfg.get("swarm_turn_cap", 0),
        "pool_target": cfg.get("sandbox_pool_size", (cfg.get("sandbox") or {}).get("pool_size", 0)),
        "models": {
            "leader": m1,
            "supervisor": m2 or m1,
            "worker": m3 or m2 or m1,
            "planner": routing.get("planner") or "",
            "worker_route": routing.get("worker") or "",
        },
        "operator_mode": cfg.get("operator_mode", "basic"),
    }


def _mesh() -> dict:
    out: dict = {"peers": [], "chat": []}
    with contextlib.suppress(Exception):
        from suijin.server.agent.lib import mesh

        out["peers"] = [dict(p) for p in mesh.peers() if isinstance(p, dict)]
    out["chat"] = ops_common.gc_chat_rows(_rt() / "mesh" / "gc.log", max_lines=50)
    return redact(out)


def _jobs() -> list[dict]:
    return redact(ops_common.jobs())


def _daemons() -> list[dict]:
    with contextlib.suppress(Exception):
        from suijin.server.ops.lib import daemon

        return redact([dict(r) for r in (daemon._records() or []) if isinstance(r, dict)])
    return []


def _browser_daemon() -> dict:
    out: dict = {"running": False, "port": None}
    with contextlib.suppress(Exception):
        from suijin.server import browser_daemon

        port = browser_daemon.read_port()
        out["port"] = port
        out["running"] = bool(port and browser_daemon._alive(port))
    return out


def _system() -> dict:
    """The latest background sample (see data_stores._system_stats): never a blocking read."""
    from suijin.server.web import data_stores

    return (data_stores._system_stats() or [{}])[0]


def _members(value) -> list[dict]:
    """The registry keeps a team as ``{role: [agent ids]}``; a plain list of ids has no roles."""
    rows: list[dict] = []
    items = value.items() if isinstance(value, dict) else [("", value)] if isinstance(value, list) else []
    for role, members in items:
        for member in members if isinstance(members, list) else [members]:
            if member:
                rows.append({"role": str(role), "id": str(member)})
    return rows


def _structured() -> list[dict]:
    """Leader / supervisor / worker teams, one registry file per engagement."""
    rows = []
    for file in sorted((_rt() / "swarm").glob("structured-*.json")) if (_rt() / "swarm").is_dir() else []:
        with contextlib.suppress(OSError, ValueError):
            tree = json.loads(file.read_text(errors="replace"))
            if isinstance(tree, dict):
                rows.append(
                    {
                        "slug": str(tree.get("slug") or file.name),
                        "file": file.name,
                        "leader": str(tree.get("leader") or ""),
                        "supervisors": _members(tree.get("supervisors")),
                        "workers": _members(tree.get("workers")),
                        "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(file.stat().st_mtime)),
                    }
                )
    return rows


def _sessions() -> list[dict]:
    with contextlib.suppress(Exception):
        from suijin.server.web import console_api

        return redact(console_api.sessions_list().get("sessions") or [])
    return []


def overview() -> dict:
    """The whole board. Each section is gathered on its own; one that fails is named in ``errors``."""
    errors: dict[str, str] = {}
    board: dict = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

    def section(name: str, build) -> None:
        try:
            board[name] = build()
        except Exception as error:  # noqa: BLE001 — report, never fail the board
            errors[name] = f"{type(error).__name__}: {str(error)[:160]}"

    bus = _bus()
    section("coordinator", lambda: _coordinator(bus))
    section("agents", _agents)
    section("intents", _intents)
    section("fleet", _fleet)
    section("findings", _findings_summary)
    section("mesh", _mesh)
    section("jobs", _jobs)
    section("daemons", _daemons)
    section("browser", _browser_daemon)
    section("system", _system)
    section("sessions", _sessions)
    section("structured", _structured)
    section("boxes", box_status.snapshot)
    section("image_build", box_status.image_build_state)
    board["counts"] = _counts(board.get("agents") or [], board.get("intents") or [])
    alive = {str(agent.get("id")): bool(agent.get("alive")) for agent in board.get("agents") or []}
    for team in board.get("structured") or []:
        ids = [
            team["leader"],
            *(member["id"] for member in team["supervisors"]),
            *(member["id"] for member in team["workers"]),
        ]
        team["live"] = sum(1 for member in ids if alive.get(member))
    board["errors"] = errors
    return board


@router.get("/overview")
def ops_overview() -> dict:
    return overview()


@router.get("/system-stats")
def ops_system_stats() -> dict:
    """RAM / Disk / CPU for the Create Swarm preview, one sample per call.

    Reads the LATEST background sample (data_stores._system_stats via _system) —
    the same one the overview's system section shows; nothing here samples twice
    or spawns a thread of its own. A field the sampler could not read is null,
    never a guess."""
    sample = _system()
    gb = 1024**3
    return {
        "ram": {
            "used_mb": round(float(sample.get("mem_used_gb") or 0) * gb / 1024**2),
            "total_mb": round(float(sample.get("mem_total_gb") or 0) * gb / 1024**2),
        },
        "disk": {
            "read_bps": round(float(sample.get("disk_read_mbs") or 0) * 1e6),
            "write_bps": round(float(sample.get("disk_write_mbs") or 0) * 1e6),
        },
        "cpu": {"percent": sample.get("cpu_percent")},
        "sampled_age_s": sample.get("sampled_age_s"),
    }


# ── engagements ─────────────────────────────────────────────────────────────────────────────


def _engagement_ids() -> list[str]:
    ids = set()
    root = _rt() / "engagements"
    if root.is_dir():
        ids.update(f.name for f in root.iterdir() if f.is_dir() and not f.name.startswith("."))
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry

        ids.update(str(row.get("id")) for row in registry.list_swarms() if row.get("id"))
    return sorted(ids, reverse=True)


def _valid_engagement(engagement_id: str) -> Path | None:
    if not SAFE_ID.match(engagement_id or "") or engagement_id not in _engagement_ids():
        return None
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry

        found = registry.find_folder(engagement_id, legacy_root=_rt() / "engagements")
        if found is not None:
            return found
    return _rt() / "engagements" / engagement_id


def _listing(folder: Path) -> list[dict]:
    rows = []
    if folder.is_dir():
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or ENGAGEMENT_SKIP & set(path.relative_to(folder).parts[:-1]):
                continue
            stat = path.stat()
            rows.append(
                {
                    "path": str(path.relative_to(folder)),
                    "bytes": stat.st_size,
                    "modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stat.st_mtime)),
                }
            )
    return rows


def engagement_detail(engagement_id: str) -> dict | JSONResponse:
    folder = _valid_engagement(engagement_id)
    if folder is None:
        return JSONResponse({"error": "no such engagement"}, status_code=404)
    meta: dict = {}
    if (folder / "engagement.json").is_file():
        with contextlib.suppress(OSError, ValueError):
            meta = json.loads((folder / "engagement.json").read_text())
    events = folder / "events.jsonl"
    kinds: dict[str, int] = {}
    lines = 0
    agents: dict[str, int] = {}
    if events.is_file():
        stats = _events_stats(events)
        kinds, lines, agents = stats["kinds"], stats["lines"], stats["agents"]
    audit: dict = {}
    for path in sorted((folder / "audit_trails").glob("*.json")) if (folder / "audit_trails").is_dir() else []:
        with contextlib.suppress(OSError, ValueError):
            trail = json.loads(path.read_text())
            audit[str(path.name)] = {
                key: trail.get(key)
                for key in ("started", "ended", "total_actions", "successful_actions", "failed_actions", "cost_usd")
            }
    catalog = folder / "exploits" / "catalog.json"
    exploits: list[dict] = []
    if catalog.is_file():
        with contextlib.suppress(OSError, ValueError):
            for exp_id, entry in ((json.loads(catalog.read_text()) or {}).get("entries") or {}).items():
                attempts = entry.get("attempts") or []
                exploits.append(
                    {
                        "id": exp_id,
                        "title": entry.get("title"),
                        "class": entry.get("class"),
                        "severity": entry.get("severity"),
                        "cvss": entry.get("cvss"),
                        "status": entry.get("status"),
                        "attempts": len(attempts),
                        "last_verdict": attempts[-1].get("verdict")
                        if attempts and isinstance(attempts[-1], dict)
                        else "",
                    }
                )
    findings: list[dict] = []
    conn = _db()
    if conn is not None:
        try:
            findings = redact(
                [
                    dict(r)
                    for r in conn.execute(
                        "SELECT id, title, severity, status, created_at FROM findings WHERE engagement = ? ORDER BY created_at DESC",
                        (engagement_id,),
                    ).fetchall()
                ]
            )
            for row in findings:  # old rows carry the cataloguer's frontmatter; the Findings page strips it too
                row["title"], row["exp_id"], _band, row["cvss"] = _clean_finding_title(str(row.get("title") or ""))
        except sqlite3.Error:
            findings = []
        finally:
            conn.close()
    state = folder / "state"
    # paused/status for the workspace header (2026-11-29 beta: the pause buttons
    # showed both states at once because the page had nothing to read)
    status = ""
    with contextlib.suppress(Exception):
        conn2 = _db()
        if conn2 is not None:
            try:
                row = conn2.execute(
                    "SELECT status FROM agents WHERE swarm = ? ORDER BY rowid DESC LIMIT 1", (engagement_id,)
                ).fetchone()
                status = str(row[0]) if row else ""
            finally:
                conn2.close()  # was happy-path-only: a failed SELECT leaked the connection
    paused = status == "paused"
    return {
        "id": engagement_id,
        "meta": redact(meta),
        "kind": str(meta.get("kind") or ("legacy" if not meta else "engagement")),
        "paused": paused,
        "status": status or ("working" if agents else ""),
        "events": {
            "lines": lines,
            "kinds": dict(sorted(kinds.items(), key=lambda kv: -kv[1])),
            "agents": dict(sorted(agents.items(), key=lambda kv: -kv[1])),
        },
        "inbox": _listing(folder / "inbox"),
        "reports": _listing(folder / "reports"),
        "notes": _listing(folder / ".notes"),
        "exploits": exploits,
        "exploit_files": _listing(folder / "exploits"),
        "state": _listing(state),
        "audit": audit,
        "findings": findings,
        "files": _listing(folder)[:400],
    }


@router.get("/engagements")
def ops_engagements() -> dict:
    from suijin.server.web import data_stores

    rows = data_stores._engagement_rows()
    live: dict[str, int] = {}
    for agent in _agents():
        if agent["alive"]:
            live[str(agent.get("swarm") or "")] = live.get(str(agent.get("swarm") or ""), 0) + 1
    for row in rows:
        row["live_agents"] = live.get(row["id"], 0)
    return {"engagements": redact(rows)}


@router.get("/engagements/{engagement_id}")
def ops_engagement(engagement_id: str):
    return engagement_detail(engagement_id)


@router.get("/engagements/{engagement_id}/events")
def ops_engagement_events(
    engagement_id: str, kind: str | None = None, offset: int = 0, limit: int = 100, q: str | None = None
):
    from suijin.server.web import data_hub

    if _valid_engagement(engagement_id) is None:
        return JSONResponse({"error": "no such engagement"}, status_code=404)
    result = data_hub.read(f"engagement.{engagement_id}.events", offset=offset, limit=limit, query=q, kind=kind)
    result["kinds"] = data_hub.kinds(f"engagement.{engagement_id}.events")
    return result


@router.get("/engagements/{engagement_id}/file")
def ops_engagement_file(engagement_id: str, name: str = ""):
    from suijin.server.web import data_hub

    if _valid_engagement(engagement_id) is None or not name:
        return JSONResponse({"error": "no such file"}, status_code=404)
    result = data_hub.read(f"engagement.{engagement_id}.files", name=name, limit=1)
    if result["rows"] and "error" in result["rows"][0]:
        return JSONResponse({"error": "no such file"}, status_code=404)
    return result


@router.get("/agents/{agent_id}/log")
def ops_agent_log(agent_id: str, lines: int = 200):
    if not SAFE_ID.match(agent_id or ""):
        return JSONResponse({"error": "bad agent id"}, status_code=400)
    path = Path(tempfile.gettempdir()) / f"suijin-agent-{agent_id}.log"
    if not path.is_file():
        return {"agent": agent_id, "lines": [], "note": "no log file for this agent"}
    return {
        "agent": agent_id,
        "path": f"<temp>/suijin-agent-{agent_id}.log",
        "lines": _tail(path, max(1, min(lines, 1000))),
    }


# ── control ─────────────────────────────────────────────────────────────────────────────────


@router.post("/intents")
def ops_add_intent(body: dict | None = None):
    """Queue work for a swarm — the terminal's ``swarm intent``: appended, never replaced, with the
    same prior-work gate, and broadcast so an idle agent picks it up at once."""
    body = body or {}
    text = str(body.get("text") or "").strip()
    swarm = str(body.get("swarm") or "default").strip() or "default"
    force = bool(body.get("force"))
    if not text:
        return JSONResponse({"error": "intent text required"}, status_code=400)
    if len(text) > 4000:
        return JSONResponse({"error": "intent text is over 4000 characters"}, status_code=400)
    note = ""
    with contextlib.suppress(Exception):
        from suijin.server.swarm.prior_work import gate_intent

        allowed, note = gate_intent(text, swarm, force=force)
        if not allowed:
            return JSONResponse({"error": str(note), "gate": str(note)}, status_code=409)
    from suijin.server.swarm import lifecycle

    intent_id, open_count = lifecycle._add_intent(text, swarm)
    _publish(f"/engagement/{swarm}/work", {"event": "new_intent", "text": text[:400], "swarm": swarm})
    return {"ok": True, "id": intent_id, "open": open_count, "gate": str(note) if note else ""}


@router.delete("/intents/{intent_id}")
def ops_drop_intent(intent_id: str):
    """Remove an intent nobody has picked up yet. A claimed one is refused: it is being worked."""
    if not SAFE_ID.match(intent_id or ""):
        return JSONResponse({"error": "bad intent id"}, status_code=400)
    conn = _db()
    if conn is None:
        return JSONResponse({"error": "no swarm database yet"}, status_code=404)
    try:
        cur = conn.execute("DELETE FROM intents WHERE id = ? AND state = 'open' AND agent_id IS NULL", (intent_id,))
        conn.commit()
        removed = max(0, cur.rowcount or 0)
    except sqlite3.Error as error:
        return JSONResponse({"error": str(error)[:160]}, status_code=500)
    finally:
        conn.close()
    if not removed:
        return JSONResponse({"error": "that intent is already claimed or finished"}, status_code=409)
    return {"ok": True, "removed": removed}


def _set_status(swarm: str | None, agent: str | None, status: str) -> str:
    """Mirror the terminal's pause/resume in the roster, the way the chat routes do.

    Returns "" on success or a short human reason the mirror did not land. The
    roster row is what the operator's page reads back, so a silent failure here
    shows a paused swarm as running (or the reverse) with nothing said."""
    conn = _db()
    if conn is None:
        return "no swarm database yet"
    try:
        if agent:
            conn.execute("UPDATE agents SET status = ? WHERE id = ?", (status, agent))
        else:
            conn.execute("UPDATE agents SET status = ? WHERE swarm = ?", (status, swarm or "default"))
        conn.commit()
        return ""
    except sqlite3.Error as e:
        return f"roster status not updated: {e}"
    finally:
        conn.close()


@router.post("/agents/{agent_id}/mission")
def ops_agent_mission(agent_id: str, body: dict | None = None):
    body = body or {}
    mission = str(body.get("mission") or "").strip()[:STEER_CAP]
    if not SAFE_ID.match(agent_id or ""):
        return JSONResponse({"error": "bad agent id"}, status_code=400)
    if not mission:
        return JSONResponse({"error": "a mission is required"}, status_code=400)
    sent = _publish("/cmd/mission", {"mission": mission, "agent": agent_id})
    return {
        "ok": sent,
        "agent": agent_id,
        "mission": mission,
        "note": "the mission is replaced at its next step"
        if sent
        else "the mesh bus did not accept the command — is the coordinator running?",
    }


@router.post("/agents/{agent_id}/{action}")
def ops_agent_action(agent_id: str, action: str, body: dict | None = None):
    body = body or {}
    if action not in AGENT_ACTIONS:
        return JSONResponse({"error": f"unknown action {action!r}", "actions": list(AGENT_ACTIONS)}, status_code=400)
    if not SAFE_ID.match(agent_id or ""):
        return JSONResponse({"error": "bad agent id"}, status_code=400)
    message = str(body.get("message") or "").strip()[:STEER_CAP]
    mirror_error = ""
    if action == "pause":
        sent = _publish("/cmd/pause", {"agent": agent_id})
        mirror_error = _set_status(None, agent_id, "paused")
    elif action == "resume":
        sent = _publish("/cmd/resume", {"agent": agent_id})
        mirror_error = _set_status(None, agent_id, "active")
    elif action == "stop":
        sent = _publish("/agent/" + agent_id + "/kill", {}) or _publish("/cmd/stop", {"agent": agent_id})
    else:
        if not message:
            return JSONResponse({"error": "a message is required to steer"}, status_code=400)
        sent = _publish(f"/agent/{agent_id}/steer", {"message": message})
    return {
        "ok": sent,
        "agent": agent_id,
        "action": action,
        "note": "" if sent else "the mesh bus did not accept the command — is the coordinator running?",
        **({"mirror_error": mirror_error} if mirror_error else {}),
    }


# Literal routes are declared BEFORE the parameterised /swarm/{action} and /agents/{id}/{action}:
# a path parameter declared first swallows every literal under it.
@router.post("/swarm/mission")
def ops_swarm_mission(body: dict | None = None):
    """Replace the standing mission of a swarm (or of every agent when no swarm is given)."""
    body = body or {}
    mission = str(body.get("mission") or "").strip()[:STEER_CAP]
    swarm = str(body.get("swarm") or "").strip() or None
    if swarm and not SAFE_ID.match(swarm):
        return JSONResponse({"error": "bad swarm name"}, status_code=400)
    if not mission:
        return JSONResponse({"error": "a mission is required"}, status_code=400)
    sent = _publish("/cmd/mission", {"mission": mission, **({"swarm": swarm} if swarm else {})})
    return {
        "ok": sent,
        "mission": mission,
        "swarm": swarm,
        "note": "the mission is replaced at each agent's next step"
        if sent
        else "the mesh bus did not accept the command — is the coordinator running?",
    }


def _spawn_agents(swarm: str, mission: str, host: int, boxed: int, mode: str = "", permissions: str = "", agent_kind: str = "swarm", brain: dict | None = None):
    """The spawn core (terminal ``swarm spawn`` and the swarm launcher share one path —
    the operator rule: never a second path). Returns (spawned, error) where error is a
    (payload, status) pair to answer with, or None."""
    addr = _bus()
    if not addr:
        return None, ({"error": "the coordinator is not running — start it first"}, 409)
    fits, why = lifecycle.spawn_capacity_check(host, boxed)
    if not fits:
        return None, ({"error": "not enough free memory for that many agents", "detail": why}, 409)
    spawned: dict[str, list] = {"host": [], "boxed": []}
    # the swarm left "defining" forever once agents actually spawned (2026-11-30)
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _registry

        if _registry.load(swarm):
            _registry.set_status(swarm, "running")
    for _ in range(host):
        brain_m = str((brain or {}).get("model") or "").strip()
        identity, pid = lifecycle._spawn_agent(
            addr[1], mission=mission, swarm=swarm, model=brain_m,
            mode=mode, permissions=permissions, agent_kind=agent_kind, role="host")
        spawned["host"].append({"id": identity, "pid": pid})
    if boxed:
        from suijin.server.box import hypervisor as hyp

        if not box_status._engine_socket():
            return spawned, (
                {
                    "error": "no container engine is running — boxed agents need OrbStack or Docker. Start it, then try again.",
                    "spawned": spawned,
                },
                409,
            )
        if not hyp.image_exists():
            return spawned, (
                {"error": "the sandbox image is not built — build it under Boxes first", "spawned": spawned},
                409,
            )
        box_addr = hyp.coordinator_addr_for_boxes(addr[1])
        # ONE BOX PER SWARM (operator 2026-12-16): every boxed agent of a swarm
        # spawns on a single box called swarm-box, created silently - the frontend
        # looks the same, no pane for it, it is a backend feature. The box's own
        # folder is the agents' isolated workspace; the swarm db is shared through
        # the bus like always.
        from suijin.server.box import box_registry as _box_reg

        # the box row is durable even when its container cannot start: record it,
        # try to run it, and never let a box hiccup fail the whole spawn
        swarm_box = next((row for row in _box_reg.listing() if row.get("name") == "swarm-box"), None) \
            or _box_reg.create("swarm-box")
        with contextlib.suppress(Exception):
            if swarm_box.get("state") != "running":
                swarm_box = _box_reg.start(str(swarm_box["id"]))
            _box_reg.touch_box(str(swarm_box["id"]))
        _box_id = str(swarm_box["id"])
        for _ in range(boxed):
            # BOXED AGENTS CLAIM THEIR FOLDER IDENTITY TOO (operator 2026-12-06:
            # agent-NNNN-box, not a random -sbx hex) — same registry claim as host
            # agents; the random identity is the fallback for non-registry spawns.
            identity: str | None = None
            with contextlib.suppress(Exception):
                from suijin.server.swarm import registry as _reg

                if _reg.load(swarm):
                    identity = _reg.claim_agent_folder(swarm, "box")
            if not identity:
                identity = f"agent-{int(time.time()) % 10000}-{os.urandom(2).hex()}-sbx"
            # every boxed agent of this swarm lands on the swarm's one box
            name = hyp.spawn_sandbox_agent(box_addr, identity, swarm, mission=mission, box_id=_box_id)
            if name:
                spawned["boxed"].append({"id": identity, "box": name})
    box_status.snapshot()  # refreshes in the background; never waits on docker
    # AGENTS EXIST → THE SWARM IS RUNNING (operator 2026-11-30: it sat "defining"
    # forever after a page-spawn; define-only stays defining, launch flips it)
    if spawned["host"] or spawned["boxed"]:
        with contextlib.suppress(Exception):
            from suijin.server.swarm import registry as _registry

            if _registry.load(swarm):
                _registry.set_status(swarm, "running")
    return spawned, None


@router.post("/swarm/spawn")
def ops_swarm_spawn(body: dict | None = None):
    """Start agents in a swarm — the terminal's ``swarm spawn``: host agents as real processes
    (what hunts use), boxed agents in sandboxes. Boxed agents need an engine that is ALREADY
    running; this never starts one."""
    body = body or {}
    swarm = str(body.get("swarm") or "default").strip() or "default"
    mission = str(body.get("mission") or "").strip()[:STEER_CAP]
    if not SAFE_ID.match(swarm):
        return JSONResponse({"error": "bad swarm name"}, status_code=400)
    try:
        host = max(0, min(8, int(body.get("host") or 0)))
        boxed = max(0, min(16, int(body.get("boxed") or 0)))
    except (TypeError, ValueError):
        return JSONResponse({"error": "host and boxed must be numbers"}, status_code=400)
    if not host and not boxed:
        return JSONResponse({"error": "ask for at least one agent"}, status_code=400)
    spawned, error = _spawn_agents(swarm, mission, host, boxed)
    if error:
        return JSONResponse(error[0], status_code=error[1])
    return {
        "ok": True,
        "spawned": spawned,
        "note": f"{len(spawned['host'])} host and {len(spawned['boxed'])} boxed agent(s) started in {swarm}",
    }


# ── swarms as things (the registry, S0/S1 of the 2026-11-28 plan) ───────────────────────────


@router.get("/swarms")
def ops_swarms_list():
    """Every swarm — the new Targets layout plus the legacy engagement archive as one list."""
    from suijin.server.swarm import registry
    from suijin.server.web.console_api import _brand_label

    rows = []
    for row in registry.list_swarms():
        row["target_label"] = _brand_label(str(row.get("target") or ""))
        # SWARMS ARE FOLDERS: the folder's population rides the row — the sidebar
        # lists each agent id inside its swarm folder (2026-11-30).
        with contextlib.suppress(Exception):
            folder = registry.find_folder(str(row.get("id") or ""))
            agents_dir = folder / "agents" if folder else None
            row["agentsInFolder"] = sorted(
                d.name for d in agents_dir.iterdir() if d.is_dir()
            ) if agents_dir and agents_dir.exists() else []
            row["leaderChat"] = f"leader-{row.get('id')}"
        rows.append(row)
    return {"swarms": rows}


@router.get("/swarms/{swarm_id}")
def ops_swarm_get(swarm_id: str):
    from suijin.server.swarm import registry

    data = registry.load(swarm_id)
    if data is None:
        return JSONResponse({"error": "no such swarm"}, status_code=404)
    conn = _db()
    agents, intents = [], []
    if conn is not None:
        try:
            agents = [
                {
                    "id": r[0],
                    "status": r[1],
                    "intent": r[2],
                    "heartbeat_age_s": round(max(0.0, time.time() - (r[3] or 0))),
                }
                for r in conn.execute(
                    "SELECT id, status, current_intent, last_heartbeat FROM agents WHERE swarm = ? ORDER BY id",
                    (swarm_id,),
                ).fetchall()
            ]
            intents = [
                {"id": r[0], "text": r[1], "state": r[2]}
                for r in conn.execute(
                    "SELECT id, text, state FROM intents WHERE swarm = ? AND state IN ('open', 'running') ORDER BY created_at LIMIT 50",
                    (swarm_id,),
                ).fetchall()
            ]
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    return {"swarm": data, "agents": agents, "open_intents": intents}


# ── swarm audit trail (tamper-evident, hash-chained) ────────────────────────────


def _swarm_audit_dir(swarm_id: str) -> Path | None:
    from suijin.server.swarm import registry

    return registry.find_folder(swarm_id)


@router.get("/swarm/{swarm_id}/audit")
def ops_swarm_audit(swarm_id: str):
    """The swarm's full audit chain, oldest first."""
    from suijin.server.swarm import audit

    folder = _swarm_audit_dir(swarm_id)
    if folder is None:
        return JSONResponse({"error": "no such swarm"}, status_code=404)
    return {"swarm": swarm_id, "records": audit.read_chain(folder)}


@router.get("/swarm/{swarm_id}/audit/verify")
def ops_swarm_audit_verify(swarm_id: str):
    """Recompute the hash chain — reports tamper status honestly."""
    from suijin.server.swarm import audit

    folder = _swarm_audit_dir(swarm_id)
    if folder is None:
        return JSONResponse({"error": "no such swarm"}, status_code=404)
    result = audit.verify(folder)
    result["swarm"] = swarm_id
    return result


# ── per-swarm metrics (REAL DATA ONLY — nothing fabricated) ─────────────────────
# Host CPU/RAM are sampled live via psutil into a per-swarm in-memory ring.
# Boxed-agent and cost series are NOT instrumented yet: the endpoints say so
# explicitly instead of serving invented numbers (operator 2026-12-06: "all
# system data needs to be accurate").

_METRIC_RINGS: dict[str, dict[str, deque]] = {}
_METRIC_RING_CAP = 240  # 240 samples at ≥1s spacing = 4+ minutes of history
_METRIC_MIN_INTERVAL_S = 1.0


def _sample_metrics(swarm_id: str) -> dict:
    now = time.monotonic()
    ring = _METRIC_RINGS.setdefault(swarm_id, {})
    last = ring.get("_last_sample_ts")
    if last is not None and now - last < _METRIC_MIN_INTERVAL_S and ring.get("cpu"):
        return {"cpu": list(ring["cpu"]), "ram": list(ring["ram"]), "disk": list(ring.get("disk") or []), "sampled": False}
    import psutil

    cpu = psutil.cpu_percent(interval=None)
    ram = psutil.virtual_memory().percent
    disk = psutil.disk_usage("/").percent
    ring.setdefault("cpu", deque(maxlen=_METRIC_RING_CAP)).append({"t": _now_iso(), "cpu": cpu})
    ring.setdefault("ram", deque(maxlen=_METRIC_RING_CAP)).append({"t": _now_iso(), "ram": ram})
    ring.setdefault("disk", deque(maxlen=_METRIC_RING_CAP)).append({"t": _now_iso(), "disk": disk})
    ring["_last_sample_ts"] = now
    return {"cpu": list(ring["cpu"]), "ram": list(ring["ram"]), "disk": list(ring["disk"]), "sampled": True}


def _psutil_for_stats():
    """psutil for the host-stats route (one seam so tests can supply a fake)."""
    import psutil

    return psutil


# The disk-rate window: two counter reads this far apart (the same delta idea as
# system_stats.collect, kept short so the preview polls cheaply).
_STATS_DISK_WINDOW_S = 0.5


@router.get("/host-stats")
def host_stats() -> dict:
    """THE PREVIEW'S LIVE STATS (operator 2026-12-16: RAM / Disk / CPU). Real numbers
    only: psutil's own values; whatever this host cannot read is omitted, never invented."""
    out: dict = {}
    try:
        ps = _psutil_for_stats()
    except Exception:  # noqa: BLE001 — no psutil is an honest empty answer, not a crash
        return out
    with contextlib.suppress(Exception):
        out["ramPercent"] = float(ps.virtual_memory().percent)
    with contextlib.suppress(Exception):
        out["cpuPercent"] = float(ps.cpu_percent(interval=None))
    with contextlib.suppress(Exception):
        out["diskPercent"] = float(ps.disk_usage("/").percent)
    with contextlib.suppress(Exception):
        first = ps.disk_io_counters()
        time.sleep(_STATS_DISK_WINDOW_S)
        second = ps.disk_io_counters()
        if first is not None and second is not None:
            moved = (second.read_bytes - first.read_bytes) + (second.write_bytes - first.write_bytes)
            out["diskMbs"] = round(moved / 1e6 / _STATS_DISK_WINDOW_S, 1)
    return out


@router.get("/swarm/{swarm_id}/metrics")
def ops_swarm_metrics(swarm_id: str):
    """Real per-swarm data: uptime, agent counts, findings, host CPU/RAM series.
    Boxed resource series and per-swarm cost are NOT instrumented yet — the
    response says so explicitly rather than showing invented numbers."""
    import datetime

    from suijin.server.swarm import registry

    data = registry.load(swarm_id)
    if data is None:
        return JSONResponse({"error": "no such swarm"}, status_code=404)
    conn = _db()
    agents: list[dict] = []
    findings: list[dict] = []
    if conn is not None:
        try:
            agents = [
                {"id": r[0], "status": r[1], "role": r[2] if len(r) > 2 else None,
                 "heartbeat_age_s": round(max(0.0, time.time() - (r[3] or 0)))}
                for r in conn.execute(
                    "SELECT id, status, current_intent, last_heartbeat FROM agents WHERE swarm = ? ORDER BY id",
                    (swarm_id,),
                ).fetchall()
            ]
            rows = conn.execute(
                "SELECT id, title, severity, created_at FROM findings WHERE engagement = ? ORDER BY created_at DESC LIMIT 20",
                (swarm_id,),
            ).fetchall()
            for r in rows:
                title, exp_id, _band, cvss = _clean_finding_title(str(r[1] or ""))
                findings.append({"id": r[0], "title": title, "severity": r[2], "cvss": cvss, "exp_id": exp_id})
        except sqlite3.Error as exc:
            raise HTTPException(status_code=500, detail=f"swarm database unreadable: {exc}") from exc
        finally:
            conn.close()
    host_live = sum(1 for a in agents if a["heartbeat_age_s"] < 90 and not str(a["id"]).endswith(("box", "sbx")))
    box_live = sum(1 for a in agents if a["heartbeat_age_s"] < 90 and not host_live or a["id"].endswith(("box", "sbx")))
    box_live = max(0, box_live - host_live if box_live and host_live else box_live)
    created = str(data.get("created") or "")
    samples = _sample_metrics(swarm_id)
    # READS ARE NOT AUDITED (field 2026-12-06): the trail records ACTIONS only — a
    # metrics poll every 3s would flood audit.jsonl and drown the real history.
    created_ts = datetime.datetime.fromisoformat(created.replace("Z", "+00:00")) if created else None
    uptime_s = max(0, int(time.time() - created_ts.timestamp())) if created_ts else None
    configured = data.get("agents") or {}
    return {
        "swarm": swarm_id,
        "title": data.get("title"),
        "target": data.get("target"),
        "status": data.get("status"),
        "leader_permissions": registry.leader_permissions(data),
        "uptime_s": uptime_s,
        "counts": {
            "host": host_live,
            "boxed": box_live,
            "remote": 0,
            "remote_note": "remote agents are not wired yet — slot reserved in the UI",
            "configured_host": configured.get("host"),
            "configured_boxed": configured.get("boxed"),
        },
        "agents": agents,
        "findings": findings,
        "series": {
            "host_cpu": samples["cpu"],
            "host_ram": samples["ram"],
            "host_disk": samples.get("disk") or [],
            "host_note": "host-wide psutil sample (the console process's machine)",
            "boxed": None,
            "boxed_note": "not instrumented yet — container stats wiring pending",
        },
        "cost": None,
        "cost_note": "per-agent usage attribution not wired yet — no invented dollars",
    }


@router.post("/swarm/{swarm_id}/divert")
def ops_swarm_divert(swarm_id: str, body: dict | None = None):
    """DIVERT ATTENTION (operator 2026-12-06): prompt the swarm's leader to look
    into the selected agent — and consider a larger workforce if it is drowning."""
    body = body or {}
    agent = str(body.get("agent") or "").strip()
    if not agent or not SAFE_ID.match(agent):
        return JSONResponse({"error": "a valid agent id is required"}, status_code=400)
    from suijin.server.swarm import audit, registry

    folder = _swarm_audit_dir(swarm_id)
    if folder is None or registry.load(swarm_id) is None:
        return JSONResponse({"error": "no such swarm"}, status_code=404)
    leader_session = f"leader-{swarm_id}"
    prompt = (
        f"DIVERT ATTENTION — look into {agent} now: read its recent journal and current intent, "
        "verify it is making real progress on the swarm's target, and decide whether it needs "
        "redirection or a larger workforce allocated around it. Report your assessment."
    )
    from suijin.server.web import console_api as _console

    result = _console._chat_message(leader_session, prompt)
    audit.append(folder, "leader.divert", "operator", {"agent": agent, "leader_session": leader_session})
    return {"ok": True, "leader_session": leader_session, "prompt": prompt, "chat": result}


from suijin.server.platform.lib.swallow import now_iso as _now_iso  # ONE stamp format (rule 4)


@router.post("/swarm/{swarm_id}/rename")
def ops_swarm_rename(swarm_id: str, body: dict | None = None):
    """Operator rename — the same registry.rename the leader uses; id never changes."""
    body = body or {}
    title = str(body.get("title") or "").strip()
    if not title:
        return JSONResponse({"error": "a title is required"}, status_code=400)
    from suijin.server.swarm import audit, registry

    renamed = registry.rename(swarm_id, title[:80])
    if renamed is None:
        return JSONResponse({"error": "no such swarm"}, status_code=404)
    folder = registry.find_folder(swarm_id)
    if folder is not None:
        audit.append(folder, "swarm.rename", "operator", {"title": renamed.get("title")})
    return {"ok": True, "swarm": renamed}


@router.patch("/swarm/{swarm_id}/leader")
def ops_swarm_leader_permissions(swarm_id: str, body: dict | None = None):
    """Set the leader's authority (Task 3, operator 2026-12-07). Every axis is stored
    in swarm.json, defaults minimal, the change audited. A knob only binds where a
    path exists — the response carries that truth per axis."""
    body = body or {}
    from suijin.server.swarm import audit, registry

    data = registry.load(swarm_id)
    if data is None:
        return JSONResponse({"error": "no such swarm"}, status_code=404)
    incoming = body.get("permissions")
    if not isinstance(incoming, dict):
        return JSONResponse({"error": "permissions object required"}, status_code=400)
    perms = registry.leader_permissions(data)
    changed: dict = {}
    for key, value in incoming.items():
        if key not in registry.DEFAULT_LEADER_PERMISSIONS:
            return JSONResponse({"error": f"unknown permission {key!r}"}, status_code=400)
        if key == "tools":
            if value not in registry.LEADER_TOOL_TIERS:
                return JSONResponse({"error": f"tools must be one of {list(registry.LEADER_TOOL_TIERS)}"}, status_code=400)
        elif key == "max_turns":
            try:
                value = max(1, min(10_000, int(value)))
            except (TypeError, ValueError):
                return JSONResponse({"error": "max_turns must be a number"}, status_code=400)
        else:
            value = bool(value)
        if perms.get(key) != value:
            changed[key] = {"from": perms.get(key), "to": value}
        perms[key] = value
    stored = dict(data.get("leader") or {})
    stored["permissions"] = perms
    data["leader"] = stored
    registry.save(data)
    folder = registry.find_folder(swarm_id)
    if folder is not None:
        audit.append(folder, "leader.permissions", "operator", {"changed": changed})
    return {"ok": True, "permissions": perms, "changed": changed}


@router.delete("/swarm/{swarm_id}/agents/{identity}")
def ops_swarm_agent_delete(swarm_id: str, identity: str):
    """Delete ONE headless agent like an engagement (operator 2026-12-07): kill the
    process from its pid file before the roster row goes, remove its folder — its
    mesh threads die with it — and put the kill in the chain. The leader and the
    swarm itself are refused here: they leave through the swarm delete."""
    if not SAFE_ID.match(swarm_id or "") or not SAFE_ID.match(identity or ""):
        return JSONResponse({"error": "bad id"}, status_code=400)
    from suijin.server.swarm import audit, registry

    if registry.load(swarm_id) is None:
        return JSONResponse({"error": "no such swarm"}, status_code=404)
    if identity == "leader-agent":
        return JSONResponse({"error": "the leader is not deletable — delete the swarm instead"}, status_code=409)
    # KILL BEFORE THE ROWS GO: pid files, not the roster (it has no pid column)
    from suijin.server.swarm.lifecycle import kill_agent

    signalled = kill_agent(identity, 15)
    _publish(f"/agent/{identity}/kill", {"swarm": swarm_id})
    conn = _db()
    if conn is not None:
        try:
            conn.execute("DELETE FROM agents WHERE swarm = ? AND id = ?", (swarm_id, identity))
            conn.commit()
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    folder = registry.find_folder(swarm_id)
    folder_removed = False
    if folder is not None:
        agent_dir = folder / "agents" / identity
        if agent_dir.is_dir():
            shutil.rmtree(agent_dir, ignore_errors=True)
            folder_removed = True
        with contextlib.suppress(Exception):
            audit.append(folder, "agent.kill", "operator", {"identity": identity, "signalled": signalled})
    return {
        "ok": True,
        "identity": identity,
        "signalled": signalled,
        "folder_removed": folder_removed,
        "note": "the agent was signalled; its folder, roster row and mesh threads are gone — the kill is in the chain",
    }


# ── THE MESH (operator 2026-12-07): swarm-private conversations, per-folder storage ────


def _mesh_identity_dir(swarm_id: str, identity: str) -> Path | None:
    from suijin.server.swarm import registry

    folder = registry.find_folder(swarm_id)
    if folder is None:
        return None
    if identity == "operator":
        return folder / "operator"
    return folder / "agents" / identity


@router.get("/swarm/{swarm_id}/mesh/threads")
def ops_swarm_mesh_threads(swarm_id: str):
    """Every conversation in the swarm, one row per owner×thread — the rail the
    Mesh page renders. Owners are identities; the operator row is the injects."""
    from suijin.server.swarm import mesh_store, registry

    if registry.load(swarm_id) is None:
        return JSONResponse({"error": "no such swarm"}, status_code=404)
    folder = registry.find_folder(swarm_id)
    threads: list[dict] = []
    if folder is not None:
        agents_dir = folder / "agents"
        owners: list[Path] = []
        if agents_dir.is_dir():
            owners.extend(p for p in sorted(agents_dir.iterdir()) if p.is_dir())
        op_dir = folder / "operator"
        if op_dir.is_dir():
            owners.append(op_dir)
        for owner_dir in owners:
            for thread in mesh_store.threads(owner_dir, "out"):
                entries = mesh_store.read(owner_dir, "out", thread)
                last = entries[-1] if entries else {}
                threads.append({
                    "swarm": swarm_id,
                    "owner": owner_dir.name,
                    "thread": thread,
                    "entries": len(entries),
                    "last_ts": str(last.get("ts") or ""),
                    "last_body": str(last.get("body") or "")[:120],
                })
    return {"swarm": swarm_id, "threads": threads}


@router.get("/swarm/{swarm_id}/mesh/group")
def ops_swarm_mesh_group(swarm_id: str):
    """THE GROUP CHAT (operator mock 2026-12-07): every mesh message in the swarm —
    all owners, both directions — merged into one timeline, oldest first, deduped by
    hash. This is what clicking a swarm folder opens."""
    from suijin.server.swarm import mesh_store, registry

    if registry.load(swarm_id) is None:
        return JSONResponse({"error": "no such swarm"}, status_code=404)
    folder = registry.find_folder(swarm_id)
    if folder is None:
        return {"swarm": swarm_id, "entries": []}
    seen: set[str] = set()
    entries: list[dict] = []
    agents_dir = folder / "agents"
    owners: list[Path] = []
    if agents_dir.is_dir():
        owners.extend(d for d in sorted(agents_dir.iterdir()) if d.is_dir())
    op_dir = folder / "operator"
    if op_dir.is_dir():
        owners.append(op_dir)
    for owner_dir in owners:
        for direction in ("out", "in"):
            for thread in mesh_store.threads(owner_dir, direction):
                for entry in mesh_store.read(owner_dir, direction, thread):
                    h = str(entry.get("hash") or "")
                    if h in seen:
                        continue
                    seen.add(h)
                    entries.append(entry)
    entries.sort(key=lambda e: str(e.get("ts") or ""))
    return {"swarm": swarm_id, "entries": entries}


@router.get("/swarm/{swarm_id}/mesh/thread")
def ops_swarm_mesh_thread(swarm_id: str, owner: str = "", thread: str = "", direction: str = "out"):
    """One conversation, oldest first, with its chain verdict — the transcript pane."""
    from suijin.server.swarm import mesh_store, registry

    if not SAFE_ID.match(owner or "") or not SAFE_ID.match(thread or ""):
        return JSONResponse({"error": "bad owner or thread"}, status_code=400)
    owner_dir = _mesh_identity_dir(swarm_id, owner)
    if owner_dir is None or registry.load(swarm_id) is None:
        return JSONResponse({"error": "no such swarm"}, status_code=404)
    entries = mesh_store.read(owner_dir, direction, thread)
    return {
        "swarm": swarm_id,
        "owner": owner,
        "thread": thread,
        "direction": direction,
        "entries": entries,
        "chain": mesh_store.verify(owner_dir, direction, thread),
    }


@router.post("/swarm/{swarm_id}/mesh/send")
def ops_swarm_mesh_send(swarm_id: str, body: dict | None = None):
    """The operator speaks into one thread (actor "operator"): persisted to the
    operator's own out folder FIRST, then published — the write is the truth."""
    body = body or {}
    to = str(body.get("to") or "").strip()
    text = str(body.get("body") or "").strip()
    if not to or not SAFE_ID.match(to):
        return JSONResponse({"error": "a valid recipient (an agent id, leader-agent, or swarm) is required"}, status_code=400)
    if not text:
        return JSONResponse({"error": "a message body is required"}, status_code=400)
    from suijin.server.swarm import mesh_envelope, mesh_store, registry

    try:
        text = mesh_envelope.check_body(text)  # over the per-message cap → 400, never a silent cut
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    if registry.load(swarm_id) is None:
        return JSONResponse({"error": "no such swarm"}, status_code=404)
    owner_dir = _mesh_identity_dir(swarm_id, "operator")
    if owner_dir is None:
        return JSONResponse({"error": "no such swarm"}, status_code=404)
    envelope = mesh_store.append(owner_dir, "out", to, {
        "swarm": swarm_id,
        "from": "operator",
        "to": to,
        "thread": to,
        "body": text,
        "ts": _now_iso(),
    })
    sent = _publish(f"/mesh/{swarm_id}/{to}", {"envelope": envelope})
    return {"ok": True, "envelope": envelope, "published": bool(sent)}


@router.get("/mesh/target")
def ops_mesh_target_threads(target: str = ""):
    """The leaders' target-folder channel — what leaders of swarms homed to this
    target said outside their swarms. One chain per target folder."""
    from suijin.server.swarm import mesh_store, registry

    clean = registry.slugify(target) if hasattr(registry, "slugify") else str(target)
    channel = mesh_store.target_channel(registry.targets_root(), clean)
    return {"target": clean, "entries": mesh_store.read_channel(channel), "chain": mesh_store.verify_channel(channel)}


@router.post("/mesh/target/send")
def ops_mesh_target_send(body: dict | None = None):
    """Speak on a target-folder channel. The operator always may; a LEADER may only
    when its swarm granted mesh_external (checked here, audited in its own chain)."""
    body = body or {}
    target = str(body.get("target") or "").strip()
    text = str(body.get("body") or "").strip()
    sender = str(body.get("from") or "operator").strip()
    if not target or not text:
        return JSONResponse({"error": "target and body are required"}, status_code=400)
    from suijin.server.swarm import mesh_envelope, mesh_store, registry

    try:
        text = mesh_envelope.check_body(text)  # over the per-message cap → 400, never a silent cut
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    clean = registry.slugify(target) if hasattr(registry, "slugify") else target
    swarm_id = str(body.get("swarm") or "").strip()
    if sender != "operator":
        if not SAFE_ID.match(swarm_id):
            return JSONResponse({"error": "a leader send needs its swarm id"}, status_code=400)
        data = registry.load(swarm_id)
        if data is None:
            return JSONResponse({"error": "no such swarm"}, status_code=404)
        perms = registry.leader_permissions(data)
        if not perms.get("mesh_external"):
            folder = registry.find_folder(swarm_id)
            if folder is not None:
                with contextlib.suppress(Exception):
                    from suijin.server.swarm import audit

                    audit.append(folder, "leader.permission.denied", "coordinator",
                                 {"axis": "mesh_external", "attempted": "target channel"})
            return JSONResponse({"error": "this leader was not granted mesh_external"}, status_code=403)
    channel = mesh_store.target_channel(registry.targets_root(), clean)
    envelope = mesh_store.append_channel(channel, {
        "channel": clean,
        "from": sender,
        "swarm": swarm_id,
        "body": text,
        "ts": _now_iso(),
    })
    _publish(f"/mesh/target/{clean}", {"envelope": envelope})
    return {"ok": True, "envelope": envelope}


@router.get("/swarm/{swarm_id}/mesh/verify")
def ops_swarm_mesh_verify(swarm_id: str):
    """Walk EVERY mesh chain in the swarm (Task 8): tamper-evidence for the whole
    conversation graph, one verdict per file."""
    from suijin.server.swarm import mesh_store, registry

    if registry.load(swarm_id) is None:
        return JSONResponse({"error": "no such swarm"}, status_code=404)
    folder = registry.find_folder(swarm_id)
    verdicts: list[dict] = []
    if folder is not None:
        scan_root = folder / "agents"
        owners: list[Path] = []
        if scan_root.is_dir():
            owners.extend(p for p in sorted(scan_root.iterdir()) if p.is_dir())
        op_dir = folder / "operator"
        if op_dir.is_dir():
            owners.append(op_dir)
        for owner_dir in owners:
            for direction in ("in", "out"):
                for thread in mesh_store.threads(owner_dir, direction):
                    verdict = mesh_store.verify(owner_dir, direction, thread)
                    verdicts.append({"owner": owner_dir.name, "thread": thread, "direction": direction, **verdict})
    ok = all(v["ok"] for v in verdicts) if verdicts else True
    return {"swarm": swarm_id, "ok": ok, "chains": verdicts}




# ── MESH CHATS (plan MESH-CHATS-FULL-PLAN phases P1-P4) ─────────────────────
# The handlers live in mesh_api.py (this module is past its size guard); the
# routes are declared HERE so the prefix and auth stay one path.


@router.get("/mesh/rail")
def ops_mesh_rail():
    """The mesh rail: Engagements (targets with a mesh chat) + Swarms."""
    from suijin.server.web import mesh_api

    return mesh_api.mesh_rail()


@router.get("/mesh/threads/{thread_id:path}")
def ops_mesh_thread(thread_id: str, limit: int = 50, before: str = ""):
    """One thread page (thread id ``<kind>:<slug>``); unknown thread → 404."""
    from suijin.server.web import mesh_api

    result = mesh_api.mesh_thread(thread_id, limit=limit, before=before)
    if "error" in result:
        return JSONResponse(result, status_code=404)
    return result


@router.post("/mesh/threads/{thread_id:path}")
def ops_mesh_inject(thread_id: str, body: dict | None = None):
    """The operator speaks into a thread (audited as operator)."""
    from suijin.server.web import mesh_api

    result = mesh_api.mesh_inject(thread_id, str((body or {}).get("body") or ""), publish=_publish)
    if "error" in result:
        return JSONResponse(result, status_code=404 if "unknown thread" in result["error"] else 400)
    return result


@router.post("/swarms")
def ops_swarm_define(body: dict | None = None):
    """Define a swarm and (at once, when start is set) launch it: the coordinator comes up,
    the lanes queue as prioritised work, the agents spawn — one path, the registry's file
    is the truth."""
    body = body or {}
    target = str(body.get("target") or "").strip()
    title = str(body.get("title") or "").strip()
    if not title:
        return JSONResponse({"error": "title is required"}, status_code=400)
    # SWARMS ARE FOLDERS (operator 2026-11-30): an unnamed target lands the
    # swarm folder under Targets/general — visible immediately.
    target = target or "general"
    lanes = [str(x).strip() for x in (body.get("lanes") or []) if str(x).strip()][:16]
    try:
        host = max(0, min(8, int(body.get("host") or 0)))
        boxed = max(0, min(16, int(body.get("boxed") or 0)))
    except (TypeError, ValueError):
        return JSONResponse({"error": "host and boxed must be numbers"}, status_code=400)
    from suijin.server.swarm import registry

    definition = registry.create(
        target,
        title,
        lanes=lanes,
        host_n=host,
        boxed_n=boxed,
        brain=body.get("brain") if isinstance(body.get("brain"), dict) else {},
        engine=str(body.get("engine") or "auto"),
        permissions=str(body.get("permissions") or ""),
        mode=str(body.get("mode") or ""),
        chat=str(body.get("chat") or ""),
        headless=bool(body.get("headless")),
    )
    swarm = definition["id"]
    # THE LEADER (operator 2026-11-30): a chat session bound to the swarm, created at
    # define-second — the sidebar's leader-agent row opens it.
    with contextlib.suppress(Exception):
        from suijin.server.web import console_api as _console

        _leader_dir = _console._eng_dir(f"leader-{swarm}")
        _leader_dir.mkdir(parents=True, exist_ok=True)
        (_leader_dir / "engagement.json").write_text(json.dumps({
            "name": f"Leader — {title}", "description": f"Leader of the swarm {title}. Direct the workers, verify findings, steer the lanes.",
            "target": "", "permissions": str(body.get("permissions") or ""), "mode": str(body.get("mode") or ""),
            "kind": "chat", "createdAt": _now_iso(), "revision": 1, "structured": False,
            "swarm": swarm,
        }))
        (_leader_dir / "events.jsonl").touch()
    definition["leaderChat"] = f"leader-{swarm}"
    # AUDIT THE BIRTH (operator 2026-12-06: tamper-evident trail starts at create)
    from suijin.server.swarm import audit as _swarm_audit
    from suijin.server.swarm import registry as _registry_for_dir

    _audit_dir = _registry_for_dir.find_folder(swarm)
    if _audit_dir is not None:
        _swarm_audit.append(_audit_dir, "swarm.define", "operator", {
            "title": title, "target": target, "host": host, "boxed": boxed,
            "lanes": lanes, "launch_requested": bool(body.get("start")),
        })
    start = bool(body.get("start")) and bool(host or boxed)
    # start=false, or no agents asked: define ONLY — the definition records what was
    # asked, nothing spawns, no coordinator wakes, no lane queues (the lane is work
    # FOR agents; queuing it with nobody to work it left ghosts behind, seen in the
    # journey 2026-11-29). Launch later from the dialog or /swarm/spawn.
    if not start:
        return {"ok": True, "swarm": definition, "note": "defined — no agents asked for yet, nothing launched"}
    note_parts: list[str] = []
    addr = _bus()
    if not addr:
        from suijin.server.swarm import lifecycle

        ready = lifecycle.start_coordinator()
        if not ready:
            return JSONResponse(
                {"error": "the coordinator did not come up — see the coordinator log", "swarm": definition},
                status_code=502,
            )
        note_parts.append("coordinator started")
    for lane in lanes:
        # the swarm db may not exist until an agent registers
        with contextlib.suppress(Exception):
            lifecycle._add_intent(lane, swarm)
    spawned, error = _spawn_agents(
        swarm, title, host, boxed,
        mode=str(definition.get("mode") or body.get("mode") or ""),
        permissions=str(definition.get("permissions") or body.get("permissions") or ""),
        agent_kind="swarm",
        brain=body.get("brain") if isinstance(body.get("brain"), dict) else {})
    if error:
        return JSONResponse({**error[0], "swarm": definition}, status_code=error[1])
    definition = registry.set_status(swarm, "running") or definition
    # THE CLOCK ARMS AT LAUNCH (LEADER-HUNT-CLOCK-PLAN): never when the form was
    # filled — a swarm can sit defined for hours. Re-launching never resets it.
    from suijin.server.swarm import hunt_clock as _clock

    if not definition.get("clock"):
        armed = _clock.arm(definition.get("brain"), now=time.time())
        if armed:
            definition["clock"] = armed
            registry.save(definition)
            note_parts.append(f"hunt clock armed ({armed['limit_s'] // 60}m)")
    note_parts.append(f"{len(spawned['host'])} host and {len(spawned['boxed'])} boxed agent(s) started")
    return {"ok": True, "swarm": definition, "spawned": spawned, "note": "; ".join(note_parts)}


@router.delete("/swarms/{swarm_id}")
def ops_swarm_delete(swarm_id: str):
    """Stop the swarm's agents, then remove the folder, the rows and the definition together —
    the delete lesson: a half-deleted swarm must never resurrect."""
    if not SAFE_ID.match(swarm_id or ""):
        return JSONResponse({"error": "bad swarm id"}, status_code=400)
    from suijin.server.swarm import registry

    _publish("/cmd/stop", {"swarm": swarm_id})
    _publish("/cmd/delete", {"swarm": swarm_id})
    conn = _db()
    if conn is not None:
        try:
            # KILL BEFORE THE ROSTER ROWS GO (field 2026-12-07): /cmd/stop is fire-and-forget
            # on the bus — an agent mid-turn can miss it, and once `DELETE FROM agents` runs
            # the identities are gone, so nothing can ever find those processes again. The
            # roster has NO pid column (checked live): pids live in the lifecycle's
            # per-identity pid files, which the earlier "pid column" guard silently never
            # read on a real install. Read the identities while they exist and TERM each.
            with contextlib.suppress(Exception):
                from suijin.server.swarm.lifecycle import kill_agent as _kill_agent

                for row in conn.execute("SELECT id FROM agents WHERE swarm = ?", (swarm_id,)).fetchall():
                    with contextlib.suppress(Exception):
                        _kill_agent(str(row[0]), 15)
            conn.execute("DELETE FROM agents WHERE swarm = ?", (swarm_id,))
            # the intents purge must not roll back the agents purge (or vice versa):
            # each stands alone, then one commit
            with contextlib.suppress(sqlite3.Error):
                conn.execute("DELETE FROM intents WHERE swarm = ?", (swarm_id,))
            conn.commit()
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    # AUDIT SURVIVES THE FOLDER — COPY BEFORE THE DELETE (field 2026-12-07): the
    # preserve step ran AFTER registry.delete had already rmtree'd the folder, so
    # every delete answered audit_preserved:null while its note claimed otherwise.
    # The chain moves to ~/.suijin/audit/<id>.audit.jsonl (operator 2026-12-06).
    from suijin.server.swarm import audit as _audit

    old_folder = _swarm_audit_dir(swarm_id)
    kept = None
    if old_folder is not None and _audit.audit_path(old_folder).exists():
        kept = _rt() / "audit" / f"{swarm_id}.audit.jsonl"
        kept.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(_audit.audit_path(old_folder), kept)
    # ZERO-DELAY DELETE (operator rule 2026-12-08): the click answers instantly.
    # The kills above already ran (they are fast); the folder sweep, the audit move
    # and the chat-folder cleanup continue in a background thread. The response is
    # the truth at click time — the sweep lands a second later.
    import threading as _threading

    def _finish_delete():
        with contextlib.suppress(Exception):
            from suijin.server.swarm import audit as _audit

            old_folder = _swarm_audit_dir(swarm_id)
            if old_folder is not None and _audit.audit_path(old_folder).exists():
                kept = _rt() / "audit" / f"{swarm_id}.audit.jsonl"
                kept.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(_audit.audit_path(old_folder), kept)
        with contextlib.suppress(Exception):
            registry.delete(swarm_id)
        with contextlib.suppress(Exception):
            from suijin.server.web import console_api as _console

            for stale in (str(swarm_id), f"leader-{swarm_id}"):
                with contextlib.suppress(Exception):
                    _console.session_close(stale, _via_swarm_delete=True)

    _threading.Thread(target=_finish_delete, daemon=True, name=f"delete-{swarm_id}").start()
    return {
        "ok": True,
        "folder_removed": "in progress",
        "audit_preserved": "in progress",
        "note": "stopped, then removed — definition, folder, roster rows and chat folders together; audit chain preserved",
    }


@router.post("/swarm/stop-all")
def ops_swarm_stop_all():
    """Declared BEFORE /swarm/{action}: a path parameter declared first swallows every literal
    under it, and "Stop everything" answered "unknown action 'stop-all'" while the coordinator
    stayed up (found by the browser journey, 2026-11-27 — the unit tests called the function)."""
    return stop_everything()


@router.post("/swarm/{action}")
def ops_swarm_action(action: str, body: dict | None = None):
    """A fleet-wide (or one swarm's) command. With no swarm every agent is addressed — the same
    as the terminal's ``swarm pause`` / ``swarm resume``."""
    body = body or {}
    if action not in SWARM_ACTIONS:
        return JSONResponse({"error": f"unknown action {action!r}", "actions": list(SWARM_ACTIONS)}, status_code=400)
    swarm = str(body.get("swarm") or "").strip() or None
    if swarm and not SAFE_ID.match(swarm):
        return JSONResponse({"error": "bad swarm name"}, status_code=400)
    message = str(body.get("message") or "").strip()[:STEER_CAP]
    scope = {"swarm": swarm} if swarm else {}
    flag = _rt() / "mesh" / "pause-swarm"
    mirror_error = ""
    if action == "pause":
        sent = _publish("/cmd/pause", scope)
        if not swarm:
            with contextlib.suppress(OSError):
                flag.parent.mkdir(parents=True, exist_ok=True)
                flag.write_text(str(time.time()))
        mirror_error = _set_status(swarm, None, "paused")
        with contextlib.suppress(Exception):
            from suijin.server.swarm import registry as _registry

            if swarm:
                _registry.set_status(swarm, "paused")  # the page reads paused NOW, not after the next done-check
        note = "agents finish their current step, then hold"
    elif action == "resume":
        sent = _publish("/cmd/resume", scope)
        _publish("/swarm/status", {"event": "resume"})
        if not swarm:
            with contextlib.suppress(OSError):
                flag.unlink(missing_ok=True)
        mirror_error = _set_status(swarm, None, "active")
        with contextlib.suppress(Exception):
            from suijin.server.swarm import registry as _registry

            if swarm:
                _registry.set_status(swarm, "running")
        note = "agents continue from where they held"
    elif action == "stop":
        if swarm:
            sent = _publish("/cmd/stop", scope)
            _publish("/cmd/delete", scope)
            # THE PAGE TELLS THE TRUTH (field 2026-12-07): the registry used to keep
            # saying "running" after a stop while the agents were gone.
            with contextlib.suppress(Exception):
                from suijin.server.swarm import registry as _registry

                _registry.set_status(swarm, "stopped")
            note = "the swarm's agents exit at their next step — the definition stays, spawn again to re-run it"
        else:
            return JSONResponse({"error": "stopping everything is /api/ops/swarm/stop-all"}, status_code=400)
    else:
        if not message:
            return JSONResponse({"error": "a message is required to steer"}, status_code=400)
        sent = _publish("/cmd/steer", {"message": message, **scope})
        note = "read at each agent's next step"
    if swarm and sent:
        # AUDIT (operator 2026-12-06: tamper-evident trail on every swarm action)
        from suijin.server.swarm import audit as _audit

        folder = _swarm_audit_dir(swarm)
        if folder is not None:
            _audit.append(folder, f"fleet.{action}", "operator", {"message": message[:200]} if action == "steer" else None)
    return {
        "ok": sent,
        "action": action,
        "swarm": swarm,
        "note": note if sent else "the mesh bus did not accept the command — is the coordinator running?",
        **({"mirror_error": mirror_error} if mirror_error else {}),
    }


@router.post("/coordinator/start")
def ops_coordinator_start():
    """Start the swarm coordinator from this interpreter's tree, and wait until it is ready."""
    if _bus():
        return {"ok": True, "started": False, "note": "the coordinator is already running"}
    from suijin.server.swarm import lifecycle

    ready = lifecycle.start_coordinator()
    return {
        "ok": ready,
        "started": True,
        "note": "" if ready else "it did not answer in time — see the coordinator log",
    }


def stop_everything() -> dict:
    """``swarm stop``: broadcast a stop, let agents finish their step, stop the coordinator, remove
    every sandbox and the pile. Engagement data lives on the host and is untouched."""
    from suijin.server.swarm import lifecycle

    with contextlib.redirect_stdout(io.StringIO()):
        lifecycle.run_swarm_stop_all()
    box_status.refresh_now()
    return {"ok": True, "note": "agents were told to stop and the coordinator is down; the pile is gone"}


# ── boxes ───────────────────────────────────────────────────────────────────────────────────


def _hyp():
    from suijin.server.box import hypervisor

    return hypervisor


def _sandbox_name(name: str) -> bool:
    return bool(re.match(r"^suijin-sbx-[A-Za-z0-9_.\-]{1,120}$", name or ""))


def _registered_boxes() -> list[dict]:
    """The durable box registry rows as sandbox-shaped entries (operator 2026-12-16: a
    made box exists as a location until it is deleted, even with nothing in it)."""
    try:
        from suijin.server.box import box_registry

        rows = box_registry.listing()
    except Exception:  # noqa: BLE001 - a registry hiccup never breaks the boxes board
        return []
    return [
        {"name": str(row.get("name") or row.get("id") or ""), "running": row.get("state") == "running",
         "status": str(row.get("state") or ""), "registered": True, "box_id": row.get("id")}
        for row in rows if str(row.get("state") or "") != "archived"
    ]


@router.get("/boxes")
def ops_boxes() -> dict:
    snapshot = box_status.snapshot()
    # THE REGISTRY IS THE DURABLE TRUTH (operator 2026-12-16): containers come and go, but
    # a made box stays a location until deleted - merge the registry rows in, named boxes
    # first, without duplicating a container that already appears.
    registered = _registered_boxes()
    if registered:
        names = {row["name"] for row in registered}
        snapshot = {**snapshot,
                    "sandboxes": registered + [b for b in (snapshot.get("sandboxes") or [])
                                               if str(b.get("name") or "") not in names]}
    return snapshot


@router.get("/marketplace")
def ops_marketplace() -> dict:
    """THE MARKETPLACE CATALOG (operator 2026-12-16): the real pack list from the
    marketplace loader (suijin.modules.marketplace) — the remote index, or the bundled
    catalog when it is unreachable. The page is WIP by its own label; the data is never
    invented, and an unreadable index answers its error sentence."""
    try:
        from suijin.modules import marketplace

        index = marketplace.fetch_index()
    except Exception as error:  # noqa: BLE001 — the page shows the sentence; never a crash
        return {"packs": [], "error": str(error)[:200]}
    packs = [
        {"id": str(pack_id), **{k: v for k, v in (meta or {}).items() if k != "id"}}
        for pack_id, meta in (index.get("packs") or {}).items()
        if isinstance(meta, dict)
    ]
    return {"packs": packs, "error": ""}


@router.post("/boxes/refresh")
def ops_boxes_refresh() -> dict:
    return refresh_boxes()


def refresh_boxes() -> dict:
    return box_status.refresh_now()


@router.post("/boxes/summon")
def ops_boxes_summon(body: dict | None = None):
    """Summon idle boxes into the warm pile. ``n`` is the target size (0–32); it only ever adds.

    READY-TO-USE CONTRACT (2026-12-16, the Starting Box screen timed out): the boxes are
    STARTED, and the response carries each one's real engine state plus ``ready`` (True
    only when every requested box runs) so the screen can resolve or say it is still
    starting instead of polling forever."""
    body = body or {}
    try:
        n = max(0, min(32, int(body.get("n", 4))))
    except (TypeError, ValueError):
        return JSONResponse({"error": "n must be a number"}, status_code=400)
    if not box_status._engine_socket():
        return JSONResponse({"error": "no container engine is running"}, status_code=409)
    hyp = _hyp()
    log: list[str] = []
    created, boxes = hyp.pool_summon(n, on_log=log.append, engagement=str(body.get("engagement") or "default"))
    box_status.refresh_now()
    # THE BOX IS PERMANENT (operator 2026-12-16: a made box exists as a location until it
    # is deleted, in the dropdown and in the sidebar, even with nothing in it - a reload
    # must not make it disappear). The container is ephemeral; this registry row is the
    # durable record both surfaces read.
    label = str(body.get("engagement") or "").strip()
    if created and label:
        import contextlib as _ctx

        from suijin.server.box import box_registry as _reg

        with _ctx.suppress(Exception):
            existing = next((row for row in _reg.listing() if row.get("name") == label), None)
            row = existing or _reg.create(label)
            if boxes:
                _reg.set_state(str(row["id"]), "running")
    ready = bool(boxes) and all(b.get("running") for b in boxes) and len(boxes) >= n
    return {"ok": True, "created": created, "target": n, "boxes": boxes, "ready": ready,
            "note": "ready to use" if ready else "still starting — boxes not yet running",
            "log": log}

@router.post("/boxes/destroy-idle")
def ops_boxes_destroy_idle():
    """The opposite of summon: the pile and any stopped sandbox go; running agents are untouched."""
    if not box_status._engine_socket():
        return JSONResponse({"error": "no container engine is running"}, status_code=409)
    hyp = _hyp()
    log: list[str] = []
    destroyed = hyp.destroy_idle_boxes(on_log=log.append)
    box_status.refresh_now()
    return {"ok": True, "destroyed": destroyed, "log": log}


@router.post("/boxes/gc")
def ops_boxes_gc():
    """Remove every sandbox — agents and the pile. Engagement data lives on the host."""
    if not box_status._engine_socket():
        return JSONResponse({"error": "no container engine is running"}, status_code=409)
    result = _hyp().sandbox_gc()
    box_status.refresh_now()
    return {"ok": True, "removed": result.get("removed", []), "count": result.get("count", 0)}


@router.post("/boxes/sandboxes/{name}/start")
def ops_sandbox_start(name: str):
    """Start a stopped sandbox again (the inverse of a bare engine stop)."""
    if not _sandbox_name(name):
        return JSONResponse({"error": "not a sandbox"}, status_code=400)
    if not box_status._engine_socket():
        return JSONResponse({"error": "no container engine is running"}, status_code=409)
    ok, note = _hyp().sandbox_start(name)
    box_status.refresh_now()
    return {"ok": ok, "name": name, "note": note}


@router.post("/boxes/sandboxes/{name}/stop")
def ops_sandbox_stop(name: str):
    if not _sandbox_name(name):
        return JSONResponse({"error": "not a sandbox"}, status_code=400)
    if not box_status._engine_socket():
        return JSONResponse({"error": "no container engine is running"}, status_code=409)
    ok = _hyp().sandbox_stop(name)
    box_status.refresh_now()
    return {"ok": ok, "name": name}


@router.get("/boxes/sandboxes/{name}/logs")
def ops_sandbox_logs(name: str, tail: int = 80):
    if not _sandbox_name(name):
        return JSONResponse({"error": "not a sandbox"}, status_code=400)
    if not box_status._engine_socket():
        return JSONResponse({"error": "no container engine is running"}, status_code=409)
    return {"name": name, "lines": _hyp().sandbox_logs(name, max(1, min(tail, 500))).splitlines()}


@router.get("/boxes/registry")
def ops_box_registry_list() -> dict:
    """Every registered box (the named entries under boxes/), archived included."""
    from suijin.server.box import box_registry

    return {"boxes": box_registry.listing()}


def _box_error(error: Exception):
    return JSONResponse({"error": str(error)}, status_code=400 if isinstance(error, ValueError) else 500)


@router.post("/boxes/registry")
def ops_box_registry_create(body: dict | None = None):
    from suijin.server.box import box_registry

    body = body or {}
    try:
        return {"box": box_registry.create(str(body.get("name") or ""), engine=str(body.get("engine") or "auto"),
                                           image=str(body.get("image") or ""))}
    except box_registry.BoxError as error:
        return _box_error(error)


@router.post("/boxes/registry/{box_id}/{verb}")
def ops_box_registry_verb(box_id: str, verb: str, body: dict | None = None):
    """The lifecycle verbs on the registry: start · stop · rename · duplicate ·
    archive · export · delete · file. Every one audited; every failure a sentence."""
    from suijin.server.box import box_registry

    body = body or {}
    try:
        if verb == "start":
            return {"box": box_registry.start(box_id)}
        if verb == "stop":
            return {"box": box_registry.stop(box_id)}
        if verb == "rename":
            return {"box": box_registry.rename(box_id, str(body.get("name") or ""))}
        if verb == "duplicate":
            return {"box": box_registry.duplicate(box_id)}
        if verb == "archive":
            return {"box": box_registry.archive(box_id)}
        if verb == "export":
            destination = str(body.get("path") or "").strip()
            if not destination:
                return JSONResponse({"error": "export needs a path"}, status_code=400)
            return {"ok": True, "path": str(box_registry.export(box_id, destination))}
        if verb == "delete":
            return {"ok": True, "box": box_registry.delete(box_id)}
        if verb == "file":
            return {"session": box_registry.file_session(str(body.get("session") or ""), box_id)}
    except box_registry.BoxError as error:
        return _box_error(error)
    return JSONResponse({"error": f"unknown box verb {verb!r}"}, status_code=404)


@router.get("/boxes/image-build")
def ops_image_build_state() -> dict:
    return box_status.image_build_state()


@router.post("/boxes/image-build")
def ops_image_build(body: dict | None = None):
    """Build (or rebuild) the sandbox template image in the background."""
    body = body or {}
    return box_status.start_image_build(force=bool(body.get("force")))


# ── the Files page: a confined browser + reader over ~/.suijin ──────────────
_FILES_LIMIT = 512 * 1024  # the reader's cap — bigger files download, not render


def _fs_root() -> Path:
    return _rt()


def _fs_safe(raw: str) -> Path | None:
    """Resolve a path strictly INSIDE ~/.suijin — no traversal, no symlinks out.
    Empty means the root itself."""
    raw = str(raw or "").strip()
    if not raw:
        return _fs_root()
    if ".." in raw:
        return None
    candidate = Path(raw)
    path = candidate if candidate.is_absolute() else _fs_root() / candidate
    with contextlib.suppress(OSError, ValueError):
        path = path.resolve()
        root = _fs_root().resolve()
        if path == root or root in path.parents:
            return path
    return None


@router.get("/fs")
def fs_list(path: str = ""):
    folder = _fs_safe(path)
    if folder is None:
        return JSONResponse({"error": "path escapes ~/.suijin"}, status_code=400)
    if not folder.is_dir():
        return JSONResponse({"error": "not a folder"}, status_code=404)
    rows = []
    with contextlib.suppress(OSError):
        for entry in sorted(folder.iterdir(), key=lambda f: (f.is_file(), f.name.lower())):
            if entry.name.startswith("."):
                continue
            try:
                stat = entry.stat()
            except OSError:
                continue
            rows.append(
                {
                    "name": entry.name,
                    "dir": entry.is_dir(),
                    "size": stat.st_size,
                    "mtime": int(stat.st_mtime),
                }
            )
    rel = str(folder.relative_to(_fs_root())) if folder != _fs_root() else ""
    return {"path": rel, "rows": rows[:2000]}


@router.get("/fs/file")
def fs_file(path: str = ""):
    target = _fs_safe(path)
    if target is None:
        return JSONResponse({"error": "path escapes ~/.suijin"}, status_code=400)
    if not target.is_file():
        return JSONResponse({"error": "not a file"}, status_code=404)
    size = target.stat().st_size
    if size > _FILES_LIMIT:
        return JSONResponse(
            {"error": f"{size} bytes — too big to open (cap {int(_FILES_LIMIT / 1024)} KB)"}, status_code=413
        )
    with contextlib.suppress(OSError, UnicodeDecodeError):
        # MASKED LIKE EVERY OTHER DOOR (field 2026-12-06): this route returned raw text —
        # `path=config/.env` served every provider key verbatim and `config/credentials*`
        # the vault raw, while the data hub masks everything it serves. Same rule here.
        from suijin.server.web.data_hub import mask_text

        return {"path": str(target.relative_to(_fs_root())), "text": mask_text(target.read_text(errors="replace"))}
    return JSONResponse({"error": "not readable text"}, status_code=415)


@router.post("/fs/mkdir")
def fs_mkdir(body: dict = Body(default_factory=dict)):
    folder = _fs_safe(str(body.get("path") or ""))
    if folder is None:
        return JSONResponse({"error": "path escapes ~/.suijin"}, status_code=400)
    with contextlib.suppress(OSError):
        folder.mkdir(parents=True, exist_ok=True)
        return {"ok": True}
    return JSONResponse({"error": "could not create"}, status_code=500)


@router.delete("/fs")
def fs_delete(path: str = ""):
    import shutil

    target = _fs_safe(path)
    if target is None or target == _fs_root():
        return JSONResponse({"error": "path escapes ~/.suijin"}, status_code=400)
    try:
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        return {"ok": True}
    except OSError as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
