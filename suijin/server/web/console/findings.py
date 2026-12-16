"""console_api · findings — moved out of the one file, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

import suijin.server.web.console_api as _facade  # the shared core + state

from fastapi import APIRouter, Body, HTTPException  # noqa: E402,F401
from fastapi.responses import JSONResponse  # noqa: E402,F401

router = APIRouter()  # this domain's routes; assembled into the console router

def _finding_evidence(rec: dict) -> list[str]:
    db_path = _facade._swarm_db()
    if not db_path.is_file():
        return []  # a fresh home: no db, no evidence rows — honest empty, not a crash
    db = _facade.sqlite3.connect(str(db_path), timeout=5)
    try:
        row = db.execute(
            "SELECT evidence_paths,description_md FROM findings_v2 "
            "WHERE engagement=? AND (legacy_id=? OR title LIKE ?) LIMIT 1",
            (rec.get("engagement") or "", rec.get("expId") or "", f"%{str(rec.get('title') or '')[:40]}%"),
        ).fetchone()
    except _facade.sqlite3.Error:
        row = None
    finally:
        db.close()
    out: list[str] = []
    if row and row[0]:
        with _facade.contextlib.suppress(Exception):
            out = [str(p) for p in _facade.json.loads(row[0]) if p]
    return out

@router.post("/api/findings/{finding_id}/submission-report")
def finding_submission_report(finding_id: str, body: dict = Body(default={})):
    platform = str(body.get("platform") or "other").strip().lower()
    if platform not in ("hackerone", "bugcrowd", "intigriti", "other"):
        return JSONResponse({"error": "unknown platform"}, status_code=400)
    try:
        return _facade._write_submission_report(finding_id, platform)
    except KeyError:
        return JSONResponse({"error": "finding not found"}, status_code=404)

@router.get("/api/findings/{finding_id}/explain-prompt")
def finding_explain_prompt(finding_id: str):
    try:
        rec, catalog, evidence = _facade._explain_context(finding_id)
        return {"prompt": _facade._explain_prompt(rec, catalog, evidence)}
    except KeyError:
        return JSONResponse({"error": "finding not found"}, status_code=404)

@router.post("/api/findings/{finding_id}/explain")
def finding_explain(finding_id: str):
    try:
        return _facade._write_explain_report(finding_id)
    except KeyError:
        return JSONResponse({"error": "finding not found"}, status_code=404)
    except Exception as exc:  # noqa: BLE001 — surface the leader model's real error
        return JSONResponse({"error": str(exc)}, status_code=502)

def _finding_description(f: dict) -> str:
    """The full operator-facing description, not the title.

    findings_v2 carries the multi-paragraph description written by the
    agent; fall back to the catalog, then the title for old rows."""
    engagement = f.get("engagement") or ""
    if engagement:
        db_path = _facade._swarm_db()
        if not db_path.is_file():
            row = None  # a fresh home: no db, no stored description — fall through to the title
        else:
            db = _facade.sqlite3.connect(str(db_path), timeout=5)
            try:
                row = db.execute(
                    "SELECT description_md FROM findings_v2 WHERE engagement=? "
                    "AND (legacy_id=? OR title LIKE ?) LIMIT 1",
                    (engagement, f.get("expId") or "", f"%{str(f.get('title') or '')[:40]}%"),
                ).fetchone()
            except _facade.sqlite3.Error:
                row = None
            finally:
                db.close()
        if row and str(row[0] or "").strip():
            return str(row[0]).strip()
    catalog = _facade._catalog_entry_for(f)
    if catalog and catalog.get("description"):
        return str(catalog["description"]).strip()
    return str(f.get("title") or "")

def _finding_location(f: dict) -> str:
    """Operator-facing location: host + endpoint path, never the internal
    engagement slug or the generic 'finding' word."""
    target = str(f.get("target") or "")
    host = _facade.re.sub(r"^[a-z]+://", "", target).split("/")[0]
    haystack = " ".join(str(x or "") for x in (f.get("title"), _facade._finding_description(f)))
    path = ""
    for candidate in _facade.re.findall(r"(?<![\w.])/[A-Za-z0-9._~!$&'()*+,;=:@%/-]+", haystack):
        if len(candidate) > 1 and candidate not in ("/", "//"):
            path = candidate
            break
    if not host:
        return path
    return f"{host}{path}" if path else host

def _finding_group(f: dict) -> dict:
    fp = _facade.re.sub(r"[^a-z0-9]+", "-", (f["title"] or "finding").lower())[:60]
    triage = _facade._ledger("triage").get(fp) or {}
    impact = _facade._ledger("impact").get(f["id"])
    workflow_ledger = _facade._ledger("workflow").get(fp) or {}
    engagement = f.get("engagement") or ""
    chat_title = _facade._engagement_record(engagement).get("name") if engagement else ""
    audit_path = str(_facade._eng_dir(engagement) / "events.jsonl") if engagement else ""
    try:
        from suijin.server.tools.lib.submission_report import defaults as _sub_defaults

        _catalog = _facade._catalog_entry_for(f)
        _meta = _sub_defaults(
            (_catalog or {}).get("class") or "", f.get("title") or "",
            f.get("target") or (_catalog or {}).get("target") or "",
        )
        impact, remediation = _meta["impact"], _meta["remediation"]
    except Exception:  # noqa: BLE001 — display detail must never break the API
        impact = remediation = ""
    rec = {
        "id": f["id"], "scanId": f["agent"], "title": f["title"],
        "description": _facade._finding_description(f), "severity": f["severity"], "category": "finding",
        "status": f["status"], "fingerprint": fp,
        "expId": f.get("expId") or "", "cvssScore": f.get("cvssScore"),
        "engagement": engagement, "target": f.get("target") or "",
        "location": _facade._finding_location(f),
        "impact": impact, "remediation": remediation,
        "chatId": engagement, "chatTitle": chat_title, "auditPath": audit_path,
        "triageStatus": triage.get("triageStatus") or "new",
        "triageNote": triage.get("triageNote") or "",
        "impactAssessment": impact,
        "workflowStatus": workflow_ledger.get("workflowStatus") or "in_progress",
        "workflowAssignee": workflow_ledger.get("workflowAssignee") or f["agent"],
        "timestamp": f["ts"], "score": None, "confidence": None,
        "evidenceRequest": "", "evidenceResponse": "",
    }
    return {"fingerprint": fp, "latest": rec, "count": 1, "scanCount": 1,
            "sourceScanIds": [], "workflow": _facade._workflow(f)}

@router.post("/api/finding-family/{fingerprint}/triage")
def finding_family_triage(fingerprint: str, body: dict = Body(default={})):
    status = str(body.get("triageStatus") or "").strip()
    if status not in ("new", "accepted", "suppressed"):
        return JSONResponse({"error": "triageStatus must be new|accepted|suppressed"}, status_code=400)
    ledger = _facade._ledger("triage")
    ledger[fingerprint] = {"triageStatus": status,
                           "triageNote": str(body.get("triageNote") or "")[:2000],
                           "triagedAt": _facade._now_iso()}
    _facade._ledger_save("triage", ledger)
    return {"ok": True}

@router.post("/api/finding-family/{fingerprint}/workflow")
def finding_family_workflow(fingerprint: str, body: dict = Body(default={})):
    status = str(body.get("workflowStatus") or "").strip()
    if status and status not in ("todo", "in_progress", "blocked", "done"):
        return JSONResponse({"error": "unknown workflowStatus"}, status_code=400)
    ledger = _facade._ledger("workflow")
    cur = dict(ledger.get(fingerprint) or {})
    cur["workflowStatus"] = status or cur.get("workflowStatus") or "in_progress"
    cur["workflowAssignee"] = str(body.get("workflowAssignee") or "").strip()[:120] or cur.get("workflowAssignee")
    cur["workflowUpdatedAt"] = _facade._now_iso()
    ledger[fingerprint] = cur
    _facade._ledger_save("workflow", ledger)
    return {"ok": True}

@router.get("/api/findings/export")
def findings_export(ids: str = ""):
    """Download findings as JSONL (ids: comma-separated, or all)."""
    from fastapi import Response as _FastapiResponse

    want = {x for x in ids.split(",") if x} if ids else None
    rows = []
    for f in _facade._findings():
        if want is not None and f["id"] not in want:
            continue
        g = _facade._finding_group(f)
        rows.append(g["latest"])
    body = "\n".join(_facade.json.dumps(r, default=str) for r in rows)
    return _FastapiResponse(content=body, media_type="application/x-ndjson",
                            headers={"Content-Disposition": "attachment; filename=findings.jsonl"})

@router.get("/api/finding-family/{fingerprint}")
def finding_family(fingerprint: str):
    for f in _facade._findings():
        if _facade._finding_group(f)["fingerprint"] == fingerprint:
            g = _facade._finding_group(f)
            return {"consoleCommand": "suijin ledger", "fingerprint": fingerprint,
                    "case": None, "latest": g["latest"], "rows": [g["latest"]],
                    "workflow": g["workflow"], "workItems": [], "artifacts": []}
    return JSONResponse({"error": "not found"}, status_code=404)


__all__ = ['_finding_description', '_finding_evidence', '_finding_group', '_finding_location', 'finding_explain', 'finding_explain_prompt', 'finding_family', 'finding_family_triage', 'finding_family_workflow', 'finding_submission_report', 'findings_export']
