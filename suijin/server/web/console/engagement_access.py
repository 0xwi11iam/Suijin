"""console_api · engagement_access — moved out of the one file, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

import suijin.server.web.console_api as _facade  # the shared core + state

from fastapi import APIRouter, Body, HTTPException  # noqa: E402,F401
from fastapi.responses import JSONResponse  # noqa: E402,F401

router = APIRouter()  # this domain's routes; assembled into the console router

def _engagement_display_name(target: str, mode: str) -> str:
    """`Immutable #3` — program and the Nth hunt of this program (operator
    2026-12-04; tags dropped 2026-12-10: no VDP/BBP/VRP decorations). Counted from
    the live swarms and the engagement archive; a deleted hunt frees its number."""
    clean = str(target or "").strip()
    program = "General" if not clean or clean.lower() == "general" else _facade._brand_label(clean)
    taken = 0
    with _facade.contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _reg

        ids = [str(row.get("id") or "") for row in _reg.list_swarms()]
        legacy = [p.name for p in (_facade._ws() / "engagements").glob("*") if p.is_dir()]
        for sid in ids + legacy:
            meta = _facade._session_engagement_meta(sid)
            if str(meta.get("target") or "").strip().lower() == clean.lower() and str(meta.get("mode") or "").strip().lower() == str(mode or "").lower():
                taken += 1
    return f"{program} #{taken + 1}"

def _engagement_record(name: str) -> dict:
    d = _facade._eng_dir(name)
    stat = d.stat() if d.exists() else None
    display = name
    meta = _facade._session_engagement_meta(name)
    display = str(meta.get("name") or name)
    with _facade.contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _reg
        swarm = d / "swarm.json"
        if swarm.exists():
            data = _facade.json.loads(swarm.read_text())
            display = str(data.get("title") or data.get("name") or name)
        else:
            data = _reg.load(name) or {}
            display = str(data.get("title") or display)
    return {
        "id": name, "name": display, "description": "", "notes": "",
        "scanIds": [], "createdAt": _facade._now_iso(),
        # WHAT THE SESSION IS (Beta 2026-12-14: the dev console's sessions verb printed
        # every row as `(?)` because these records carried no kind). ONE opinion with
        # the sidebar's (_session_kind: chat | engagement, a swarm's desk row says swarm).
        "kind": _facade._session_kind(meta),
        "updatedAt": _facade._now_iso() if not stat else _facade.time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", _facade.time.gmtime(stat.st_mtime)),
        "revision": 1,
    }

@router.get("/api/engagements")
def engagements_list():
    root = _facade._ws() / "engagements"
    names = {p.name for p in root.iterdir() if p.is_dir()} if root.exists() else set()
    with _facade.contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _reg
        names.update(str(row.get("id")) for row in _reg.list_swarms() if row.get("id"))
    return {"engagements": [_facade._engagement_record(n) for n in sorted(names)]}

@router.post("/api/engagements")
def engagements_create(body: dict = Body(default={})):
    name = _facade._slug(body.get("name") or "")
    display = str(body.get("name") or "").strip() or name
    d = _facade._eng_dir(name)
    (d / "reports").mkdir(parents=True, exist_ok=True)
    (d / "inbox").mkdir(parents=True, exist_ok=True)  # the prompt names this folder; it must exist
    (d / "engagement.json").write_text(_facade.json.dumps({
        "name": display, "description": str(body.get("description") or ""),
        "createdAt": _facade._now_iso(), "revision": 1,
    }, indent=2))
    return {"engagement": _facade._engagement_record(name)}

@router.get("/api/engagements/{name}/report")
def engagement_report(name: str):
    fs = _facade._findings(name)
    intents = _facade._intents(name)
    groups = []
    for f in fs:
        g = _facade._finding_group(f)
        fp = g["fingerprint"]
        groups.append({
            "key": fp, "fingerprint": fp, "reviewStatus": "unreviewed",
            "occurrences": [{"scanId": f["agent"] or "hunt", "findingId": f["id"],
                             "finding": {"id": f["id"], "title": f["title"],
                                         "severity": f["severity"], "status": f["status"],
                                         "category": "", "description": f["title"],
                                         "fingerprint": fp,
                                         "evidenceRequest": "", "evidenceResponse": "",
                                         "timestamp": int(f["ts"] * 1000)}}],
        })
    scans = [{
        "id": str(i.get("id") or ""), "target": (i.get("title") or "")[:120],
        "status": i.get("state") or "open",
        "startedAt": _facade.time.strftime("%Y-%m-%dT%H:%M:%SZ", _facade.time.gmtime(float(i.get("created_at") or 0))),
        "completedAt": None, "durationMs": None,
    } for i in intents]
    rec = _facade._engagement_record(name)
    verified = sum(1 for g in groups if g["occurrences"] and g["occurrences"][0]["finding"]["status"] == "verified")
    rejected = sum(1 for g in groups if g["occurrences"] and g["occurrences"][0]["finding"]["status"] == "false_positive")
    return {
        "schemaVersion": 1, "engagement": rec,
        "coverage": {"scanIds": [s["id"] for s in scans], "kind": "selected-retained-scans"},
        "scans": scans, "findingGroups": groups,
        "summary": {"scanCount": len(scans), "findingCount": len(fs),
                    "uniqueFindingCount": len(groups), "verified": verified,
                    "rejected": rejected,
                    "unreviewed": len(groups) - verified - rejected},
    }

@router.post("/api/console/saved/{session_id}/resume")
def saved_resume(session_id: str, body: dict = Body(default={})):
    return {"session": _facade._desk_session(session_id)}

@router.get("/api/console/saved/{session_id}")
def saved_one(session_id: str):
    return {"session": {**_facade._desk_session(session_id), "archived": False}}

@router.delete("/api/console/saved/{session_id}")
def saved_delete(session_id: str):
    """The sidebar trash hits this path for saved rows — same delete as
    live: hard-stop agents, remove rows, drop the chat."""
    return _facade.session_close(session_id)


__all__ = ['_engagement_display_name', '_engagement_record', 'engagement_report', 'engagements_create', 'engagements_list', 'saved_delete', 'saved_one', 'saved_resume']
