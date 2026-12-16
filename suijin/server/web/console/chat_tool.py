"""console_api · chat_tool — moved out of sessions_chat, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

import suijin.server.web.console_api as _facade  # the shared core + state

from fastapi import APIRouter, Body, HTTPException  # noqa: F401
from fastapi.responses import JSONResponse  # noqa: F401

router = APIRouter()  # this domain's routes; assembled into the console router

def _chat_tool_listing() -> str:
    """The plain tool list, one line per tool. Never the hunt catalog whole: its header orders a
    note after every action and a knowledge query before every payload, which is no way to talk."""
    import time as _t

    if _facade._chat_catalog_cache["text"] and _t.time() - _facade._chat_catalog_cache["at"] < 300:
        return _facade._chat_catalog_cache["text"]
    text = "(the tool list is unavailable right now)"
    with _facade.contextlib.suppress(Exception):
        from suijin.modules.tools.lib import dispatch

        catalog = str(dispatch.get_tool_catalog())
        match = _facade.re.search(r"^## ALL AVAILABLE TOOLS.*?(?=^## |\Z)", catalog, _facade.re.M | _facade.re.S)
        text = match.group(0) if match else catalog[-24000:]
    _facade._chat_catalog_cache.update(at=_t.time(), text=text)
    return text

def _chat_doctor() -> dict:
    """The health check the Settings page runs, in the shape a reply can quote."""
    try:
        doc = _facade.doctor()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    providers = []
    for entry in doc.get("providers") or []:
        if not entry.get("configured"):
            continue  # the registry lists every known provider; a reply quotes the ones with a key
        diag = entry.get("diagnostics") or {}
        providers.append(
            {
                "provider": entry.get("label") or entry.get("id"),
                "connected": bool(entry.get("configured")),
                "state": diag.get("reason") or ("ok" if diag.get("valid") else "unknown"),
                "detail": diag.get("message"),
            }
        )
    failing = [p["provider"] for p in providers if p["connected"] and p["state"] == "failing"]
    coordinator = next(
        (bool(p.get("available")) for p in doc.get("prerequisites") or [] if p.get("id") == "coordinator"), False
    )
    verified = [p["provider"] for p in providers if p["state"] == "verified"]
    untested = [p["provider"] for p in providers if p.get("diagnostics", {}).get("reason") == "saved"]
    return {
        "ok": not failing,
        "model": _facade._runtime(),
        "providers": providers,
        "verified": verified,
        "failing": failing,
        "coordinator_running": coordinator,
        "summary": f"{len(verified)} verified, {len(failing)} failing, {len(untested)} saved; coordinator "
        + ("running" if coordinator else "not running"),
    }

def _chat_start_engagement(session: str, args: dict) -> dict:
    """``start_engagement``: an engagement through the same door the landing uses, so the spawn
    gate, the rate limit and the mission settings all apply."""
    mission = str(args.get("mission") or "").strip()
    if not mission:
        return "Error: start_engagement needs a mission — one or two sentences on what to do."
    if str(args.get("mode") or "").strip().lower() == "pentest":
        return (
            "Error: a pentest needs a scope document in its inbox. Start that one from the "
            "landing page with the file attached."
        )
    # The WHOLE mission: it used to be cut at 200 characters here, and the agent never saw the rest.
    body: dict = {"title": mission, "mission": mission, "spawn": True, "kind": "engagement"}
    for key in ("target", "permissions", "mode"):
        if str(args.get(key) or "").strip():
            body[key] = str(args[key]).strip()
    # THE CHAT'S MODEL RUNS WHAT IT STARTS (2026-11-29: the run used tier
    # defaults — numes/deepseek — while the composer showed glm; wrong brain).
    chat_model = _facade._qualified_model(str(args.get("model") or "").strip())
    if chat_model:
        body["model"] = chat_model
    created = (_facade.sessions_create(body) or {}).get("session") or {}
    new_id = str(created.get("id") or "")
    if not new_id:
        return "Error: the engagement could not be created."
    # THE CHAT BELONGS WITH WHAT IT STARTED (2026-11-28): the same folder from now on. The chat
    # used to stay under General while its engagement sat alone in a target folder.
    target = ""
    with _facade.contextlib.suppress(Exception):
        chat_meta = _facade._session_engagement_meta(session)
        target = str(_facade._session_engagement_meta(new_id).get("target") or "").strip()
        started = [str(item) for item in (chat_meta.get("started") or []) if item]
        if new_id not in started:
            started.append(new_id)
        (_facade._eng_dir(session) / "engagement.json").write_text(
            _facade.json.dumps({**chat_meta, "started": started, **({"target": target} if target else {})}, indent=2)
        )
        # Field 2026-12-06: this used to reference `name` (undefined here) — the
        # NameError was swallowed and the index was never rebuilt on this path.
        _facade._rebuild_engagement_index(new_id)
    # NO "next" HERE (walk 2026-11-29): the instruction leaked into the operator's
    # transcript as visible JSON. The card is the UI's job now; the system prompt
    # already tells the chat to say the engagement has started.
    return {
        "ok": True,
        "session_id": new_id,
        "title": created.get("title") or _facade._safe_display(mission),
        "target": target,
        "path": f"/chats/{new_id}",
    }

def _chat_tool(session: str, name: str, args) -> object:
    """A tool call from a chat turn: the two operator tools first, then any registered Suijin
    tool through the same door the hunt agents use (guardrails, policy, repeat guard)."""
    clean = dict(args) if isinstance(args, dict) else {}
    # THE LEADER GATE (operator-approved list, 2026-12-16): leader-only tools
    # refuse every other identity here, before any handler runs.
    from suijin.server.web.chat_operator import LEADER_TOOLS, leader_refusal

    refusal = leader_refusal(name, session)
    if refusal:
        return refusal
    if name in LEADER_TOOLS:
        return _facade._leader_tool(session, name, clean)
    if name == "read_mesh":
        # HOUSEKEEPING (UPLOADS-BOXES-PLAN phase 3): the mesh read back.
        # channel/message read the shared mesh; a DM thread needs this node's
        # own folder, which a swarm agent has (its identity_dir) and a chat
        # session does not — the dm verb says so honestly rather than guessing.
        from suijin.server.swarm import mesh_files

        return mesh_files.read_mesh(clean, base=None)
    if name == "read_attachment":
        # HOUSEKEEPING (UPLOADS-BOXES-PLAN phase 2): the message carries file IDs,
        # the AI reads contents here. Text is always words; an image is its block
        # when the model reads pictures, else a labeled note it can still reason over.
        from suijin.server.platform.lib import uploads

        file_id = str(clean.get("id") or clean.get("file_id") or "").strip()
        if not file_id:
            return "Error: read_attachment needs an id (the file id from the notification)."
        try:
            got = uploads.read(file_id, reads_images=_facade._chat_leader_vision())
        except uploads.UploadError as error:
            return f"Error: {error}"
        if got["kind"] == "image":
            if got.get("block") is not None:
                return {**got["block"], "text": f"[uploaded image: {got['name']}]"}
            return got.get("note") or f"[an image was attached: {got['name']}]"
        return f"[uploaded file: {got['name']}]\n{got['text']}"
    if name == "start_engagement":
        # the chat's OWN model id runs what it starts (wrong-model fix, 2026-11-29)
        with _facade.contextlib.suppress(Exception):
            from suijin.modules.platform.lib.config_loader import load_config
            _cfg = load_config() or {}
            _prov = str(_cfg.get("provider") or "").lower()
            _m = (str(_cfg.get(f"{_prov}_model") or "") or str(_cfg.get("model_1") or "")).strip()
            if _m:
                clean.setdefault("model", _facade._qualified_model(_m))
        return _facade._chat_start_engagement(session, clean)
    if name == "suijin_data":
        # CHATS READ SUIJIN'S OWN DATA (operator 2026-12-07): real numbers from the
        # registry/roster/queue — never invented answers about the operator's world.
        what = str(clean.get("what") or "swarms").strip().lower()
        from suijin.server.swarm import registry as _reg
        if what == "swarms":
            rows = [{"id": r.get("id"), "title": r.get("title"), "status": r.get("status"),
                     "target": r.get("target")} for r in _reg.list_swarms(include_legacy=False)]
            return {"swarms": rows[:20]}
        if what == "agents":
            import sqlite3 as _sq3

            try:
                conn = _sq3.connect(str(_facade._swarm_db()), timeout=3)
            except Exception:
                return {"agents": [], "note": "no swarm db"}
            try:
                rows = conn.execute("SELECT id, swarm, status, current_intent FROM agents WHERE status != 'dead' ORDER BY last_heartbeat DESC LIMIT 30").fetchall()
                return {"agents": [{"id": r[0], "swarm": r[1], "status": r[2], "working_on": r[3] or "idle"} for r in rows]}
            finally:
                conn.close()
        if what == "findings":
            import sqlite3 as _sq3

            try:
                conn = _sq3.connect(str(_facade._swarm_db()), timeout=3)
            except Exception:
                return {"findings": [], "note": "no swarm db"}
            try:
                try:
                    rows = conn.execute("SELECT title, severity, engagement FROM findings ORDER BY created_at DESC LIMIT 15").fetchall()
                    return {"findings": [{"title": r[0], "severity": r[1], "engagement": r[2]} for r in rows]}
                except Exception:
                    return {"findings": [], "note": "no findings table"}
            finally:
                conn.close()
        if what == "engagements":
            return {"engagements": [{"id": e.get("id"), "kind": e.get("kind")} for e in _facade.engagements_list().get("engagements", [])[:15]]}
        if what == "mesh":
            out = []
            for row in _reg.list_swarms(include_legacy=False):
                folder = _reg.find_folder(str(row.get("id")))
                if folder is None:
                    continue
                from suijin.server.swarm import mesh_store
                threads = []
                agents_dir = folder / "agents"
                if agents_dir.is_dir():
                    for owner in sorted(d for d in agents_dir.iterdir() if d.is_dir()):
                        for t in mesh_store.threads(owner, "out"):
                            threads.append(f"{owner.name} -> {t}")
                out.append({"swarm": row.get("id"), "threads": threads[:10]})
            return {"mesh": out}
        return {"error": "what must be swarms|agents|findings|engagements|mesh"}
    if name in ("swarm_say", "swarm_status", "swarm_pause", "swarm_resume", "swarm_stop"):
        # THE LEADER'S CONTROLS (operator 2026-11-30): the leader chat steers its
        # swarm through the same bus verbs the terminal uses.
        swarm_id = session[len("leader-"):] if session.startswith("leader-") else str(clean.get("swarm") or "")
        if not swarm_id:
            return {"error": "no swarm bound to this session"}
        import sqlite3 as _sq3

        db_path = _facade._swarm_db()
        conn = _sq3.connect(str(db_path), timeout=5)
        try:
            if name == "swarm_status":
                rows = conn.execute("SELECT id, status, current_intent, last_heartbeat FROM agents WHERE swarm = ? ORDER BY id", (swarm_id,)).fetchall()
                import time as _t

                live = _t.time() - 30
                return {"agents": [{"id": r[0], "status": r[1], "working_on": r[2], "alive": bool(r[3] and r[3] > live)} for r in rows]}
            if name == "swarm_say":
                message = str(clean.get("message") or "")[:500]
                if not message:
                    return {"error": "message required"}
                _facade._publish("/cmd/steer", {"message": message, "swarm": swarm_id})
                with _facade.contextlib.suppress(Exception):
                    (_facade._eng_dir(swarm_id) / "reports").mkdir(parents=True, exist_ok=True)
                return {"ok": True, "said": message}
            if name in ("swarm_pause", "swarm_resume") and session.startswith("leader-") is False and session in _facade._chat_running:
                # CHAT PAUSE (operator 2026-12-09): holds the turn at the round boundary —
                # instant on the frontend, the model call finishes, nothing discards.
                if name == "swarm_pause":
                    _facade._chat_paused.add(session)
                else:
                    _facade._chat_paused.discard(session)
            column = {"swarm_pause": "paused", "swarm_resume": "active", "swarm_stop": "stopped"}.get(name, "")
            if column:
                conn.execute("UPDATE agents SET status = ? WHERE swarm = ?", (column, swarm_id))
                conn.commit()
            topic = {"swarm_pause": "/cmd/pause", "swarm_resume": "/cmd/resume", "swarm_stop": "/cmd/stop"}.get(name, "")
            if topic:
                _facade._publish(topic, {"swarm": swarm_id})
            return {"ok": True, "action": name, "swarm": swarm_id}
        finally:
            conn.close()
    if name == "stop_work":
        # END THE TURN AS A CONCLUSION (operator 2026-12-09): in place of a final say,
        # the agent runs stop_work with what to say — the frontend shows it like any
        # say, and the turn stops immediately after.
        say = str(clean.get("say") or "").strip()
        if not say:
            return "Error: stop_work needs a say — your closing message."
        return {"__end_turn__": True, "record": {"kind": "assistant.message", "content": say, "phase": "final"}, "state": "stopped_by_agent"}
    if name == "operator_question":
        # ASK AND HOLD (operator 2026-12-09): pause the turn on a question for the
        # operator. Renders like a say; the next prompt is the answer.
        question = str(clean.get("question") or clean.get("say") or "").strip()
        if not question:
            return "Error: operator_question needs the question text."
        return {"__end_turn__": True, "record": {"kind": "assistant.message", "content": question, "phase": "final"}, "state": "question", "question": question}
    if name == "check_folder":
        # FOLDERS FIRST (operator 2026-12-09): before homing, see what exists — no
        # duplicate folders. Lists the engagement folders that already exist.
        rows = []
        with _facade.contextlib.suppress(Exception):
            from suijin.server.web import ops_api as _ops

            for row in (_ops.engagements_list().get("engagements") or [])[:40]:
                rows.append(str(row.get("name") or row.get("id")))
        return {"folders": rows, "note": "pick one with home <folder>, or home a new folder under it"}
    if name == "home":
        # THE ENGAGEMENT FOLDER (operator 2026-12-09): the path root is the TARGET
        # NAME — not the asset. Microsoft/Google/GitHub; even "github.com" shows as
        # GitHub. Assets (web/mobile/API) are work inside the folder, not the name.
        home_path = str(clean.get("path") or "").strip()
        if not home_path or not home_path.startswith("/"):
            return "Error: home needs a path like /Google or /Google/Workspaces"
        import re as _re2

        parts = [_re2.sub(r"[^A-Za-z0-9._ -]", "", part).strip() for part in home_path.split("/") if part.strip()]
        if not parts:
            return "Error: bad folder path"
        meta = _facade._session_engagement_meta(session)
        meta["home_folder"] = "/".join(parts)
        with _facade.contextlib.suppress(Exception):
            (_facade._eng_dir(session) / "engagement.json").write_text(_facade.json.dumps(meta, indent=2))
        return {"ok": True, "folder": "/".join(parts), "note": "engagement homed — the UI renders this folder"}
    if name == "suijin_doctor":
        return _facade._chat_doctor()
    # CHAT JOBS (operator 2026-12-09): a tool still running at 10s becomes a job.
    # The marker tells the frontend to hide the block; the result is recorded when
    # the thread finishes and reaches the AI as a RESULT on the next round — nothing
    # prints in the frontend after the marker.
    import threading as _jt

    from suijin.modules.tools.lib import dispatch
    from suijin.server.tools.lib.scope import scope


    # Tools that legitimately run long enough to hit the 10s job gate.
    _CHAT_JOB_TOOLS = {
        "execute_terminal", "http_request", "crawl", "code_harness",
        "dispatch_testers", "http_replay", "js_bundle_analyze",
        "recon_chain", "msf_run", "api_discover", "nmap_scan",
    }

    with scope(f"chat:{session}"):
        job = {"done": False, "jobbed": False, "text": ""}
        job_lock = _jt.Lock()
        job_id = f"job-{int(_facade.time.time() * 1000) % 100000000}"

        def _bg():
            with _facade.contextlib.suppress(Exception), scope(f"chat:{session}"):
                job["text"] = str(dispatch.route_tool(name, dict(clean), config={}) or "")
            # THE HANDOFF (one lock, two writers): `jobbed` says the gate already
            # answered "become a job" — only then does the finished result journal
            # + enter the store. A tool answered synchronously is journaled by
            # run_turn's own tool.result; journaling it here too would hand the
            # model the same result twice.
            with job_lock:
                if job["jobbed"]:
                    # THE AI NOTIFICATION: the finished job's result lands in the journal as
                    # a tool.result — the model reads it as a RESULT on the next round.
                    try:
                        from suijin.server.web.chat_operator import CHAT_RECORD_CAP  # ONE home: chat_operator (rule 5)

                        _facade._CHAT_JOBS[job_id] = {"session": session, "name": name, "state": "done", "text": job["text"][:CHAT_RECORD_CAP]}
                        write = _facade._chat_recorder(session, _facade._chat_log(session))
                        write("tool.result", id=f"{name}-job", name=name, output=job["text"][:CHAT_RECORD_CAP])
                    except Exception:
                        # a journal write + a store — never dies in silence (rule 2)
                        _facade.logger.debug("chat job result could not be recorded — session=%s job=%s", session, job_id, exc_info=True)
                job["done"] = True

        # THE GATE (restored 2026-12-13): join the runner for _CHAT_JOB_GATE_S —
        # a tool that finished in time answers synchronously (join returns None
        # unconditionally, so completion is read from job["done"], never from
        # the join value); one still running answers the job message and its
        # result arrives via the journaled tool.result in _bg.
        if name in _CHAT_JOB_TOOLS:
            runner = _jt.Thread(target=_bg, daemon=True, name=f"chat-job-{name}")
            runner.start()
            runner.join(_facade._CHAT_JOB_GATE_S)
            with job_lock:
                finished = job["done"]
                if not finished:
                    job["jobbed"] = True
            if finished:
                return job["text"] or "(empty result)"
            record = _facade._chat_recorder(session, _facade._chat_log(session))
            record("tool.job", id=job_id, name=name)
            return f"Tool has become a job {job_id}. Check back later \u2014 you will receive a notification when it finishes. (Ask again next round to read its result.)"
        return dispatch.route_tool(name, clean, config={})

__all__ = ['_chat_doctor', '_chat_start_engagement', '_chat_tool', '_chat_tool_listing']
