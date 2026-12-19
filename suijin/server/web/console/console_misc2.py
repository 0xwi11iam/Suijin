"""console_api · console_misc2 — moved out of misc_routes, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Body, HTTPException  # noqa: F401
from fastapi.responses import JSONResponse  # noqa: F401

import suijin.server.web.console_api as _facade  # the shared core + state

router = APIRouter()  # this domain's routes; assembled into the console router


def _submission_metadata(rec: dict, catalog: dict | None) -> dict:
    from suijin.server.tools.lib.submission_report import defaults

    meta = defaults(
        (catalog or {}).get("class") or rec.get("class") or "",
        str(rec.get("title") or ""),
        str(rec.get("target") or (catalog or {}).get("target") or ""),
    )
    db_path = _facade._swarm_db()
    if not db_path.is_file():
        return meta  # a fresh home: nothing stored yet — the defaults ARE the honest answer
    db = sqlite3.connect(str(db_path), timeout=5)
    try:
        db.execute(
            "CREATE TABLE IF NOT EXISTS finding_submission_meta ("
            "finding_id TEXT PRIMARY KEY, class TEXT, cwe TEXT, vrt TEXT, "
            "asset_type TEXT, cvss_version TEXT, severity_method TEXT, tester_ip TEXT, updated_at TEXT)"
        )
        row = db.execute(
            "SELECT class,cwe,vrt,asset_type,cvss_version,severity_method,tester_ip "
            "FROM finding_submission_meta WHERE finding_id=?", (rec["id"],)
        ).fetchone()
        if row:
            keys = ("class", "cwe", "vrt", "asset_type", "cvss_version", "severity_method", "tester_ip")
            meta.update({k: v for k, v in zip(keys, row, strict=False) if v})
        db.execute(
            "INSERT OR REPLACE INTO finding_submission_meta "
            "(finding_id,class,cwe,vrt,asset_type,cvss_version,severity_method,tester_ip,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (rec["id"], meta["class"], meta["cwe"], meta["vrt"], meta["asset_type"],
             meta["cvss_version"], meta["severity_method"], meta["tester_ip"],
             _facade.time.strftime("%Y-%m-%d %H:%M UTC", _facade.time.gmtime())),
        )
        db.commit()
    finally:
        db.close()
    return meta

def _write_submission_report(finding_id: str, platform: str) -> dict:
    from suijin.server.tools.lib.submission_report import render

    rec = next((f for f in _facade._findings() if str(f.get("id")) == str(finding_id)), None)
    if not rec:
        raise KeyError(finding_id)
    catalog = _facade._catalog_entry_for(rec)
    meta = _facade._submission_metadata(rec, catalog)
    evidence = _facade._finding_evidence(rec)
    target = rec.get("target") or (catalog or {}).get("target") or ""
    report_rec = {
        "title": rec.get("title") or (catalog or {}).get("title") or "Security finding",
        "description": _facade._finding_description(rec) or (catalog or {}).get("description") or rec.get("title") or "",
        "target": target,
        "severity": rec.get("severity") or "",
        "cvss": rec.get("cvssScore"),
        "evidencePaths": evidence,
    }
    markdown = render(report_rec, meta, platform, catalog)
    _facade.DESKTOP_DIR.mkdir(parents=True, exist_ok=True)
    slug = _facade.re.sub(r"[^a-z0-9]+", "-", str(report_rec["title"]).lower()).strip("-")[:60] or "finding"
    program = _facade.re.sub(r"[^a-z0-9]+", "-", target.lower()).strip("-")[:32] or "target"
    label = platform if platform != "other" else "all"
    name = f"{_facade.time.strftime('%Y-%m-%d')}_{program}_{label}_{slug}.md"
    path = _facade.DESKTOP_DIR / name
    counter = 2
    while path.exists():
        path = _facade.DESKTOP_DIR / f"{path.stem}-{counter}.md"
        counter += 1
    path.write_text(markdown, encoding="utf-8")
    return {"path": str(path), "platform": platform, "bytes": len(markdown.encode())}

def _explain_prompt(rec: dict, catalog: dict, evidence: list[str]) -> str:
    title = str(rec.get("title") or catalog.get("title") or "Security finding")
    target = rec.get("target") or catalog.get("target") or "unknown"
    severity = rec.get("severity") or "unknown"
    cvss = rec.get("cvssScore")
    description = catalog.get("description") or rec.get("description") or title
    names = ", ".join(_facade.Path(p).name for p in evidence) or "none listed"
    short = description[:1200]
    return f"""Review this finding for a bug-bounty researcher. Be concise (under 350 words) and use exactly these sections:

## Plain explanation
2-3 short paragraphs: what it is, where, how it works.

## Business impact
Who is affected and what an attacker can reach.

## Payability
Would a program pay? Realistic rating and reasons.

## Chance of acceptance
Low / Medium / High and why.

## Missing information
What is not proven and the exact evidence needed.

Finding: {title}
Asset: {target}
Severity: {severity}{f" (CVSS {cvss})" if cvss else ""}
Evidence: {names}
Description: {short}

Do not invent target behavior."""

def _write_explain_report(finding_id: str) -> dict:
    from suijin.server.platform.lib.config_loader import load_config
    from suijin.server.providers.lib import generate

    rec, catalog, evidence = _facade._explain_context(finding_id)
    prompt = _facade._explain_prompt(rec, catalog, evidence)
    cfg = load_config()
    # M1 = the main leader model (`model_1`); no alternate provider, no local
    # or heuristic model in this path.
    leader = str(cfg.get("model_1") or cfg.get("final_model_id") or "").strip()
    provider = str(cfg.get("provider") or "").strip().lower()
    if ":" in leader:
        head, rest = leader.split(":", 1)
        try:
            from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

            if head in PROVIDER_REGISTRY:
                provider, leader = head, rest
        except Exception:  # noqa: BLE001
            pass
    if leader:
        cfg["provider"] = provider or cfg.get("provider")
        cfg[f"{provider}_model"] = leader
        cfg["model_1"] = leader

    holder: dict = {}

    def run():
        holder["out"] = generate(
            [
                {"role": "system", "content": "You are a precise security reviewer. Return only the requested Markdown."},
                {"role": "user", "content": prompt},
            ],
            cfg,
            max_tokens=2000,
            retries=2,
        )

    import threading

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(120)
    if thread.is_alive():
        raise RuntimeError("main leader model timed out after 120 seconds")
    text = str(holder.get("out") or "").strip()
    if not text or text == "(empty response)" or text.startswith("Error:"):
        raise RuntimeError("main leader model returned no text" + (f": {text[:300]}" if text else ""))

    title = str(rec.get("title") or "finding")
    markdown = f"# Explain: {title}\n\n**Asset:** {rec.get('target') or 'unknown'}\n\n{text}\n"
    _facade.DESKTOP_DIR.mkdir(parents=True, exist_ok=True)
    slug = _facade.re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "finding"
    path = _facade.DESKTOP_DIR / f"{_facade.time.strftime('%Y-%m-%d')}_explain_{slug}.md"
    counter = 2
    while path.exists():
        path = _facade.DESKTOP_DIR / f"{path.stem}-{counter}.md"
        counter += 1
    path.write_text(markdown, encoding="utf-8")
    return {"path": str(path), "markdown": markdown}

def mode_tag(mode: str) -> str:
    """The engagement's tag in its display name (operator 2026-12-18): the folder and
    name read `GitHub VDP #1`, `GitHub BBP #2`, `GitHub Hunt #3` (pentest = Hunt) -
    the program, the kind of program, and the number that separates repeats."""
    return {"bbp": "BBP", "vdp": "VDP", "ctf": "CTF", "pentest": "Hunt"}.get(str(mode or "").strip().lower(), "Hunt")


def _hunt_identity(session: str, mission: str, generator=None) -> tuple[bool, str]:
    """THE AI NAMES AND HOMES THE HUNT BEFORE ANY AGENT RUNS.

    It is given one plain rule and trusted with the judgement: name the program the way the
    company spells it (PostHog, GitHub, Immutable), and say which program the mission is about.
    The syntax around it — `<Program> <TAG> #<n>` — is assembled here so the shape is always
    right. No hardcoded brand tables (operator 2026-12-05: "no hardcoded rules, let AI have
    sense"). On a missing program the engagement reports why and does NOT spawn.
    """
    meta = _facade._session_engagement_meta(session)
    mode = str(meta.get("mode") or "vdp").lower()
    # TELL THE MODEL WHAT THE NAME IS FOR (operator 2026-12-05: "the tool call to make a
    # folder or program name needs to tell them what it's for"). The program becomes the
    # folder and the name the operator sees; the home is where the hunt files. One clear
    # instruction, the answer taken as given — no enforcement gate beyond an empty name.
    messages = [{
        "role": "user",
        "content": (
            "You are naming a security engagement before it starts. Your answer becomes the "
            "engagement's FOLDER and its display name in the operator's sidebar, so spell it "
            "properly. Reply with ONE JSON object and nothing else:\n"
            '{"program": "<Program>", "home": "<host-or-slug>"}\n'
            "- program: the name of the company or product the mission targets, written the way "
            "that company writes its own name (Acme Corp, Globex, ExampleLabs, HackerOne). This is a "
            "proper name with its real capitalisation — never a domain, never all lowercase.\n"
            "- home: the host or lowercase word the engagement folder lives under "
            "(acmecorp.com, globex.example, examplelabs).\n"
            "If the mission names no company, use the host it targets.\n"
            f"MISSION: {mission[:1500]}"
        ),
    }]
    last = "no reply"
    for _attempt in (1, 2):
        raw = ""
        try:
            if generator is not None:
                raw = generator(messages)
            else:
                from suijin.server.platform.lib.config_loader import load_config, load_env
                from suijin.server.providers.lib import generate
                from suijin.server.swarm.worker_loop import _generate_with_retry

                load_env()
                # BOUNDED NAMING (field 2026-12-06): the naming call waits out the retry
                # cadence (4 tries ≈ 25s) but never holds the spawn past that — the
                # deterministic typed-target name takes over and the hunt starts.
                raw = _generate_with_retry(generate, messages, load_config(), None, max_attempts=4)
        except Exception as exc:  # noqa: BLE001 — the failure becomes the reason
            last = f"{type(exc).__name__}: {str(exc)[:120]}"
            continue
        program = home = ""
        match = _facade.re.search(r"\{.*\}", str(raw or ""), _facade.re.S)
        if match:
            with _facade.contextlib.suppress(Exception):
                data = _facade.json.loads(match.group(0))
                program = " ".join(str(data.get("program") or "").split())[:60]
                home = str(data.get("home") or "").strip()
        home = _facade.re.sub(r"^(?:https?://)?(?:www\.)", "", home, flags=_facade.re.I).strip("/ ").lower()[:60]
        if len(program) >= 2:
            # THE FOLDER IS THE PROGRAM AS THE MODEL SPELLED IT (operator 2026-12-05: "PostHog
            # is PostHog"). The host stays on the record for scope.
            # VERBATIM NAMES, NO TAGS (operator 2026-12-10: a name is a label for a
            # folder — "Google", not "Google VDP #1"). The number still separates
            # repeated hunts of one program.
            meta["name"] = f"{program} {mode_tag(mode)} #{_facade._next_hunt_number(program, mode)}"
            meta["target"] = program
            meta["targetLabel"] = program
            meta["host"] = home or program.lower()
            meta["name_source"] = "model"
            (_facade._eng_dir(session) / "engagement.json").write_text(_facade.json.dumps(meta, indent=2))
            return True, ""
        last = "the reply named no program"
    return False, last

def _worker_list(session: str) -> list[dict]:
    """The roster: every agent of the swarm, with what it is doing.

    A read that deletes nothing. (It used to delete this swarm's rows with a heartbeat older than
    ten minutes — a GET that destroyed the record of stopped agents. The coordinator's own sweep
    prunes dead rows; history lives in the engagement's journal.) Stopped agents stay visible —
    the operator must see what they stopped — and a long hunt shows its most recent ones."""
    try:
        conn = sqlite3.connect(str(_facade._swarm_db()), timeout=5)
        statuses = {r[0]: (r[1] or "") for r in conn.execute(
            "SELECT id, status FROM agents WHERE swarm = ?", (session,)).fetchall()}
        conn.close()
    except Exception:  # noqa: BLE001
        statuses = {}
    views = _facade._agent_views(session)
    out = []
    shown_stopped = 0
    for a in _facade._live_agents(session, include_stopped=True):
        st = (statuses.get(a["id"]) or "").lower()
        view = views.get(a["id"]) or {}
        state = str(view.get("state") or "")
        if st == "stopped" or a["dead"]:
            status = "stopped"
        elif st == "paused" or state in ("pausing", "paused"):
            status = "parked"
        elif state == "blocked":
            status = "failed"
        elif state in ("idle", "waiting"):
            status = "parked"  # alive and able, with nothing to do until the operator speaks
        else:
            status = "running"
        if status == "stopped":
            shown_stopped += 1
            if shown_stopped > _facade.ROSTER_STOPPED_CAP:
                continue
        worker = {
            "id": a["id"], "parentId": "", "name": a["id"], "status": status,
            "task": view.get("text") or a["lane"], "transcript": view.get("turns") or [], "role": "worker",
            "telemetry": {"hb_age": a["hb_age"], "boxed": a["boxed"], "state": state or None},
        }
        if view.get("error"):
            worker["error"] = view["error"]
        if view.get("model"):
            worker["model"] = view["model"]
        out.append(worker)
    return out

def _journaled_attachment_blocks(raw, occurred_at: str) -> list[dict]:
    """A journaled user.message's attachments → ConsolePublicMessage blocks.

    An image is journaled either as the client's data URL ({kind, value, name}) or in the
    validated shape ({kind, mediaType, data, name}); either way it is read back as the
    console's own image block ({type: image, mediaType, data, name}) so the transcript can
    show the picture again. A text or path file stays a labeled text block. Anything
    malformed is skipped, never raised: the transcript is a view of the journal, not its judge."""
    blocks: list[dict] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        kind, name = str(item.get("kind") or ""), str(item.get("name") or "")
        value = item.get("value")
        if kind == "image" and isinstance(item.get("data"), str) and item.get("mediaType"):
            blocks.append({"type": "image", "mediaType": str(item["mediaType"]), "data": item["data"],
                           "name": name or "image", "occurredAt": occurred_at})
            continue
        if not isinstance(value, str):
            continue
        if kind == "image":
            match = _facade.re.match(r"^data:([\w.+-]+/[\w.+-]+);base64,(.*)$", value, _facade.re.S)
            if match:
                blocks.append({"type": "image", "mediaType": match.group(1), "data": match.group(2),
                               "name": name or "image", "occurredAt": occurred_at})
            else:  # a malformed image is still the operator's file: show it as what it was named
                blocks.append({"type": "text", "text": f"[attached image: {name or 'image'}]",
                               "occurredAt": occurred_at})
        elif kind in ("text", "path"):
            what = "file" if kind == "text" else "file at path"
            blocks.append({"type": "text", "text": f"[attached {what}: {name or kind}]\n{value}",
                           "occurredAt": occurred_at})
    return blocks

def _messages_from(session: str) -> list[dict]:
    """Full transcript rebuild → ConsolePublicMessage[].

    CACHED BY THE FILE'S OWN STATE (efficiency pass 2026-12-02). This is called on every
    snapshot poll (350ms while streaming); rebuilding the whole transcript each time was
    O(events) per request per session — fine for one engagement, ruinous for tens of parallel
    ones. The cache key is (size, mtime_ns) of events.jsonl, so any new record invalidates it
    and nothing else does. The returned list is shared: callers must not mutate it."""
    f = _facade._eng_dir(session) / "events.jsonl"
    try:
        st = f.stat()
        key = (st.st_size, st.st_mtime_ns)
    except OSError:
        key = (0, 0)
    with _facade._messages_lock:
        hit = _facade._messages_cache.get(session)
        if hit and hit[0] == key:
            return hit[1]
    out: list[dict] = []
    for r in _facade._ev_records(session):
        kind = r.get("kind")
        if kind == "assistant.message" and str(r.get("phase") or "") == "thought":
            out.append({"role": "assistant", "content": [{"type": "reasoning", "text": str(r.get("content") or ""), "occurredAt": str(r.get("ts") or "")}]})
        elif kind == "assistant.message" and str(r.get("phase") or "") == "error":
            continue  # the error travels as the error event (the red box) — plain-copying it here printed every failure twice (2026-11-30)
        elif kind == "assistant.message" and str(r.get("phase") or "") in ("say", "step"):
            continue  # THE SAY travels as the say event (spoken once). Copied here as plain text
            # too, every say-line rendered twice ("double vision", operator 2026-11-30).
        elif kind == "assistant.message":
            out.append({"role": "assistant", "content": [{"type": "text", "text": str(r.get("content") or ""), "occurredAt": str(r.get("ts") or "")}]})
        elif kind == "assistant.reasoning":
            out.append({"role": "assistant", "content": [{"type": "reasoning", "text": str(r.get("content") or ""), "occurredAt": str(r.get("ts") or "")}]})
        elif kind == "user.message":
            # THE USER BLOCK CARRIES ITS STAMP (field 2026-12-06): the first thought's
            # duration is measured from the message it thinks about — without this the
            # first thought of every turn read 0.1s after a reload.
            # Its attachments ride in the same message (the console reads images back as
            # {type: image, mediaType, data}; text files stay labeled text blocks) so a
            # reloaded transcript still shows what was sent.
            out.append({"role": "user", "content": [
                {"type": "text", "text": str(r.get("content") or ""), "occurredAt": str(r.get("ts") or "")},
                *_facade._journaled_attachment_blocks(r.get("attachments"), str(r.get("ts") or "")),
            ]})
        elif kind == "tool.call":
            out.append({"role": "assistant", "content": [{"type": "tool_use", "id": str(r.get("id") or ""),
                        "name": str(r.get("name") or "tool"), "input": r.get("args") or {}, "occurredAt": str(r.get("ts") or "")}]})
        elif kind == "tool.result":
            # THE LAST RESULT FOR A CALL WINS (job system, 2026-12-05): a long command first
            # records a placeholder, then its real output under the same call id. The rebuild
            # shows the final one; an earlier record for the same id is replaced.
            block = {"type": "tool_result", "tool_use_id": str(r.get("id") or ""),
                     "content": str(r.get("output") or "")[:_facade.TOOL_OUTPUT_CAP],
                     "occurredAt": str(r.get("ts") or "")}
            replaced = False
            for message in reversed(out):
                for existing in message["content"]:
                    if existing.get("type") == "tool_result" and existing.get("tool_use_id") == block["tool_use_id"]:
                        existing.update(block)
                        replaced = True
                        break
                if replaced:
                    break
            if not replaced:
                out.append({"role": "assistant", "content": [block]})
    # BOUNDED ON PURPOSE (operator 2026-12-02: "kill massive memory use or any kind of massive
    # cache"). Eight sessions' transcripts at most; the oldest is evicted first. A cache that can
    # grow without a ceiling is how a long-running console eats a machine.
    with _facade._messages_lock:
        if session not in _facade._messages_cache and len(_facade._messages_cache) >= 8:
            _facade._messages_cache.pop(next(iter(_facade._messages_cache)), None)
        _facade._messages_cache[session] = (key, out)
    return out

def _leader_tool(session: str, name: str, clean: dict) -> object:
    """The leader-only tools' handlers: one gate, each verb on the existing machinery.

    The role gate already ran in _chat_tool (leader_refusal) — this function is
    only ever reached by a leader chat. Nothing here has a private side effect:
    messages go through mesh_channels.publish, spawns through ops_api's one
    spawn path, clock changes through hunt_clock, stops through lifecycle.
    """
    import time as _time

    from suijin.server.swarm import hunt_clock, mesh_channels, registry

    swarm_id = _facade._leader_swarm_id(session)
    if not swarm_id:
        return {"error": "no swarm bound to this session"}

    if name == "swarm_message":
        agent = str(clean.get("agent_id") or "").strip()
        text = str(clean.get("text") or "").strip()[:2000]
        if not agent or not text:
            return {"error": "swarm_message needs agent_id and text"}
        if agent not in _facade._swarm_member_ids(swarm_id):
            return {"error": f"{agent} is not a member of this swarm"}
        envelope = mesh_channels.publish(kind="swarm", slug=swarm_id, sender=session, role="leader",
                                         body=text, to=agent)
        return {"ok": True, "msg_id": envelope.get("msg_id"), "to": agent}

    if name == "swarm_broadcast":
        text = str(clean.get("text") or "").strip()[:2000]
        if not text:
            return {"error": "swarm_broadcast needs text"}
        # @everyone is expanded AT PUBLISH to the real members: one mechanism, not two
        from suijin.server.swarm import mesh_mentions

        members = _facade._swarm_member_ids(swarm_id)
        mentions = mesh_mentions.expand_mentions(text + " @everyone", members)
        envelope = mesh_channels.publish(kind="swarm", slug=swarm_id, sender=session, role="leader",
                                         body=text, mentions=mentions)
        return {"ok": True, "msg_id": envelope.get("msg_id"), "mentions": sorted(set(mentions))}

    if name in ("pause_swarm", "resume_swarm", "swarm_stop"):
        # A LEADER CONTROLS ITS OWN SWARM ONLY (operator 2026-12-18: "leader stuff is
        # for swarms, make sure no cross contamination"): swarm_id is fixed from the
        # session (leader-<swarm>), never a request argument - a leader cannot name
        # another swarm, and the fleet-wide verbs live on the operator's surfaces.
        if name in ("pause_swarm", "resume_swarm"):
            definition = registry.load(swarm_id) or {}
            if definition.get("clock"):
                if name == "pause_swarm":
                    hunt_clock.paused(definition["clock"], now=_time.time())
                else:
                    hunt_clock.resumed(definition["clock"], now=_time.time())
                registry.save(definition)
        topic = {"pause_swarm": "/cmd/pause", "resume_swarm": "/cmd/resume", "swarm_stop": "/cmd/stop"}[name]
        _facade._publish(topic, {"swarm": swarm_id})
        return {"ok": True, "action": name, "swarm": swarm_id}

    if name == "extend_clock":
        try:
            seconds = int(clean.get("seconds") or 0)
        except (TypeError, ValueError):
            return {"error": "seconds must be a number"}
        if seconds <= 0:
            return {"error": "extend_clock needs a positive number of seconds"}
        definition = registry.load(swarm_id) or {}
        if not definition.get("clock"):
            definition["clock"] = hunt_clock.arm(definition.get("brain"), now=_time.time()) or {
                "limit_s": 0, "armed_at": _time.time(), "paused_ms": 0, "extensions_s": 0}
        hunt_clock.extend(definition["clock"], seconds)
        registry.save(definition)
        from suijin.server.swarm import audit

        with _facade.contextlib.suppress(Exception):
            folder = registry.find_folder(swarm_id)
            if folder is not None:
                audit.append(folder, "swarm.clock_extended", "leader", {"seconds": seconds})
        return {"ok": True, "extensions_s": int(definition["clock"].get("extensions_s") or 0)}

    if name == "swarm_status":
        import sqlite3 as _sq3

        rows: list[dict] = []
        with _facade.contextlib.suppress(Exception):
            conn = _sq3.connect(str(_facade._swarm_db()), timeout=5)
            try:
                for r in conn.execute(
                    "SELECT id, status, current_intent, last_heartbeat FROM agents WHERE swarm = ? ORDER BY id",
                    (swarm_id,),
                ).fetchall():
                    alive = bool(r[3] and r[3] > _time.time() - 30)
                    rows.append({"id": r[0], "status": r[1], "working_on": r[2], "alive": alive})
            finally:
                conn.close()
        definition = registry.load(swarm_id) or {}
        return {
            "swarm": swarm_id,
            "status": definition.get("status"),
            "agents": rows,
            "queue": _facade._open_intents_summary(swarm_id),
            "clock": {"left_s": hunt_clock.remaining(definition.get("clock"), _time.time()),
                      "limit_s": (definition.get("clock") or {}).get("limit_s"),
                      "extensions_s": (definition.get("clock") or {}).get("extensions_s", 0)},
            "spend_usd": round(hunt_clock.spent_usd(swarm_id), 4),
            "spend_cap_usd": hunt_clock.effective_spend_cap(definition.get("brain")),
        }

    if name == "stop_agent":
        agent = str(clean.get("agent_id") or "").strip()
        if not agent:
            return {"error": "stop_agent needs agent_id"}
        if agent not in _facade._swarm_member_ids(swarm_id):
            return {"error": f"{agent} is not a member of this swarm"}
        reason = str(clean.get("reason") or "")[:200]
        from suijin.server.swarm import audit, lifecycle

        ok = False
        with _facade.contextlib.suppress(Exception):
            ok = bool(lifecycle.kill_agent(agent, 15))
        with _facade.contextlib.suppress(Exception):
            folder = registry.find_folder(swarm_id)
            if folder is not None:
                audit.append(folder, "agent.stopped", "leader", {"agent": agent, "reason": reason})
        return {"ok": ok, "agent": agent, "reason": reason}

    if name == "spawn_agent":
        try:
            host = max(0, int(clean.get("host") or 0))
            boxed = max(0, int(clean.get("boxed") or 0))
        except (TypeError, ValueError):
            return {"error": "host and boxed must be numbers"}
        if host + boxed < 1:
            return {"error": "spawn_agent needs at least one agent (host or boxed)"}
        if host > 8 or boxed > 16:
            return {"error": "too many at once: at most 8 host and 16 boxed"}
        from suijin.server.web import ops_api

        definition = registry.load(swarm_id) or {}
        mission = str(clean.get("lanes") or definition.get("title") or "")[:500]
        spawned, error = ops_api._spawn_agents(
            swarm_id, mission, host, boxed,
            mode=str(definition.get("mode") or ""), permissions=str(definition.get("permissions") or ""),
            agent_kind="swarm")
        if error:
            return {"error": error[0].get("error"), **({"spawned": error[0]["spawned"]} if error[0].get("spawned") else {})}
        return {"ok": True, **spawned}

    if name == "read_agent":
        agent = str(clean.get("agent_id") or "").strip()
        if not agent:
            return {"error": "read_agent needs agent_id"}
        if agent not in _facade._swarm_member_ids(swarm_id):
            return {"error": f"{agent} is not a member of this swarm"}
        folder = registry.find_folder(swarm_id)
        agent_dir = (folder / "agents" / agent) if folder is not None else None
        journal_tail: list[str] = []
        if agent_dir is not None and (agent_dir / "events.jsonl").is_file():
            lines = (agent_dir / "events.jsonl").read_text(errors="replace").splitlines()[-20:]
            journal_tail = [ln[:500] for ln in lines]
        thread: list[str] = []
        with _facade.contextlib.suppress(Exception):
            base = mesh_channels.node_dir("swarm", swarm_id, agent)
            from suijin.server.swarm import mesh_channels as _mc

            for direction in ("in", "out"):
                for path in _mc._seq_files(base / "mesh" / direction)[-2:]:
                    for entry in _mc.read_entries(path)[-10:]:
                        thread.append(f"[{direction}] {entry.get('from')}: {str(entry.get('body') or '')[:300]}")
        return {"agent": agent, "mesh_thread": thread[-20:], "journal_tail": journal_tail}

    if name == "file_finding":
        title = str(clean.get("title") or "").strip()
        if not title:
            return {"error": "file_finding needs a title"}
        severity = str(clean.get("severity") or "info").strip().lower()
        finding = {
            "title": title[:200],
            "severity": severity,
            "detail": str(clean.get("detail") or "")[:4000],
            "author": "leader",
            "swarm": swarm_id,
            "at": _facade._now_iso(),
        }
        folder = registry.find_folder(swarm_id)
        if folder is None:
            return {"error": "this swarm has no folder to file into"}
        (folder / "findings").mkdir(parents=True, exist_ok=True)
        with open(folder / "findings" / "leader-findings.jsonl", "a", encoding="utf-8") as fh:
            fh.write(_facade.json.dumps(finding, ensure_ascii=False) + "\n")
        return {"ok": True, "finding": finding}

    return {"error": f"unknown leader tool {name!r}"}


__all__ = ['_explain_prompt', '_hunt_identity', '_journaled_attachment_blocks', '_leader_tool', '_messages_from', '_submission_metadata', '_worker_list', '_write_explain_report', '_write_submission_report']
