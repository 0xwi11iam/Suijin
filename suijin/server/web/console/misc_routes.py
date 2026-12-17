"""console_api · misc_routes — moved out of the one file, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import sqlite3
import subprocess

from fastapi import APIRouter, Body, HTTPException  # noqa: E402,F401
from fastapi.responses import JSONResponse  # noqa: E402,F401

import suijin.server.web.console_api as _facade  # the shared core + state

router = APIRouter()  # this domain's routes; assembled into the console router

def _config_path() -> _facade.Path:
    # THE config-file path opinion lives in config_loader (rule 4): SUIJIN_CONFIG
    # overrides must steer writers too, or writes land in a file no reader opens
    # (Beta retest5: every Settings PATCH silently dropped on the QA instance).
    from suijin.modules.platform.lib.config_loader import CONFIG_PATH

    return _facade.Path(CONFIG_PATH)

def _coordinator_log_hint() -> str:
    """Last line of THIS home's swarm-coordinator log — the failed-hunt hint.

    THE WORKSPACE OPINION (QA isolation, 2026-12-13): logs_dir() follows the
    SUIJIN_WORKSPACE override, so a QA instance reads its own coordinator log —
    the old Path.home() default leaked the operator's real log into the QA
    error message. Empty string when there is no log; callers render nothing."""
    with _facade.contextlib.suppress(Exception):
        from suijin.server.platform.lib.workspace import logs_dir

        log = logs_dir() / "swarm-coordinator.log"
        lines = log.read_text(errors="replace").strip().splitlines()
        if lines:
            return lines[-1]
    return ""

def _active_model_id(cfg: dict) -> str:
    """The model the operator actually configured — never a guessed literal.

    Three surfaces used to fall back to "glm-5.3" (audit 2026-12-02), so the
    Models page reported a Z.ai model as running while the composer showed a
    different provider's. Empty means "nothing configured", which the UI can
    state honestly instead of inventing an id.
    """
    with _facade.contextlib.suppress(Exception):
        from suijin.modules.platform.lib.config_loader import active_model

        return str(active_model(cfg or {}) or "")
    return ""

def _slug(title: str) -> str:
    s = _facade.re.sub(r"[^a-z0-9]+", "-", str(title or "hunt").lower()).strip("-")
    return (s or "hunt")[:48]

def _safe_display(text: str, cap: int = _facade.TITLE_CAP) -> str:
    """A name as written, cleaned only for mechanical safety.

    NAMING CLEANUP (operator 2026-12-16, "ZERO hardcoded naming rules, let AI do
    it with full knowledge"): this used to cut the text at its first sentence or
    clause and squeeze it to 64 chars — a SEMANTIC rule that overrode what the AI
    wrote. Now the one documented sanitizer (platform/lib/naming) keeps only what
    a filesystem cannot carry, plus an explicit length cap."""
    from suijin.server.platform.lib import naming

    return naming.safe_name(text, cap=cap)

def _db_retry(fn, retries=3, delay=0.5):
    """Retry a DB operation on lock (the coordinator writes heavily)."""
    import time as _t
    for i in range(retries):
        try:
            return fn()
        except Exception as e:
            if "locked" in str(e).lower() and i < retries - 1:
                _t.sleep(delay)
            else:
                raise
    return fn()

def _db():
    """swarm.db connection (read-only intent)."""
    with _facade.contextlib.suppress(Exception):
        conn = sqlite3.connect(str(_facade._swarm_db()), timeout=3)
        conn.row_factory = sqlite3.Row
        return conn
    return None








def _explain_context(finding_id: str) -> tuple[dict, dict, list[str]]:
    rec = next((f for f in _facade._findings() if str(f.get("id")) == str(finding_id)), None)
    if not rec:
        raise KeyError(finding_id)
    catalog = _facade._catalog_entry_for(rec) or {}
    evidence = _facade._finding_evidence(rec)
    return rec, catalog, evidence









def _real_target(meta: dict) -> str:
    """The target a session is ABOUT: the explicit one, FULL STOP (operator 2026-12-06,
    "always general, let agent decide"). The old host-in-its-text heuristic WAS the
    auto-homing — a session whose agent never named it has no target and files under
    General, no matter what domains the mission text mentions."""
    return str((meta or {}).get("target") or (meta or {}).get("scope") or "").strip()


def _journal_tail(path: _facade.Path, max_bytes: int = 32768) -> list[dict]:
    """The last records of a journal without reading the whole file (a long hunt writes a lot)."""
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            handle.seek(max(0, size - max_bytes))
            data = handle.read()
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    if size > max_bytes and lines:
        lines = lines[1:]  # the first line arrived cut
    out = []
    for line in lines:
        with _facade.contextlib.suppress(Exception):
            record = _facade.json.loads(line)
            if isinstance(record, dict):
                out.append(record)
    return out

def _epoch_ms(stamp) -> int:
    """A journal's UTC stamp as milliseconds since the epoch (a worker turn's `ts`)."""
    text = str(stamp or "").strip()
    with _facade.contextlib.suppress(Exception):
        if text:
            import calendar

            return calendar.timegm(_facade.time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")) * 1000
    return int(_facade.time.time() * 1000)



def _usage() -> dict:
    with _facade.contextlib.suppress(Exception):
        from suijin.server.providers.lib import get_usage

        u = get_usage()
        return {"inputTokens": int(u.get("input_tokens") or 0),
                "outputTokens": int(u.get("output_tokens") or 0),
                "costUsd": float(u.get("cost_usd") or 0)}
    return {"inputTokens": 0, "outputTokens": 0}

def _wire_model(model: str, provider: str = "") -> str:
    """The id models.dev indexes: no provider prefix, no ":variant" suffix (operator 2026-12-03:
    "remove the :free, some providers do that — anything with : on the end is sanitised").
    "numes:deepseek/deepseek-v4.1-flash:free" → "deepseek/deepseek-v4.1-flash"."""
    wire = str(model or "").strip()
    if ":" in wire:
        head, rest = wire.split(":", 1)
        key = _facade._provider_key(head)
        if key and rest:
            provider = provider or key
            wire = rest
    # trailing variant, whatever it is ("free", "latest", "beta"…) — never part of the id
    if ":" in wire:
        wire = wire.rsplit(":", 1)[0].strip() or wire
    if "/" in wire and not provider:
        head, rest = wire.split("/", 1)
        if _facade._provider_key(head) and rest:
            wire = rest
        provider = _facade._provider_key(head) or provider
    return wire




def _prime_ring(session: str) -> None:
    """First touch of a session: load history into the ring with
    monotonic sequences so cursors work from zero."""
    if session in _facade._seqs:
        return
    with _facade._ring_lock:
        if session in _facade._seqs:
            return
        _facade._seqs[session] = 0
        _facade._event_offsets[session] = (_facade._eng_dir(session) / "events.jsonl").stat().st_size if (_facade._eng_dir(session) / "events.jsonl").exists() else 0
        for payload in _facade._shape_events(session, _facade._ev_records(session)):
            n = _facade._seqs[session] + 1
            _facade._seqs[session] = n
            payload["sequence"] = n
            # Through the ceilings like every other ring write — priming a tail full of
            # large tool outputs used to load ~400 MB past any ceiling (22 GB leak path).
            _facade._ring_push_locked(session, payload)



def _descriptor() -> dict:
    return {
        "id": "local", "name": "Suijin", "transport": "local",
        "status": "connected",
        "protocolVersion": 1, "capabilities": _facade._CAPS,
        "platform": {"os": "darwin", "pathStyle": "posix"},
    }

@router.get("/api/backends")
def backends():
    return {"backends": [_facade._descriptor()]}

@router.get("/api/backends/{backend_id}/handshake")
def handshake(backend_id: str):
    d = _facade._descriptor()
    return {"backend": d, "handshake": {
        "protocolVersion": 1, "engineId": "local", "capabilities": _facade._CAPS,
        "platform": d["platform"], "serverInstanceId": "suijin",
    }}





def _ledger_save(name: str, data: dict) -> None:
    p = _facade._ws() / "config" / f"finding_{name}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(_facade.json.dumps(data, indent=1))
    tmp.replace(p)





@router.get("/api/work")
def work():
    """RunRecord[] — the Runs page list (intents as runs)."""
    out = []
    for i in _facade._intents()[:100]:
        state = (i.get("state") or "open").lower()
        status = {"running": "running", "done": "completed", "blocked": "blocked",
                  "exhausted": "failed", "open": "queued"}.get(state, state)
        started = float(i.get("created_at") or _facade.time.time())
        title = (i.get("title") or "")[:120]
        out.append({
            "id": str(i.get("id") or ""), "kind": "scan", "title": title,
            "target": title, "status": status,
            "createdAt": _facade.time.strftime("%Y-%m-%dT%H:%M:%SZ", _facade.time.gmtime(started)),
            "updatedAt": _facade.time.strftime("%Y-%m-%dT%H:%M:%SZ", _facade.time.gmtime(started)),
            "conversation": None, "native": {"scanIds": []},
        })
    return out


@router.get("/api/findings/{finding_id}/impact-assessment")
def impact_assessment_get(finding_id: str):
    return {"findingId": finding_id, "impactAssessment": _facade._ledger("impact").get(finding_id)}

@router.post("/api/findings/{finding_id}/impact-assessment")
def impact_assessment_set(finding_id: str, body: dict = Body(default={})):
    assessment = body.get("impactAssessment") if isinstance(body.get("impactAssessment"), dict) else body
    if not isinstance(assessment, dict):
        return JSONResponse({"error": "body must be an impact assessment object"}, status_code=400)
    ledger = _facade._ledger("impact")
    ledger[finding_id] = assessment
    _facade._ledger_save("impact", ledger)
    return {"findingId": finding_id, "impactAssessment": assessment}

@router.delete("/api/findings/{finding_id}/impact-assessment")
def impact_assessment_clear(finding_id: str):
    ledger = _facade._ledger("impact")
    ledger.pop(finding_id, None)
    _facade._ledger_save("impact", ledger)
    return {"findingId": finding_id, "impactAssessment": None}


def _forget(store, key) -> None:
    with _facade.contextlib.suppress(KeyError):
        store.pop(key)


def _clean_chat_title(text: str) -> str:
    """A model-proposed chat title, made safe to persist: whitespace collapsed,
    control characters dropped, a URL is not a title (the chat's own target field
    carries that), capped at 60. Empty when nothing usable survives."""
    t = "".join(ch if (ch.isprintable() or ch in "\n\t ") else " " for ch in str(text or ""))
    t = " ".join(t.split())
    if _facade.re.match(r"^(?:https?://|www\.)\S+$", t, _facade.re.I):
        return ""
    return t[:60]



@router.get("/watch/{session_id}")
def watch_page(session_id: str):
    """The recorded surface for the engagement screen recorder."""
    from fastapi.responses import HTMLResponse

    return HTMLResponse(_facade._WATCH_HTML)

def _recording_dir(session_id: str) -> _facade.Path:
    """Where this engagement's screen recording lives — inside the folder the
    hunt actually creates (the registry's swarm folder, else the legacy dir)."""
    # Field 2026-12-06: `registry` was never imported here — both branches
    # NameError'd and the falls through to the legacy dir masked it.
    from suijin.server.swarm import registry

    try:
        for path in registry.all_swarms():
            if path.parent.name == session_id or path.stem == session_id:
                return path / "recording"
    except Exception:
        pass
    try:
        return _facade._eng_dir(session_id) / "recording"
    except Exception:
        return registry.targets_root() / "general" / "swarms" / session_id / "recording"

def _spawn_recorder(session_id: str) -> None:
    """Start the screen recorder for a live engagement (a frame every 0.5 s → webm)."""
    out = _facade._recording_dir(session_id)
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault("PYTHONPATH", str(_facade._REPO_ROOT))
    # the child keeps its own descriptor; open only for the spawn, then close
    with open(out / "recorder.log", "w") as log_fh:
        subprocess.Popen(
            [_facade.sys.executable, "-u", str(_facade._REPO_ROOT / "suijin" / "server" / "web" / "watch_recorder.py"),
             session_id, str(out)],
            stdout=log_fh, stderr=subprocess.STDOUT,
            env=env, start_new_session=True)

def _kill_recorder(session_id: str) -> None:
    out = _facade._recording_dir(session_id)
    pids = out / "recorder.pid"
    try:
        os.kill(int(pids.read_text().strip()), 15)
    except Exception:
        subprocess.run(["pkill", "-f", f"watch_recorder.py {session_id}"], check=False)

def _leader_swarm_id(session: str) -> str:
    return session[len("leader-"):] if str(session).startswith("leader-") else ""

def _swarm_member_ids(swarm_id: str) -> list[str]:
    """The swarm's member identities: its agents/ folders (the registry's list)
    plus any agent row the coordinator has registered (a live spawn)."""
    from suijin.server.swarm import registry as _reg

    members: set[str] = set()
    folder = _reg.find_folder(swarm_id)
    if folder is not None and (folder / "agents").is_dir():
        members.update(p.name for p in (folder / "agents").iterdir() if p.is_dir())
    with _facade.contextlib.suppress(Exception):
        conn = sqlite3.connect(str(_facade._swarm_db()), timeout=5)
        try:
            members.update(str(r[0]) for r in conn.execute("SELECT id FROM agents WHERE swarm = ?", (swarm_id,)))
        finally:
            conn.close()
    return sorted(members)


def _open_intents_summary(swarm_id: str) -> dict:
    import sqlite3 as _sq3

    counts = {"open": 0, "running": 0}
    with _facade.contextlib.suppress(Exception):
        conn = _sq3.connect(str(_facade._swarm_db()), timeout=5)
        try:
            for state, n in conn.execute(
                "SELECT state, COUNT(*) FROM intents WHERE swarm = ? AND state IN ('open', 'running') GROUP BY state",
                (swarm_id,),
            ).fetchall():
                counts[str(state)] = int(n)
        finally:
            conn.close()
    return counts

def record_error_note(session: str, text: str) -> None:
    """A VISIBLE failure (field 2026-12-08): errors land in the journal AND the ring
    so the console renders them — a turn that dies never dies quietly."""
    log = _facade._chat_log(session)
    write = _facade._chat_recorder(session, log)
    write("assistant.message", content=str(text or "")[:400], phase="error")
    # an INTERRUPTION, not a provider failure: the card says "Interrupted" with no retry
    _facade._emit(session, {"type": "error", "message": str(text or "")[:400], "interrupted": True})

@router.post("/api/console/sessions/{session_id}/workers/stop")
def workers_stop_all(session_id: str):
    """PAUSE every sub-agent of this swarm (the agents panel's stop).
    Stop is a pause now — agents hold between turns and resume on /resume."""
    _facade._publish("/cmd/pause", {"swarm": session_id})
    workers = _facade._worker_list(session_id)
    for w in workers:
        _facade._publish("/cmd/pause", {"agent": w["id"]})
        # stream the pause INTO the transcript so the panel updates live
        _facade._emit(session_id, {"type": "worker", "worker": {**w, "status": "parked"}})
    with _facade.contextlib.suppress(Exception):
        db = sqlite3.connect(str(_facade._swarm_db()), timeout=5)
        db.execute("UPDATE agents SET status = 'paused' WHERE swarm = ?", (session_id,))
        db.commit()
        db.close()
    _facade._emit(session_id, {"type": "notice", "text": "pause requested for all sub-agents"})
    return {"session": _facade._desk_session(session_id)}

def _mirror_swarm_status(session_id: str, status: str, only_paused: bool = False) -> str:
    """Mirror a pause/resume/stop into the agents roster. Returns "" or the reason it failed.

    The roster row is what the console reads back, so a failed mirror used to leave the
    page showing the old state while the notice claimed the action happened. The bus
    command still goes out either way; the failure rides the notice."""
    try:
        db = sqlite3.connect(str(_facade._swarm_db()), timeout=5)
        try:
            if only_paused:
                db.execute("UPDATE agents SET status = ? WHERE swarm = ? AND status = 'paused'", (status, session_id))
            else:
                db.execute("UPDATE agents SET status = ? WHERE swarm = ?", (status, session_id))
            db.commit()
        finally:
            db.close()
        return ""
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {str(e)[:120]}"

def _bus_addr_direct():
    with _facade.contextlib.suppress(Exception):
        from suijin.server.mesh.bus import discover_bus

        return discover_bus()
    return None

def _prune_engagement(session_id: str) -> None:
    """A deleted chat leaves nothing of value on disk.

    With no finding and no exploit referencing the engagement, its whole folder
    goes — audit trail, agent sandbox, reports. A folder that does hold evidence
    stays (findings point at its events.jsonl), minus the disposable sandbox.
    The coordinator's own scratch folder is never touched.
    """
    if session_id in ("default", "", "_default"):
        return
    eng = _facade._eng_dir(session_id)
    if not eng.is_dir():
        return
    if (eng / "engagement.json").is_file():
        return  # its metadata is there: the engagement is alive (the same title may have been made again)
    evidence = False
    db_path = _facade._swarm_db()
    if not db_path.is_file():
        evidence = False  # a fresh home: no db exists, so no findings rows exist anywhere
    else:
        # A db that cannot be OPENED is a real failure on state-changing code: it
        # propagates and the caller reports it — the folder stays until the
        # no-evidence check has actually run (rule 2, devconsole-bugs 2026-12-14).
        db = sqlite3.connect(str(db_path), timeout=5)
        try:
            for table in ("findings", "findings_v2"):
                try:
                    if db.execute(f"SELECT 1 FROM {table} WHERE engagement = ? LIMIT 1", (session_id,)).fetchone():
                        evidence = True
                except sqlite3.Error:
                    pass  # table absent on this install
        finally:
            db.close()
    exploits = eng / "exploits"
    if exploits.is_dir() and any(exploits.iterdir()):
        evidence = True
    if evidence:
        shutil.rmtree(eng / "home", ignore_errors=True)
    else:
        shutil.rmtree(eng, ignore_errors=True)

@router.post("/api/console/sessions/{session_id}/workers/{worker_id}/stop")
def worker_stop(session_id: str, worker_id: str):
    """Pause one sub-agent. Stop is a pause now; Delete removes it."""
    _facade._publish("/cmd/pause", {"agent": worker_id})
    with _facade.contextlib.suppress(Exception):
        db = sqlite3.connect(str(_facade._swarm_db()), timeout=5)
        db.execute("UPDATE agents SET status = 'paused' WHERE id = ?", (worker_id,))
        db.commit()
        db.close()
    return {"ok": True}

def _zai_configured() -> bool:
    if os.environ.get("ZAI_API_KEY"):
        return True
    # the runtime .env lives in the CONFIG dir (~/.suijin/config/.env —
    # what load_env() reads); the package-dir .env is the fallback
    for candidate in (_facade._env_write_path(),
                      _facade.Path(__file__).resolve().parents[3] / ".env",
                      _facade.Path(__file__).resolve().parents[2] / ".env"):
        with _facade.contextlib.suppress(Exception):
            if "ZAI_API_KEY=" in candidate.read_text():
                return True
    return False

def _store_verify_result(key: str, result: dict) -> None:
    import time as _t

    _facade._verify_results[str(key)] = {"ok": bool(result.get("ok")),
                                 "status": result.get("status"),
                                 "error": str(result.get("error") or "")[:200],
                                 "at": _t.time()}

def _cached_diagnostics(provider_id: str, configured: bool) -> dict:
    """Diagnostics overlaying the last persisted verify result (if fresh)."""
    import time as _t

    entry = _facade._verify_results.get(provider_id)
    if entry and _t.time() - entry.get("at", 0) < _facade._VERIFY_TTL_S:
        return _facade._provider_diagnostics(configured, verified=entry["ok"],
                                     status=entry.get("status"), error=entry.get("error"))
    return _facade._provider_diagnostics(configured)

def _env_write_path():
    """The .env the key writers must touch: config_loader.ENV_PATH (SUIJIN_ENV-aware) —
    the same file env_key() reads. Writers never build their own path (Beta retest5)."""
    from suijin.modules.platform.lib.config_loader import ENV_PATH

    return _facade.Path(ENV_PATH)

def _custom_provider_name(raw: str) -> str:
    """A provider name as an id: [a-z0-9_-], the sanitization the custom
    card promises. "custom" is the card's placeholder, not a name; anything
    that sanitizes to nothing or to "custom" is unnamed."""
    name = _facade.re.sub(r"[^a-z0-9_-]+", "-", str(raw or "").strip().lower()).strip("-")
    return "" if name == "custom" else name[:64]

def _save_custom_provider_entry(name: str, entry: dict) -> None:
    """Merge one entry into config['custom_providers'] (replacing the entry
    with the same name) and write config.json. The list is what
    resolve_dynamic_provider reads at call time, so a connect is live."""
    import json as _jx

    from suijin.modules.platform.lib.config_loader import CONFIG_PATH

    cfg = _facade.load_config_safe()
    entries = [e for e in (cfg.get("custom_providers") or []) if str(e.get("name", "")).strip() != name]
    entries.append({"name": name, **{k: v for k, v in entry.items() if str(v).strip()}})
    cfg["custom_providers"] = entries
    CONFIG_PATH.write_text(_jx.dumps(cfg, indent=2))

@router.post("/api/control/start-daemon")
def start_daemon(body: dict = Body(default={})):
    """The dashboard's Start engine — bring the coordinator up from this tree.

    Shared with the hunt's cold start and `swarm init`, so all three start the coordinator the
    same way: this interpreter's code, logging inside the runtime root, and reported as started
    only once it actually answers.
    """
    from suijin.server.swarm.lifecycle import start_coordinator

    started = bool(_facade._bus()) or start_coordinator()
    return {"ok": True, "pid": None, "label": "suijin coordinator", "started": started}





@router.get("/api/console/project")
def project(path: str = ""):
    return {"path": path or "suijin", "name": "Suijin",
            "git": {"branch": None, "dirty": False, "root": None, "error": None}}




@router.get("/api/console/checks")
def console_checks():
    return {"project": "suijin", "checks": []}

@router.get("/api/console/learning")
def console_learning():
    return {"events": [], "knowledge": [], "improvements": []}


def _url_host(node_id: str) -> str:
    m = _facade.re.match(r"^[a-z]+://([^/?#]+)", node_id, _facade.re.I)
    return m.group(1).lower() if m else ""


def _node_kind(node_id: str, host: str = "") -> str:
    nid = node_id.strip().lower()
    h = (host or nid).lower()
    if nid == "methodology" or nid.endswith("methodology") or "architecture" in nid or " ordering" in nid:
        return "methodology"
    if nid.startswith("auto-agent") or _facade.re.search(r"agent-[0-9a-f]{4}", nid):
        return "agent"
    if _facade._PRIVATE_IP.match(h) or any(h == n or h.endswith(n) for n in _facade._INTERNAL_NAMES):
        return "internal"
    if _facade.re.match(r"^[a-z]+://", node_id, _facade.re.I):
        return "url"
    if ":" in nid and _facade.re.match(r"^[\d.:]+$", nid):
        return "internal"
    return "external"



@router.get("/api/console/service-plugins")
def service_plugins():
    items = [{
        "id": p["id"], "name": p["name"], "description": p["description"],
        "category": "suijin", "configured": True, "enabled": p["loaded"],
        "icon": p.get("icon") or "",
        "tools": [], "values": {}, "testedAt": None,
    } for p in _facade._module_items()]
    return {"items": items, "executionProfile": "local"}

@router.patch("/api/console/service-plugins/{module_id}")
def service_plugin_toggle(module_id: str, body: dict = Body(default={})):
    """The integrations-tab switch is REAL: enable/disable via the module
    manager (core tier refuses, same as the Plugins tab)."""
    enabled = body.get("enabled")
    return _facade._module_action("enable" if enabled else "disable", module_id)



@router.get("/api/console/execution")
def console_execution():
    return {"configured": True, "runtimeReady": True, "imageApproved": True,
            "platformSupported": True}

def _image_type(data: bytes) -> tuple[str, str] | None:
    """(cache extension, media type) for an image payload, by its bytes — or None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png", "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg", "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp", "image/webp"
    if data[:4] == b"\x00\x00\x01\x00":
        return ".ico", "image/vnd.microsoft.icon"
    head = data[:400].lstrip().lower()
    if b"<svg" in head or head.startswith(b"<?xml"):
        return ".svg", "image/svg+xml"
    return None

def _cached_avatar(cache_key: str, sources: list[str]):
    """Serve an avatar from the workspace cache, fetching the first source that
    answers with an image. No artwork found serves a transparent placeholder —
    never a 404 (a missing icon is a normal state, not an error; open item 9)."""
    import urllib.request

    from fastapi import Response

    cache_dir = _facade._ws() / "cache" / "provider-icons"
    cache_dir.mkdir(parents=True, exist_ok=True)
    headers = {"Cache-Control": "public, max-age=604800"}
    media = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".webp": "image/webp",
        ".svg": "image/svg+xml",
        ".ico": "image/vnd.microsoft.icon",
    }
    for ext, media_type in media.items():
        cached = cache_dir / f"{cache_key}{ext}"
        if cached.exists() and cached.stat().st_size > 50:
            return Response(cached.read_bytes(), media_type=media_type, headers=headers)
    for src in sources:
        try:
            req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = r.read()
            kind = _facade._image_type(data) if len(data) > 50 else None
            if kind:
                (cache_dir / f"{cache_key}{kind[0]}").write_bytes(data)
                return Response(data, media_type=kind[1], headers=headers)
        except Exception:  # noqa: BLE001
            continue
    return Response(_facade._TRANSPARENT_PNG, media_type="image/png", headers=_facade._PLACEHOLDER_HEADERS)

def _effort_for_model(provider: str, model: str, effort: str, cfg: dict) -> str:
    """The effort this model actually accepts (tester bug 2026-12-13): a pick that lands on
    a model whose list refuses the carried effort resets to "" — the model's default —
    instead of persisting an invalid pair. ONE opinion: the session picker and the global
    runtime PATCH both revalidate through here."""
    effort = str(effort or "").strip().lower()
    if not effort:
        return ""
    with _facade.contextlib.suppress(Exception):
        from suijin.server.providers.lib.model_meta import supported_effort_levels

        allowed = supported_effort_levels(provider, model, cfg)
        if allowed and effort not in allowed:
            return ""
    return effort

def _ping_provider(key: str, override: dict | None = None, model: str = "", max_tokens: int = 16) -> dict:
    """Fire ONE tiny real call — the truth about whether a provider works
    right now (key saved ≠ provider up). Shared by Test ping and the
    Diagnostics verifier. Never raises; raw error text is safe to show."""
    import urllib.request

    from suijin.server.providers.lib import _merged_request, provider_override
    from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

    # The frontend lists providers by display id ("z-ai"); the registry and
    # provider catalog use the registry key ("zai"). Normalize so Verify
    # actually reaches the right provider spec (and reads the right key env).
    key = {"z-ai": "zai", "zhipu": "zai"}.get(key, key)

    spec = PROVIDER_REGISTRY.get(key)
    ov = dict(override or provider_override(key) or {})
    if not spec and not ov:
        return {"ok": False, "status": None, "error": f"unknown provider '{key}'"}
    if not spec:
        # custom OpenAI-compatible box — build a minimal spec from the override
        from suijin.server.providers.lib.registry import ProviderSpec

        spec = ProviderSpec(key=key, label=str(ov.get("label") or key),
                            base_url=str(ov.get("baseUrl") or "").rstrip("/"),
                            key_envs=(str((ov.get("auth") or {}).get("keyEnv") or "CUSTOM_API_KEY"),),
                            default_model=str(ov.get("model") or ""))
    cfg = _facade.load_config_safe()
    api_key = _facade._key_value_for(key, spec.key_envs[0] if spec.key_envs else "", ov)
    if not api_key and key not in _facade._LOCAL_PROVIDERS:
        return {"ok": False, "status": None,
                "error": f"{spec.key_envs[0] if spec.key_envs else 'key'} not set — enter the key first"}
    if ov and not spec.key_envs:
        api_key = api_key or ""  # local/anonymous box
    model = str(model or (ov.get("model") if ov else "") or cfg.get(f"{key}_model") or cfg.get("model_1") or spec.default_model or "gpt-3.5-turbo")
    try:
        # {account_id} in a base URL (Cloudflare) resolves from the provider
        # extras; without it the ping can only say what is missing.
        if "{account_id}" in spec.base_url:
            account = str((ov.get("extras") or {}).get("account_id")
                          or (cfg.get("provider_extras") or {}).get(key, {}).get("account_id") or "")
            if not account:
                return {"ok": False, "status": None,
                        "error": "account id not set — add provider_extras.cloudflare.account_id (or the override extras)"}
            spec = dataclasses.replace(spec, base_url=spec.base_url.replace("{account_id}", account))
        url, headers, payload, wire_model = _merged_request(
            spec, cfg, model, [{"role": "user", "content": "ping"}], max_tokens, 0.2, api_key)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "status": None, "error": f"{type(e).__name__}: {str(e)[:160]}"}
    try:
        req = urllib.request.Request(url, data=_facade.json.dumps(payload).encode(),
                                     headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=30) as r:
            data = _facade.json.loads(r.read().decode())
        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        return {"ok": True, "status": 200, "url": url,
                "reply": str(msg.get("content") or msg.get("reasoning_content") or msg.get("reasoning") or "(empty)")[:200],
                "model": wire_model}
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")[:300]
        return {"ok": False, "status": e.code, "url": url, "error": raw}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "status": None, "url": url, "error": f"{type(e).__name__}: {str(e)[:200]}"}

def _maker_icon_urls() -> dict[str, str]:
    """maker → icon URL for every maker in the tables above (no network here;
    the icon route fetches once and caches)."""
    urls = {maker: f"/api/console/provider-icon/{domain}" for maker, domain in _facade._MAKER_SITES.items()}
    for maker, (site, user) in _facade._MAKER_AVATARS.items():
        urls[maker] = f"/api/console/provider-icon/{site}/{user}"
    return urls

@router.get("/api/console/available-models")
def available_models():
    """Every model from every CONFIGURED provider — values are
    'provider:model' so a pick routes there; cached 5 minutes. `icons` maps a
    model maker to its site icon when the picker has no vector logo for it."""
    import time as _t

    if _facade._available_models_cache["models"] and _t.time() - _facade._available_models_cache["at"] < 300:
        return {
            "models": _facade._available_models_cache["models"],
            "providers": _facade._available_models_cache["providers"],
            "cached": True,
            "icons": _facade._maker_icon_urls(),
        }
    catalog = _facade.provider_catalog()
    models: list[dict] = []
    providers: list[dict] = []
    listings: dict[str, list[str]] = {}
    # A provider whose list could not be fetched must not be cached as "no models": a failure right
    # after a restart left the picker without that connection for the whole cache window.
    complete = True
    for entry in catalog["providers"]:
        if not entry.get("configured"):
            continue
        key, label = entry["key"], entry["label"]
        providers.append({"key": key, "label": label})
        ids = _facade._provider_model_ids(key)
        complete = complete and bool(ids)
        listings[key] = ids
        for mid in ids:
            models.append(
                {"value": f"{key}:{mid}", "label": mid, "provider": key, "providerLabel": label, "supported": True}
            )
    if complete:
        _facade._available_models_cache.update(at=_t.time(), models=models, providers=providers)
    with _facade.contextlib.suppress(Exception):
        from suijin.server.tools.lib.model_routing import remember_model_owners

        known = {key: ids for key, ids in listings.items() if ids}
        if known:
            # even from an incomplete listing: what IS known is worth recording (a bare model id
            # is routed to the provider that lists it)
            remember_model_owners(known)
    return {"models": models, "providers": providers, "cached": False, "icons": _facade._maker_icon_urls()}












__all__ = ['_active_model_id', '_bus_addr_direct', '_cached_avatar', '_cached_diagnostics', '_clean_chat_title', '_config_path', '_coordinator_log_hint', '_custom_provider_name', '_db', '_db_retry', '_descriptor', '_effort_for_model', '_env_write_path', '_epoch_ms', '_explain_context', '_forget', '_image_type', '_journal_tail', '_kill_recorder', '_leader_swarm_id', '_ledger_save', '_maker_icon_urls', '_mirror_swarm_status', '_node_kind', '_open_intents_summary', '_ping_provider', '_prime_ring', '_prune_engagement', '_real_target', '_recording_dir', '_safe_display', '_save_custom_provider_entry', '_slug', '_spawn_recorder', '_store_verify_result', '_swarm_member_ids', '_url_host', '_usage', '_wire_model', '_zai_configured', 'available_models', 'backends', 'console_checks', 'console_execution', 'console_learning', 'handshake', 'impact_assessment_clear', 'impact_assessment_get', 'impact_assessment_set', 'project', 'record_error_note', 'service_plugin_toggle', 'service_plugins', 'start_daemon', 'watch_page', 'work', 'worker_stop', 'workers_stop_all']
