"""console_api · session_actions — moved out of sessions_chat, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

import os
import sqlite3

from fastapi import APIRouter, Body, HTTPException  # noqa: F401
from fastapi.responses import JSONResponse  # noqa: F401

import suijin.server.web.console_api as _facade  # the shared core + state
from suijin.server.platform.lib.swallow import best_effort

router = APIRouter()  # this domain's routes; assembled into the console router

def _session_exists(session: str) -> bool:
    return session in _facade._swarm_names() or _facade._eng_dir(session).exists()

def _session_status(session: str) -> str:
    agents = _facade._live_agents(session)
    live = [a for a in agents if not a["dead"]]
    if any(a["lane"] not in ("idle", "", None) for a in live):
        return "working"
    if live:
        return "idle"
    return "idle"

@router.get("/api/console/sessions")
def sessions_list():
    live = _facade._swarm_names()
    names = list(live)
    for name in _facade._recent_engagement_sessions(set(live)):
        if name not in names:
            names.append(name)
    out = []
    for name in names:
        s = _facade._desk_session(name)
        s["archived"] = False
        out.append(s)
    return {"sessions": out}

@router.get("/api/console/saved")
def sessions_saved():
    return {"sessions": []}

@router.post("/api/console/sessions")
def sessions_create(body: dict = Body(default={})):
    # THE WHOLE TEXT is the mission; the TITLE is what a sidebar can show. Until 2026-11-28 the
    # title was the whole prompt — and an idle agent works "the title", so the two are kept apart.
    full = str(body.get("mission") or body.get("title") or body.get("target") or "").strip()
    title = _facade._safe_display(full) or "new swarm"
    structured = bool(body.get("structured"))
    workers_per_cat = int(body.get("workers") or 2)
    permissions = str(body.get("permissions") or "exploitation").lower()
    mode = str(body.get("mode") or "vdp").lower()
    if permissions not in _facade.PERMISSIONS:
        permissions = "exploitation"
    if mode not in _facade.MODES:
        mode = "vdp"
    # KIND (operator 2026-11-27): a session is a CHAT — a conversation with Suijin, the default
    # from the landing — or an ENGAGEMENT, a hunt. A chat never spawns agents, whatever asks.
    kind = str(body.get("kind") or "engagement").strip().lower()
    if kind not in ("chat", "engagement"):
        kind = "engagement"
    if kind == "chat":
        full = str(body.get("title") or "").strip()
        title = _facade._safe_display(full) or "New chat"
    else:
        # THE NAME IS DECIDED HERE, NOT BY THE MODEL (operator 2026-12-04: "immutable hunt" →
        # "Immutable BBP #3"). Program + mode tag + the next free number, before any agent runs.
        _target_guess = (str(body.get("target") or "").strip() or _facade._target_from_text(full)
                         or _facade._program_from_text(full) or "general")
        title = _facade._safe_display(full) or "New hunt"  # the AI names it during Starting


# SPAWN GATE (field 2026-11-17: loading the landing page fired three
    # blank creates and each one spawned a live agent hunt — swarms named
    # "new swarm" wandering off to hunt whatever they found in memory).
    # A session record is cheap; a hunt is EXPENSIVE. Hunts spawn when the
    # operator submits a real mission (spawn=true from the composer) or on
    # the first message into a never-spawned swarm (lazy spawn below).
    spawn = bool(body.get("spawn")) and kind != "chat"  # a chat has no hunt to spawn
    # THE FOLDER IS THE MISSION, THE NAME IS THE DISPLAY (operator 2026-12-04): generated names
    # carry a counter (#1, #2), so they must never decide identity — two identical submissions
    # would look like different sessions and both would spawn.
    name = _facade._slug(_facade._safe_display(full) or title or "new swarm")
    # RESURRECT GUARD, and it expires: a deleted name is refused only while the delete's own
    # request storm lasts. For good, it meant the same first message could never be sent again —
    # the re-created session existed but was never listed, and an engagement never started.
    # ECHO DEDUPE (chats only): the frontend re-fires create on poll ticks — two identical
    # chat creates within seconds are one chat. ENGAGEMENTS are deliberate and expensive:
    # always a new session with a fresh uniquified id, never a reuse of an old one
    # (operator 2026-12-05, "deleted is deleted": a deleted name's folder is removed, so a
    # resubmission of the same words gets a fresh hunt instead of reopening the dead one).
    _facade._deleted_sessions.discard(name)
    _facade._deleted_at.pop(name, None)
    if kind == "chat" and name in _facade._recent_sessions and _facade.time.time() - _facade._recent_sessions[name] < 10 \
            and (_facade._eng_dir(name) / "engagement.json").is_file() \
            and _facade._session_kind(_facade._session_engagement_meta(name)) == "chat":
        # CHAT ECHOES CHAT ONLY (field 2026-12-06): the window exists for the frontend's
        # double-fired create; a chat titled the same words as a live ENGAGEMENT must get
        # its own session, never steer the hunt.
        s = _facade._desk_session(name)
        s.update({"status": "working" if _facade._live_agents(name) else s["status"], "title": title})
        return {"session": s}
    # CHATS ONLY stamp the pre-uniquify slug (field 2026-12-06: an engagement stamped its
    # BASE slug here, so a chat titled the same words within 10s echo-deduped INTO THE
    # ENGAGEMENT — the chat composer then steered a hunt). The final uniquified name is
    # stamped for both kinds below.
    if kind == "chat":
        _facade._remember(_facade._recent_sessions, name)
    base = name
    # THE CLAIM IS ATOMIC (field 2026-12-06): uniquify + marker add under one lock. Two
    # parallel creates used to both pass the while before either reached the add — and both
    # spawned under one slug. The claim lands BEFORE any folder is written, so a second
    # create either sees the marker in the while (uniquifies to -2) or is a different slug.
    with _facade._create_lock:
        n = 2
        while name in _facade._inflight_hunts or _facade._session_exists(name):
            name = f"{base}-{n}"
            n += 1
        _facade._remember(_facade._recent_sessions, name)
        _facade._remember(_facade._inflight_hunts, name)
    # engagement dir + intent so the swarm has a home.
    # A HUNT WITH A PROGRAM LIVES UNDER THAT PROGRAM (operator 2026-12-04: "not making a
    # folder"). It is created here, before any agent, at Targets/<program>/swarms/<id>/.
    d = _facade._eng_dir(name)
    (d / "reports").mkdir(parents=True, exist_ok=True)
    (d / "inbox").mkdir(parents=True, exist_ok=True)  # named in the mission; must exist
    # (The inflight re-check that stood here is superseded by the locked claim above —
    # the marker is now set inside the same critical section as the uniquify, so a
    # parallel create can never reach this point holding a name another hunt owns.)
    # The reports mkdir above already created the dir, so _session_exists()
    # is true for every new session — key the metadata write on the FILE,
    # not the folder (field 2026-11-23: explicit targets never persisted).
    if not (d / "engagement.json").is_file():
        # A NEW session starts clean: whatever is in memory under this name — a ring a deleted chat
        # of the same name left behind — is not this session's (2026-11-28).
        with _facade._ring_lock:
            _facade._rings.pop(name, None)
            _facade._seqs.pop(name, None)
            _facade._event_offsets.pop(name, None)
        # AN EXPLICIT TARGET STICKS FOR EVERY KIND (operator 2026-12-17: a chat
        # about google homed itself into General): the target the operator or the
        # caller names is kept whether it is a chat or an engagement. The mission
        # text alone does not decide it - a run not about a target stays General.
        explicit_target = str(body.get("target") or "").strip()
        (d / "engagement.json").write_text(
            _facade.json.dumps(
                {
                    # NO AUTO-HOMING (operator 2026-12-06, "why is there auto homing in any
                    # case? it should always go to general, let agent decide"): every session
                    # starts in GENERAL — no folder, no program guess, no derived name from
                    # the typed text. The AGENT decides: the naming call during Starting
                    # (_hunt_identity) or the run rename picks the program, and only then
                    # does the session move to that program's folder as `Program TAG #N`.
                    "name": title,
                    "description": full[:8000],
                    # THE TYPED SPELLING IS KEPT (field 2026-12-06, "immutable lower case"):
                    # when an agent later renames the session with the same word in different
                    # case, the operator's own capitalization wins.
                    # both kinds: a chat that names a target files under it
                    "typed_target": explicit_target,
                    "target": explicit_target,
                    "permissions": permissions,
                    "mode": mode,
                    "kind": kind,
                    "createdAt": _facade._now_iso(),
                    "revision": 1,
                    "structured": structured,
                    # THE BOX THE OPERATOR PICKED AS THE LOCATION (operator 2026-12-16):
                    # sessions file under it, and boxed agents are isolated to its folder.
                    **({"box": str(body.get("box")).strip()} if str(body.get("box") or "").strip() else {}),
                }
            )
        )
        _facade._rebuild_engagement_index(name)
    else:
        meta = _facade._session_engagement_meta(name)
        meta["permissions"] = permissions
        meta["mode"] = mode
        (d / "engagement.json").write_text(_facade.json.dumps(meta, indent=2))
        live = [a for a in _facade._live_agents(name) if not a["dead"]]
        s = _facade._desk_session(name)
        s.update({"status": "working" if live else s["status"], "title": title})
        if live:
            # MARKER RELEASE (field 2026-12-06, review): this early return
            # used to keep the inflight marker forever — every later create
            # with the base slug uniquified past a poisoned entry.
            _facade._inflight_hunts.discard(name)
            return {"session": s}
    if spawn and mode == "pentest" and not _facade._session_engagement_meta(name).get("files"):
        _facade._inflight_hunts.discard(name)
        return JSONResponse({"error": "Pentest requires an uploaded text scope document"}, status_code=400)

    _facade._remember(_facade._inflight_hunts, name)

    if structured and spawn:
        # the hierarchy — model_1 required (leader brain)
        def _structured_hunt():
            try:
                from suijin.server.swarm.structured import start_structured

                # THE PICKED BOX IS THE NODE (operator 2026-12-18): a structured
                # engagement stamped with a box spawns its hierarchy IN that box,
                # never on the host beside it.
                _box = str(_facade._session_engagement_meta(name).get("box") or "").strip()
                t = start_structured(full or title, workers_per_cat=workers_per_cat, model=_facade._qualified_model(str(body.get("model") or "")), node="box" if _box else "host")
                if t.get("ok"):
                    _facade._emit(name, {"type": "notice", "text":
                                 f"structured swarm up: 1 leader · "
                                 f"{sum(len(v) for v in t['supervisors'].values())} supervisors · "
                                 f"{sum(len(v) for v in t['workers'].values())} workers"})
                    _facade.time.sleep(3)  # first heartbeat grace — see the plain path's finally
                else:
                    _facade._emit(name, {"type": "error", "message": str(t.get("error"))})
            except Exception as e:  # noqa: BLE001 — surface it in the transcript
                _facade._emit(name, {"type": "error", "message": f"structured start: {e}"})
            finally:
                # THE MARKER OUTLIVES THE WHOLE SPAWN (field 2026-12-06: the structured
                # path never released it — every later same-title create uniquified
                # forever, and a stop → message could never respawn). The gate may trust
                # live agents only after the spawn has actually landed.
                with _facade.contextlib.suppress(Exception):
                    _facade._inflight_hunts.discard(name)
        _facade.threading.Thread(target=_structured_hunt, daemon=True, name=f"structured-{name}").start()
        # THE DISPLAY NAME IS META'S (operator 2026-12-06): the deterministic "Program VDP #N"
        # written at create — not the short mission title the old returns overrode with.
        s = _facade._desk_session(name)
        s.update({"status": "working"})
        return {"session": s}

    if not spawn:
        # session record only — no mission yet, no agents. The hunt spawns
        # lazily when the first message lands (session_message).
        with _facade.contextlib.suppress(Exception):
            _facade._inflight_hunts.discard(name)
        s = _facade._desk_session(name)
        s.update({"status": "idle"})
        return {"session": s}

    # hunt in a background thread — the UI gets its session immediately
    def _hunt():
        try:
            from suijin.server.swarm.lifecycle import run_swarm_hunt

            # ONE AGENT (operator ruling 2026-11-17): raw red team is a
            # single agent per engagement — no swarms by default.
            # swarm=name: agents register under THIS session's id (the
            # uniquified slug), not a re-slug of the title.
            _meta = _facade._session_engagement_meta(name)
            # FORCE THE NAME AND HOME FIRST (operator 2026-12-04): the AI does it, in its own
            # call, while the page says "Starting". A hunt that cannot name itself never spawns.
            # VERBATIM NAMES (operator 2026-12-08, the quiz): "Google" names the folder
            # "Google". A short typed text is a NAME, not mission prose — the model
            # naming call only upgrades long mission sentences, never rewrites the
            # operator's own words.
            _typed = str((_facade._session_engagement_meta(name).get("name") or "")).strip()
            if _typed and len(_typed) <= 40 and not _facade.re.search(r"[.!?]", _typed):
                pass  # verbatim: the typed name stands, silently
            else:
                _ok, _why = _facade._hunt_identity(name, _facade._mission_with_settings(name))
                if not _ok:
                    # NAMING IS AN UPGRADE, NOT A GATE (operator 2026-12-06): the session already
                    # carries the deterministic typed-target name from create — a naming failure
                    # must never leave a dead idle session the operator has to delete. Say why and
                    # spawn under the name it has; the AI spelling wins whenever it lands.
                    _facade._emit(name, {"type": "notice", "text": f"naming fell back to the typed target ({_why}) — starting as {(_facade._session_engagement_meta(name).get('name') or name)}"})
                _meta = _facade._session_engagement_meta(name)
            _meta = _facade._session_engagement_meta(name)
            # THE COMPOSER'S MODEL RUNS WHAT IT STARTS (operator rule 33, re-proven 2026-12-01:
            # a hunt spawned with no model fell through the tier table to numes and died 429).
            # Body first, then the session's own meta, then the live chat runtime — the same
            # provider:model the composer shows.
            _m = str(body.get("model") or _meta.get("model") or "").strip()
            if not _m:
                _rt = _facade._runtime() or {}
                _m = str(_rt.get("model") or "")
            # THE PICKED BOX IS WHERE THE HUNT RUNS (operator 2026-12-18): a session
            # stamped with a box spawns its agent IN that box; no box keeps the host path.
            _box = str(_meta.get("box") or "").strip()
            rc = run_swarm_hunt(
                _facade._mission_with_settings(name), host_n=1 if not _box else 0, boxed_n=1 if _box else 0, swarm=name,
                model=_facade._qualified_model(_m),
                mode=str(_meta.get("mode") or ""),
                permissions=str(_meta.get("permissions") or ""),
                agent_kind="engagement",
                box_name=_box)
            if rc != 0:
                # run_swarm_hunt refuses in words (capacity, no coordinator) and returns
                # non-zero — that silence read as "working forever" on the walk
                hint = ""
                with _facade.contextlib.suppress(Exception):
                    hint = _facade._coordinator_log_hint()[:180]
                message = f"the hunt did not start (rc={rc}) {('— ' + hint) if hint else ''}".strip()
                _facade._emit(name, {"type": "error", "message": message})
                with _facade.contextlib.suppress(Exception):
                    from suijin.server.agent.lib.event_log import EventLog
                    EventLog(_facade._eng_dir(name) / "events.jsonl").append({"kind": "error", "message": message})
            else:
                _facade.time.sleep(3)  # first-heartbeat grace: the lazy-spawn gate must see live agents
        except Exception as e:  # noqa: BLE001 — a failed spawn is an ERROR the operator sees
            # (the old blanket suppress swallowed spawn failures whole: the engagement
            # sat "working" forever with no agent and no words anywhere — the walk
            # caught it live on 2026-11-29)
            _facade._emit(name, {"type": "error", "message": f"the hunt could not start: {type(e).__name__}: {str(e)[:160]}"})
        finally:
            # THE MARKER OUTLIVES THE WHOLE SPAWN, not a blind 5 seconds (field 2026-12-06:
            # _hunt_identity is a model call that routinely outlasted the timer — the gate
            # then saw "not inflight, no live agents" and lazily spawned a SECOND hunt under
            # the same swarm id, both steering one journal). Released only once the spawn
            # has landed or definitively failed, so the gate can never double-fire mid-naming.
            with _facade.contextlib.suppress(Exception):
                _facade._inflight_hunts.discard(name)
    _facade._record_mission(name, str(_facade._session_engagement_meta(name).get("description") or ""))  # first, before any agent writes
    _facade.threading.Thread(target=_hunt, daemon=True, name=f"hunt-{name}").start()
    s = _facade._desk_session(name)
    s.update({"status": "working"})
    # NO NOTICE (operator 2026-11-30): the card announces it — notice + card printed
    # the same words twice, and "Engagement started: X" read as noise
    return {"session": s}

@router.get("/api/console/sessions/{session_id}")
def session_snapshot(session_id: str):
    # A DEAD URL IS A 404, NOT A GHOST PAGE (operator 2026-12-06): this route fabricated a
    # session for ANY slug — opening a deleted engagement's URL served an empty shell (dead
    # header, idle status, nothing in it) instead of saying the chat is gone. A session
    # exists when its metadata is on disk, agents are live under it, or a spawn is mid-flight;
    # anything else is 404 and the UI returns the operator to the hero.
    if not _facade._session_engagement_meta(session_id) and not _facade._live_agents(session_id) and session_id not in _facade._inflight_hunts:
        raise HTTPException(status_code=404, detail=f"unknown session '{session_id}'")
    _facade._prime_ring(session_id)
    with _facade._ring_lock:
        cursor = _facade._seqs.get(session_id, 0)
        ring = list(_facade._rings.get(session_id) or [])
    return {"snapshot": {
        "session": _facade._desk_session(session_id), "title": session_id.replace("-", " "),
        "cursor": cursor,
        "messages": _facade._messages_from(session_id),
        "events": ring[-200:],
        "pendingDecisions": [], "workers": _facade._worker_list(session_id),
        "queuedMessages": [],
        # REAL RUNTIME (field 2026-11-17: the composer showed a bare "Model"
        # label because runtime was hardcoded None — the operator wants the
        # model that started the engagement, e.g. GLM 5.3, in the bar) and
        # REAL CONTEXT TOKENS (the circle next to the model was decorative).
        "runtime": _facade._runtime(),
        "contextInputTokens": _facade._usage().get("inputTokens", 0),
        "contextWindowTokens": _facade._context_window(),
        "scope": None,
        "scopeEnforcement": {"enabled": False, "projectPath": session_id},
        "workspacePath": str(_facade._eng_dir(session_id)),
        "usage": _facade._usage(),
    }}

@router.get("/api/console/sessions/{session_id}/events")
def session_events(session_id: str, after: int = 0):
    _facade._prime_ring(session_id)
    # pull the NEW tail into the ring first (incremental file read) — minus the records a chat
    # turn already rang live
    already_rang = _facade._chat_streamed.get(session_id)
    fresh_records = [r for r in _facade._new_event_records(session_id) if not (already_rang and r.get("seq") in already_rang)]
    if fresh_records:
        with _facade._ring_lock:
            for payload in _facade._shape_events(session_id, fresh_records):
                n = _facade._seqs.get(session_id, 0) + 1
                _facade._seqs[session_id] = n
                payload["sequence"] = n
                _facade._ring_append(session_id, payload)
    with _facade._ring_lock:
        cursor = _facade._seqs.get(session_id, 0)
        ring = list(_facade._rings.get(session_id) or [])
    fresh = [e for e in ring if e["sequence"] > after]
    return {"events": fresh, "cursor": max(cursor, after), "gap": False}

@router.post("/api/console/sessions/{session_id}/messages")
def session_message(session_id: str, body: dict = Body(default={})):
    text = str(body.get("text") or "").strip()
    # A CHAT session answers with a conversation turn; everything below is the engagement path.
    if (text or body.get("attachments")) and _facade._session_kind(_facade._session_engagement_meta(session_id)) == "chat":
        # NEVER TRUST THE CLIENT (operator ask 2026-12-13): the attachments are checked here,
        # once, and a rejected batch comes back as a 400 with a sentence the chat can show.
        # A missing or malformed field is no attachments at all, exactly as before.
        from suijin.server.web.chat_operator import AttachmentError, validate_attachments

        try:
            attachments = validate_attachments(body.get("attachments"))
        except AttachmentError as error:
            raise HTTPException(status_code=400, detail=f"attachments refused: {error}") from error
        return _facade._chat_message(session_id, text, attachments)
    # PHANTOM GUARD (field 2026-12-06): a message to a slug with no session at all used to
    # fall into the lazy-spawn branch below — the slug string became the mission, EventLog's
    # mkdir conjured the folder, and a real agent hunted a typo'd or stale id. A lazily
    # spawnable session ALWAYS has engagement.json from its create; anything else is a 404.
    if text and not _facade._session_engagement_meta(session_id) and not _facade._live_agents(session_id):
        raise HTTPException(status_code=404, detail=f"unknown session '{session_id}'")
    # LAZY SPAWN (pairs with the create-time spawn gate): a message into a
    # swarm that never spawned starts its hunt. The swarm title is the
    # standing mission; this message steers on top of it.
    if text and not _facade._live_agents(session_id) and session_id not in _facade._inflight_hunts \
            and session_id not in _facade._deleted_sessions and not body.get("steerOnly"):
        s = _facade._desk_session(session_id)
        meta = _facade._session_engagement_meta(session_id)
        if str(meta.get("mode") or "").lower() == "pentest" and not meta.get("files"):
            _facade._emit(session_id, {"type": "error", "message": "Pentest requires an uploaded text scope document in the inbox."})
            return {"session": s}
        mission = str(meta.get("description") or meta.get("name") or "").strip() or session_id  # the whole text, not the short title
        _facade._remember(_facade._inflight_hunts, session_id)
        with _facade.contextlib.suppress(Exception):
            (d := _facade._eng_dir(session_id) / "reports").mkdir(parents=True, exist_ok=True)

        def _lazy_hunt():
            try:
                from suijin.server.swarm.lifecycle import run_swarm_hunt

                # ONE AGENT — see the spawn-gate comment in sessions_create
                stored = _facade._qualified_model(str(_facade._session_engagement_meta(session_id).get("model") or ""))
                _meta = _facade._session_engagement_meta(session_id)
                _box = str(_meta.get("box") or "").strip()
                run_swarm_hunt(
                    _facade._mission_with_settings(session_id), host_n=1 if not _box else 0, boxed_n=1 if _box else 0, swarm=session_id, model=stored,
                    mode=str(_meta.get("mode") or ""),
                    permissions=str(_meta.get("permissions") or ""),
                    agent_kind="engagement",
                    box_name=_box)
                _facade._spawn_recorder(session_id)
                _facade.time.sleep(3)  # first-heartbeat grace: the gate must see live agents
            except Exception as e:  # noqa: BLE001 — the failure is an event, not silence
                _facade._emit(session_id, {"type": "error", "message": f"the hunt could not start: {type(e).__name__}: {str(e)[:160]}"})
            finally:
                # Same release discipline as the create path (field 2026-11-17 never-recycled
                # marker; field 2026-12-06 timer-outlived-the-naming-call double spawn).
                with _facade.contextlib.suppress(Exception):
                    _facade._inflight_hunts.discard(session_id)
        _facade._record_mission(session_id, mission)  # first, before any agent writes
        _facade.threading.Thread(target=_lazy_hunt, daemon=True, name=f"lazyspawn-{session_id}").start()
        # no notice: the ENGAGEMENT STARTED card is the announcement — notice + card
        # printed the same words twice (beta test 2026-11-30)
    if text:
        # A paused session — or the one agent a message is addressed to (the agents panel's
        # composer) — resumes on the operator's message. That agent alone is told; the rest of
        # the swarm is left alone.
        agent_id = str(body.get("workerId") or "").strip()
        if not _facade.re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,159}", agent_id):
            agent_id = ""  # nothing, or not an id: the message goes to the swarm
        with _facade.contextlib.suppress(Exception):
            db = sqlite3.connect(str(_facade._swarm_db()), timeout=5)
            if agent_id:
                paused = db.execute(
                    "SELECT COUNT(*) FROM agents WHERE id = ? AND status = 'paused'", (agent_id,)
                ).fetchone()[0]
                if paused:
                    db.execute("UPDATE agents SET status = 'active' WHERE id = ?", (agent_id,))
                    db.commit()
                    _facade._publish("/cmd/resume", {"swarm": session_id, "agent": agent_id})
            else:
                paused = db.execute(
                    "SELECT COUNT(*) FROM agents WHERE swarm = ? AND status = 'paused'", (session_id,)
                ).fetchone()[0]
                if paused:
                    db.execute("UPDATE agents SET status = 'active' WHERE swarm = ? AND status = 'paused'", (session_id,))
                    db.commit()
                    _facade._publish("/cmd/resume", {"swarm": session_id})
            db.close()
        if agent_id:
            # once: the agent listens on both topics and would read a second copy twice
            _facade._publish(f"/agent/{agent_id}/steer", {"swarm": session_id, "message": text[:500]})
        else:
            _facade._publish("/cmd/steer", {"message": text[:500], "swarm": session_id})
        with best_effort('session_actions.py:471 f.write(f"{_facade.time.strftime(\'%m-%d %H:%M:%S\')}|{os.getp'):
            from suijin.server.agent.lib.mesh import mesh_dir

            d = mesh_dir()
            d.mkdir(parents=True, exist_ok=True)
            with (d / "gc.log").open("a") as f:
                f.write(f"{_facade.time.strftime('%m-%d %H:%M:%S')}|{os.getpid()}|operator|{text[:400]}\n")
        # EVERY PROMPT IS A BUBBLE (operator 2026-12-06: follow-ups rendered as "normal AI
        # app stuff" — steering only rang a 500-char in-memory event and never journaled,
        # so the bubble vanished on the next snapshot rebuild/reload). The prompt is now a
        # real user.message record: same bubble as the first prompt, survives resyncs.
        # NOT on a spawn message: the lazy-spawn path just journaled it as the mission
        # (_record_mission) — journaling here would double the first prompt.
        if session_id not in _facade._inflight_hunts:
            with _facade.contextlib.suppress(Exception):
                from suijin.server.agent.lib.event_log import EventLog

                # append(kind, **fields) — the dict-as-kind form raised TypeError inside the
                # suppress and the prompt never journaled (the bubble vanished on rebuild).
                EventLog(_facade._eng_dir(session_id) / "events.jsonl").append(
                    "user.message", content=text[:8000], author="operator"
                )
    return {"session": _facade._desk_session(session_id)}

@router.patch("/api/console/sessions/{session_id}/configuration")
def session_config(session_id: str, body: dict = Body(default={})):
    # THE COMPOSER'S MODEL IS THE RUN'S BRAIN (2026-11-29: a run ignored the
    # operator's pick and used tier defaults — wrong model, seen live). Stored on
    # the session meta; the launchers read it.
    model = str(body.get("model") or "").strip()
    if model:
        with best_effort("session_actions.py:502 (_facade._eng_dir(session_id) / 'engagement.json').write_tex"):
            meta = _facade._session_engagement_meta(session_id)
            (_facade._eng_dir(session_id) / "engagement.json").write_text(
                _facade.json.dumps({**meta, "model": model}, indent=2)
            )
            _facade._runtime_cache.update(value=None, at=0.0)
    # THE CHAT COMPOSER'S PICK RIDES THE NEXT TURN (operator 2026-12-13): the shared
    # picker's runtime envelope — {runtime: {providerId, model, reasoningEffort}} — is
    # THIS chat's own brain, stored on the session meta; _chat_generate overlays it on
    # the routed tier config. An effort the model refuses answers with the provider's
    # own sentence (the same validation the global runtime PATCH applies), never silence.
    pick = body.get("runtime")
    if isinstance(pick, dict):
        provider = str(pick.get("providerId") or "").strip()
        if provider == "z-ai":
            provider = "zai"
        picked_model = str(pick.get("model") or "").strip()
        effort = str(pick.get("reasoningEffort") or "").strip().lower()
        if effort:
            with _facade.contextlib.suppress(Exception):
                cfg = _facade.load_config_safe()
                target_provider = provider or str(cfg.get("provider") or "")
                target_model = picked_model or str(cfg.get("model_1") or _facade._active_model_id(cfg))
                from suijin.server.providers.lib.model_meta import supported_effort_levels

                allowed = supported_effort_levels(target_provider, target_model, cfg)
                if allowed and effort not in allowed:
                    return JSONResponse(
                        {"error": f"{target_model} accepts {', '.join(allowed)} — not {effort}."},
                        status_code=400,
                    )
        if provider or picked_model or effort:
            with best_effort("session_actions.py:534 (_facade._eng_dir(session_id) / 'engagement.json').write_tex"):
                meta = _facade._session_engagement_meta(session_id)
                previous = meta.get("runtime_pick") if isinstance(meta.get("runtime_pick"), dict) else {}
                previous_model = str(previous.get("model") or "")
                previous_provider = str(previous.get("providerId") or "")
                # THE CARRIED EFFORT FOLLOWS THE MODEL (tester bug 2026-12-13): switching
                # models revalidates what the previous model allowed — a level the new
                # model refuses resets to its default instead of persisting an invalid pair.
                carried = effort or str(previous.get("effort") or "")
                target_provider = provider or previous_provider
                target_model = picked_model or previous_model
                effort = _facade._effort_for_model(target_provider, target_model, carried, _facade.load_config_safe())
                meta["runtime_pick"] = {
                    "providerId": provider or previous_provider,
                    "model": picked_model or previous_model,
                    "effort": effort,
                }
                (_facade._eng_dir(session_id) / "engagement.json").write_text(_facade.json.dumps(meta, indent=2))
    return {"session": _facade._desk_session(session_id)}

@router.post("/api/console/sessions/{session_id}/configuration")
def session_config_post(session_id: str, body: dict = Body(default={})):
    return _facade.session_config(session_id, body)

@router.get("/api/console/sessions/{session_id}/export")
def session_export(session_id: str):
    return {"ok": True, "session": session_id}

@router.post("/api/console/sessions/{session_id}/connection/reload")
def session_connection_reload(session_id: str):
    return {"ok": True}

@router.post("/api/console/sessions/{session_id}/queue")
def session_queue_add(session_id: str, body: dict = Body(default={})):
    return {"session": _facade._desk_session(session_id)}

@router.delete("/api/console/sessions/{session_id}/queue")
@router.delete("/api/console/sessions/{session_id}/queue/{queue_id}")
def session_queue_remove(session_id: str, queue_id: str = ""):
    return {"ok": True}

@router.post("/api/console/sessions/{session_id}/{action}")
def session_action(session_id: str, action: str, body: dict = Body(default={})):
    if action not in _facade.SESSION_ACTIONS:
        # Until 2026-11-28 an unknown action fell through every branch and answered 200 with the
        # unchanged session — a control that silently did nothing looked like success.
        raise HTTPException(status_code=400, detail=f"unknown session action '{action}' — one of: {', '.join(_facade.SESSION_ACTIONS)}")
    if action in ("cancel", "pause", "stop"):
        # STOP = PAUSE (2026-11-23 operator ruling): the agents hold between
        # turns and keep their process/context. Delete is the destructive one.
        if _facade._session_kind(_facade._session_engagement_meta(session_id)) == "chat":
            # A chat has no agents: Stop ends the turn at the close of its current step (a model
            # call in flight finishes first); the next message starts a new turn.
            with _facade._chat_lock:
                cancel = _facade._chat_cancel.get(session_id)
            if cancel is not None:
                cancel.set()
            _facade._emit(session_id, {"type": "notice", "text": "stopped — send a message to continue"})
            return {"session": _facade._desk_session(session_id)}
        _facade._publish("/cmd/pause", {"swarm": session_id})
        mirror_error = _facade._mirror_swarm_status(session_id, "paused")
        _facade._emit(
            session_id,
            {
                "type": "notice",
                "text": "paused — send a message or Resume to continue"
                + (f" (roster not updated: {mirror_error})" if mirror_error else ""),
            },
        )
    elif action == "force-stop":
        _facade._publish("/cmd/stop", {"swarm": session_id})
        with _facade.contextlib.suppress(Exception):
            _facade._inflight_hunts.discard(session_id)
        mirror_error = _facade._mirror_swarm_status(session_id, "stopped")
        _facade._emit(session_id, {"type": "notice", "text": "force-stopped" + (f" (roster not updated: {mirror_error})" if mirror_error else "")})
    elif action in ("resume", "clear"):
        _facade._publish("/cmd/resume", {"swarm": session_id})
        mirror_error = _facade._mirror_swarm_status(session_id, "active", only_paused=True)
        _facade._emit(session_id, {"type": "notice", "text": "resumed" + (f" (roster not updated: {mirror_error})" if mirror_error else "")})
    elif action == "delete":
        # the sidebar trash lands here — same as pressing delete
        return _facade.session_close(session_id)
    return {"session": _facade._desk_session(session_id)}

@router.post("/api/console/sessions/{session_id}/decisions/{decision_id}")
def session_decision(session_id: str, decision_id: str, body: dict = Body(default={})):
    return {"session": _facade._desk_session(session_id)}

@router.delete("/api/console/sessions/{session_id}")
def session_close(session_id: str, _via_swarm_delete: bool = False):
    """Delete the chat: send the backend PAUSE then DELETE commands, then
    hard-stop any agent that ignored them, and remove the swarm's rows.

    DELETION GUARD (operator 2026-12-07: agents delete like engagements, but a
    swarm and its leader do NOT): a bare swarm id or leader-<id> is refused on
    the route — they leave through ops swarm delete only, which calls this
    internally with _via_swarm_delete=True. Workers (agent-NNNN-*) delete here."""
    if not _via_swarm_delete and _facade.re.match(r"^(?:leader-)?swarm-\d{4}-(?:\d{2}-){2}\d{6}$", session_id or ""):
        return JSONResponse(
            {"error": "that id is a swarm or its leader — delete it from the swarm's This Swarm page (or its Spawn row), not here"},
            status_code=409,
        )
    _facade._publish("/cmd/pause", {"swarm": session_id})
    _facade._publish("/cmd/delete", {"swarm": session_id})
    _facade._chat_forget(session_id)
    for a in _facade._live_agents(session_id, include_stopped=True):
        with _facade.contextlib.suppress(Exception):
            from suijin.server.mesh.bus import BusClient

            addr = _facade._bus_addr_direct()
            if addr:
                bc = BusClient()
                if bc.connect(addr[0], addr[1], "console-kill"):
                    bc.publish(f"/agent/{a['id']}/kill", {})
                    bc.close()
    _facade._publish("/cmd/stop", {"swarm": session_id})
    with _facade.contextlib.suppress(Exception):
        db = sqlite3.connect(str(_facade._swarm_db()), timeout=5)
        # Kill the agents by pid BEFORE touching rows — a heartbeat re-inserts a deleted row.
        # The pid column is optional in old stores: the bare SELECT used to raise there, the
        # suppress ate it, and every kill silently did nothing while the rows were deleted
        # anyway — the live process then re-inserted itself on its next heartbeat and the
        # "deleted" session resurrected as a ghost. Pids live in the lifecycle's
        # per-identity files (the roster has no pid column — field 2026-12-07); the
        # earlier schema-guard silently never killed on a real install.
        with _facade.contextlib.suppress(Exception):
            from suijin.server.swarm.lifecycle import kill_agent as _kill_agent

            for row in db.execute("SELECT id FROM agents WHERE swarm = ?", (session_id,)).fetchall():
                with _facade.contextlib.suppress(Exception):
                    _kill_agent(str(row[0]), 15)
        db.execute("UPDATE agents SET status = 'stopped' WHERE swarm = ?", (session_id,))
        # An intent the session owned can sit under another swarm name (anything filed before the
        # session's swarm existed); the engagement tag is what makes it this session's work.
        db.execute("DELETE FROM intents WHERE swarm = ? OR engagement = ?", (session_id, session_id))
        # ALL of the swarm's agent rows go — a stopped-only filter let a live row resurrect the
        # session in the scanner (ghost listings, 2026-11-29).
        db.execute("DELETE FROM agents WHERE swarm = ?", (session_id,))
        db.commit()
        db.close()
    # Hide the history record too: without engagement.json the recent-target
    # scanner cannot resurrect the deleted chat as a folder.
    with _facade.contextlib.suppress(Exception):
        _facade._kill_recorder(session_id)
    (_facade._eng_dir(session_id) / "engagement.json").unlink(missing_ok=True)
    # …and take the folder with it when nothing of value references the chat.
    # RULE 2 (devconsole-bugs, 2026-12-14): the prune is the part that actually
    # removes the chat from disk — swallowing its failure here made delete claim
    # success while the chat stayed listed and on disk. The cleanup continues
    # either way; the failure travels to the caller and is REPORTED.
    prune_error = ""
    try:
        _facade._prune_engagement(session_id)
    except Exception as prune_exc:  # noqa: BLE001 — reported, never silently eaten
        prune_error = f"{type(prune_exc).__name__}: {str(prune_exc)[:160]}"
    # An agent that was inside a model call when Delete landed can still write as it exits. Prune
    # again once it has gone (2026-11-28: a deleted engagement came back as a ghost on the
    # Engagements page). The prune itself leaves any live engagement alone.
    for delay in _facade.REPRUNE_DELAYS_S:

        def _prune_later(delay: float = delay, session: str = session_id) -> None:
            def _prune() -> None:
                with _facade.contextlib.suppress(Exception):
                    _facade._prune_engagement(session)

            timer = _facade.threading.Timer(delay, _prune)
            timer.daemon = True
            timer.start()

        _prune_later()
    with _facade._ring_lock:
        _facade._rings.pop(session_id, None)
        _facade._seqs.pop(session_id, None)
    _facade._remember(_facade._deleted_sessions, session_id)
    _facade._remember(_facade._deleted_at, session_id)
    _facade._rebuild_engagement_index(session_id)
    if prune_error:
        return JSONResponse(
            {"error": f"deleted from the list, but the disk folder could not be removed: {prune_error}"},
            status_code=500,
        )
    return {"ok": True}

__all__ = ['_session_exists', '_session_status', 'session_action', 'session_close', 'session_config', 'session_config_post', 'session_connection_reload', 'session_decision', 'session_events', 'session_export', 'session_message', 'session_queue_add', 'session_queue_remove', 'session_snapshot', 'sessions_create', 'sessions_list', 'sessions_saved']
