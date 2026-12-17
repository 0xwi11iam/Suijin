"""console_api · devconsole — moved out of the one file, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException  # noqa: E402,F401
from fastapi.responses import JSONResponse  # noqa: E402,F401

import suijin.server.web.console_api as _facade  # the shared core + state

router = APIRouter()  # this domain's routes; assembled into the console router

def devconsole_command(cmd: str) -> str:
    """THE DEV CONSOLE (operator 2026-12-09): direct backend commands, no AI call.
    Runs in-process against the same machinery the console uses; results return as
    text for the overlay. Clearly marked dev-only — not an operator surface."""
    parts = str(cmd or "").strip().split(None, 1)
    if not parts:
        return "empty command — try help"
    verb, rest = parts[0].lower(), (parts[1] if len(parts) > 1 else "")
    out: list[str] = []
    try:
        if verb == "help":
            # One line per command, each with what it is FOR (the window renders these as
            # the readable list + the inline hints; the em dash is the description mark).
            return ("commands: sessions — list every chat and engagement | "
                    "msg <session> <text> — deliver a message to a chat | "
                    "pause/resume/stop <session> — hold, release or stop a running turn | "
                    "delete <session> — close and remove a chat | "
                    "jobs — list background tool jobs | job <id> — one job's state and output | "
                    "kill <job> — drop a job from the registry | "
                    "agents [swarm] — every swarm and its agents | "
                    "findings — the newest findings, by severity | "
                    "data <store> — one data-hub store as JSON | "
                    "scope — the scope patterns in force | "
                    "capture start|stop <target> — record browser traffic for a target | "
                    "errors <session> — that chat's last error records | "
                    "doctor — the health summary | "
                    "spawn <title> [target] — create a swarm session | "
                    "notify <text> — emit a notice into the default chat | "
                    "config [key] [value] — read or write a config key | "
                    "open <route> — navigate the console | "
                    "py <expr> — run backend python (dev escape hatch)")
        if verb == "sessions":
            for e in (_facade.engagements_list().get("engagements") or []):
                out.append(f"{e.get('id')}  ({e.get('kind') or '?'})")
            return "\n".join(out) or "(no sessions)"
        if verb == "msg":
            sp = rest.split(None, 1)
            if len(sp) < 2:
                return "usage: msg <session> <text>"
            result = _facade._chat_message(sp[0], sp[1])
            return f"delivered to {sp[0]}"
        if verb in ("pause", "resume"):
            if not rest.strip():
                return f"usage: {verb} <session>"
            if rest in _facade._chat_running:
                if verb == "pause":
                    _facade._chat_paused.add(rest)
                else:
                    _facade._chat_paused.discard(rest)
                return f"{rest}: {verb}d (held at the round boundary)"
            return f"{rest} is not running"
        if verb == "stop":
            _facade._publish("/cmd/stop", {"swarm": rest} if rest else {})
            return f"stop sent for {rest or 'everything'}"
        if verb == "delete":
            # RULE 2 (devconsole-bugs, 2026-12-14): delete either deletes or reports
            # the failure — "deleted <id>" is said only when the deletion happened.
            result = _facade.session_close(rest)
            if isinstance(result, JSONResponse):
                try:
                    return f"refused: {_facade.json.loads(result.body).get('error')}"
                except Exception:
                    return f"refused (HTTP {result.status_code})"
            if isinstance(result, dict) and result.get("error"):
                return f"delete FAILED — {result['error']}"
            return f"deleted {rest}"
        if verb == "jobs":
            if not _facade._CHAT_JOBS:
                return "(no jobs)"
            for jid, job in _facade._CHAT_JOBS.items():
                out.append(f"{jid}  {job.get('name')}  {job.get('state')}  {str(job.get('text'))[:60]}")
            return "\n".join(out)
        if verb == "job":
            job = _facade._CHAT_JOBS.get(rest.strip())
            if not job:
                return f"no job '{rest.strip()}'"
            return f"{rest.strip()}  {job.get('name')}  {job.get('state')}\n{str(job.get('text'))[:2000]}"
        if verb == "kill":
            job = _facade._CHAT_JOBS.pop(rest.strip(), None)
            if not job:
                return f"no job '{rest.strip()}'"
            job["state"] = "killed"
            return f"killed {rest.strip()} ({job.get('name')}) \u2014 if its thread is still running it finishes in the background; its result is dropped from the registry"
        if verb == "data":
            store = rest.strip() or "swarms"
            return _facade.json.dumps(_facade._chat_tool("_default", "suijin_data", {"what": store}), indent=2)[:3000]
        if verb == "agents":
            from suijin.server.swarm import registry as _reg

            rows = []
            for row in _reg.list_swarms(include_legacy=False):
                rows.append(f"{row.get('title')}: {', '.join(_facade._agent_names(str(row.get('id')))) or 'no agents'}")
            return "\n".join(rows) or "(no swarms)"
        if verb == "findings":
            import sqlite3 as _sq

            db_path = _facade._swarm_db()
            if not db_path.is_file():
                return "(no swarm db)"  # a fresh home: honest empty, never a crash
            conn = _sq.connect(str(db_path), timeout=3)
            try:
                rows = conn.execute("SELECT title, severity FROM findings ORDER BY created_at DESC LIMIT 15").fetchall()
                return "\n".join(f"[{r[1]}] {r[0]}" for r in rows) or "(no findings)"
            except _sq.Error:
                return "(no findings table)"
            finally:
                conn.close()
        if verb == "scope":
            from suijin.server.tools.lib.transport_guards import scope_patterns

            pats = scope_patterns()
            return f"{len(pats)} patterns\n" + "\n".join(pats[:20]) if pats else "NO SCOPE WALLS (patterns: none)"
        if verb == "capture":
            # the CLI's capture verb, reachable from the dev console too:
            # `capture start example.com` / `capture stop example.com`
            import io as _io
            from contextlib import redirect_stdout as _rso

            from suijin.modules.console.lib.cli import run_capture_cmd

            cp = rest.split(None, 1)
            action = cp[0] if cp else ""
            target = cp[1].strip() if len(cp) > 1 else ""
            buf = _io.StringIO()
            with _rso(buf):
                code = run_capture_cmd(action, target)
            return buf.getvalue().strip() or f"capture {action} exit {code}"
        if verb == "errors":
            # THE REAL SOURCE (devconsole-bugs, 2026-12-14): the swarm db never had
            # an events table — the errors an operator cares about are JOURNALED, in
            # the engagement's events.jsonl (kind assistant.message, phase error).
            session = rest.strip()
            if not session:
                return "usage: errors <session>"
            journal = _facade._eng_dir(session) / "events.jsonl"
            if not journal.is_file():
                return "(no errors recorded)"
            recs: list[str] = []
            for line in journal.read_text(errors="replace").splitlines():
                with _facade.contextlib.suppress(Exception):
                    record = _facade.json.loads(line)
                    if record.get("kind") == "assistant.message" and str(record.get("phase") or "") == "error":
                        recs.append(str(record.get("content") or ""))
            return "\n".join(recs[-10:]) or "(no errors recorded)"
        if verb == "doctor":
            d = _facade._chat_doctor()
            return d.get("summary") or _facade.json.dumps(d)[:200]
        if verb == "spawn":
            sp = rest.split(None, 1)
            title = sp[0] if sp else "dev swarm"
            target = sp[1] if len(sp) > 1 else "general"
            body = {"title": title, "mission": title, "spawn": True, "kind": "engagement", "target": target}
            created = (_facade.sessions_create(body) or {}).get("session") or {}
            return f"spawned: {created.get('id')} — title {created.get('title')}"
        if verb == "notify":
            _facade._emit("_default", {"type": "notice", "text": rest})
            return "notice emitted"
        if verb == "config":
            from suijin.modules.platform.lib.config_loader import _write_config, load_config

            kp = rest.strip().split(None, 1)
            key = kp[0] if kp else ""
            cfg = load_config() or {}
            if not key:
                return "\n".join(f"{k} = {_facade.json.dumps(v)[:80]}" for k, v in sorted(cfg.items()) if isinstance(v, (str, int, float, bool)))
            if len(kp) == 1:
                return f"{key} = {_facade.json.dumps(cfg.get(key))}"
            raw = kp[1].strip()
            try:
                value = _facade.json.loads(raw)
            except Exception:
                value = raw
            cfg[key] = value
            ok = _write_config(cfg)
            return f"{key} = {_facade.json.dumps(value)} ({'written' if ok else 'WRITE FAILED'})"
        if verb == "open":
            # frontend-side navigation lives in the overlay; the backend echoes for completeness
            return f"open {rest.strip()} \u2014 handled by the overlay"
        if verb == "py":
            # DEV ESCAPE HATCH (operator 2026-12-09): backend python, clearly marked.
            # REPL SEMANTICS for the value (quirk 2026-12-14): a single expression's
            # value is printed — `py 1+1` answers `2`, not "(no output)". Statements
            # and multi-line bodies still work through the exec-mode fallback.
            import io as _io
            from contextlib import redirect_stdout as _rso

            buf = _io.StringIO()
            with _rso(buf):
                try:
                    import sys as _sys

                    try:
                        code = compile(rest, "<dev-console>", "single")
                    except SyntaxError:
                        code = compile(rest, "<dev-console>", "exec")
                    exec(code, {"api": _sys.modules[__name__], "json": _facade.json, "time": _facade.time})
                except Exception as e:
                    print(f"{type(e).__name__}: {e}")
            return buf.getvalue().strip("\n") or "(no output)"
        return f"unknown command '{verb}' \u2014 try help"
    except Exception as e:  # noqa: BLE001 — the console reports, never crashes
        return f"{type(e).__name__}: {str(e)[:200]}"


__all__ = ['devconsole_command']
