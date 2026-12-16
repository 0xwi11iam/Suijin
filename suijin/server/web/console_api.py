"""console_api — the Suijin API adapter behind the vendored console UI.

The frontend (server/web/console-ui) speaks the dashboard HTTP contract.
This module implements every path it calls, translated to REAL Suijin
state: swarm.db, the engagement tree, the bus, config.json, the tool
registry. No demo data — if Suijin isn't running, the UI shows that.

Sessions map to swarms: a console session id IS an engagement/swarm
name. "New swarm" starts a real hunt (run_swarm_hunt in a thread);
typing into the composer steers via /cmd/steer; stop publishes
/cmd/stop. Events stream from the engagement's events.jsonl (what the
agents already emit) with per-session monotonic sequences.

Read-only except where an operator acts: create session (hunt), steer,
stop, settings PATCH, engagement create. Binds 127.0.0.1 by the web
server's run_web().
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import replace
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse

from suijin.server.web import ops_common

logger = logging.getLogger(__name__)

router = APIRouter()

SCHEMA_VERSION = 1
HB_DEAD_S = ops_common.LIVE_HEARTBEAT_S  # ONE liveness opinion (was 30 here, 90 elsewhere)
# What `POST /api/console/sessions/{id}/{action}` understands. Anything else is a 400, not a
# silent 200 that looks like success.
SESSION_ACTIONS = ("cancel", "pause", "stop", "resume", "force-stop", "clear", "delete")
ROSTER_STOPPED_CAP = 40  # stopped agents stay visible in a session's roster; a long hunt shows its most recent ones
REPRUNE_DELAYS_S = (20.0, 90.0)  # Delete prunes again after these delays: an agent mid-call can still write as it exits

# ── workspace paths ──────────────────────────────────────────────


def _ws() -> Path:
    """The SWARM workspace root (~/.suijin) — same root the coordinator,
    the data layer and the engagement tree use. NOT the config dir."""
    with contextlib.suppress(Exception):
        from suijin.server.platform.lib.workspace import base_dir

        return base_dir()
    return Path.home() / ".suijin"


def _config_path() -> Path:
    # THE config-file path opinion lives in config_loader (rule 4): SUIJIN_CONFIG
    # overrides must steer writers too, or writes land in a file no reader opens
    # (Beta retest5: every Settings PATCH silently dropped on the QA instance).
    from suijin.modules.platform.lib.config_loader import CONFIG_PATH

    return Path(CONFIG_PATH)


def _swarm_db() -> Path:
    return _ws() / "swarm" / "swarm.db"


def _coordinator_log_hint() -> str:
    """Last line of THIS home's swarm-coordinator log — the failed-hunt hint.

    THE WORKSPACE OPINION (QA isolation, 2026-12-13): logs_dir() follows the
    SUIJIN_WORKSPACE override, so a QA instance reads its own coordinator log —
    the old Path.home() default leaked the operator's real log into the QA
    error message. Empty string when there is no log; callers render nothing."""
    with contextlib.suppress(Exception):
        from suijin.server.platform.lib.workspace import logs_dir

        log = logs_dir() / "swarm-coordinator.log"
        lines = log.read_text(errors="replace").strip().splitlines()
        if lines:
            return lines[-1]
    return ""


def _eng_dir(name: str) -> Path:
    slug = "_default" if name in ("default", "") else name
    # TRAVERSAL GUARD (field 2026-12-06, review): session ids name real
    # folders, and both this join and find_folder's legacy join are lexical —
    # `DELETE /api/console/sessions/..` resolved to the workspace ROOT and the
    # prune rmtree'd the whole tree. An id with separators or a bare dot
    # segment quarantines to a folder nothing else reads: lookups miss,
    # deletes no-op, and nothing outside the engagements root is touched.
    if slug in (".", "..") or "/" in slug or "\\" in slug or "\x00" in slug:
        return _ws() / "engagements" / ".invalid-ids" / re.sub(r"[^A-Za-z0-9_-]+", "_", slug)[:80]
    # the Targets layout first when the folder moved there (S0 migration, 2026-11-29)
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry
        found = registry.find_folder(slug, legacy_root=_ws() / "engagements")
        if found is not None:
            return found
    return _ws() / "engagements" / slug


def _registry_default_model(provider_key: str) -> str:
    """A provider's own default model, from its registry spec (one source)."""
    with contextlib.suppress(Exception):
        from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

        return str(getattr(PROVIDER_REGISTRY.get(provider_key), "default_model", "") or "")
    return ""


def _active_model_id(cfg: dict) -> str:
    """The model the operator actually configured — never a guessed literal.

    Three surfaces used to fall back to "glm-5.3" (audit 2026-12-02), so the
    Models page reported a Z.ai model as running while the composer showed a
    different provider's. Empty means "nothing configured", which the UI can
    state honestly instead of inventing an id.
    """
    with contextlib.suppress(Exception):
        from suijin.modules.platform.lib.config_loader import active_model

        return str(active_model(cfg or {}) or "")
    return ""


def _cfg() -> dict:
    with contextlib.suppress(Exception):
        from suijin.modules.platform.lib.config_loader import load_config

        return load_config() or {}
    return {}


def _cfg_save(update: dict) -> dict:
    """Update config.json atomically (keys only — never credentials)."""
    path = _config_path()
    try:
        data = json.loads(path.read_text()) if path.exists() else {}
    except Exception:  # noqa: BLE001
        data = {}
    data.update(update)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)
    return data


def _slug(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(title or "hunt").lower()).strip("-")
    return (s or "hunt")[:48]


#: a title longer than this is cut (the first clause, or a word boundary)
TITLE_CAP = 64
#: where a sentence may be cut into a clause that stands on its own
_CLAUSE_BREAK = re.compile(r"[,;:—–]|\s-\s|\s\(")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


def _short_title(text: str, cap: int = TITLE_CAP) -> str:
    """The title a sidebar shows: the first sentence of the text — or its first clause when that
    sentence runs long — cut at a word boundary and never inside a host or a path.

    The DISPLAY title only. The whole text stays the mission (engagement.json ``description``):
    an idle agent works the mission, and a title is not one. Until 2026-11-28 the session's title
    was the whole prompt, and the sidebar showed every word of it."""
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    sentence = _SENTENCE_END.split(text, maxsplit=1)[0].strip() or text
    if len(sentence) <= cap:
        return sentence
    clause = _CLAUSE_BREAK.search(sentence)
    if clause and 16 <= clause.start() <= cap:
        return sentence[: clause.start()].rstrip(" (")
    head = sentence[:cap]
    cut = head.rfind(" ")
    if cut < cap // 2:
        cut = head.rfind("/")  # a path: its segments are its words
    if cut < cap // 2:
        cut = cap  # one long token with no boundary at all
    return head[:cut].rstrip(" ,;:—-(/") + "…"


from suijin.server.platform.lib.swallow import now_iso as _now_iso_ms  # ONE stamp format (rule 4)


def _now_iso() -> str:
    return _now_iso_ms(ms=True)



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
    with contextlib.suppress(Exception):
        conn = sqlite3.connect(str(_swarm_db()), timeout=3)
        conn.row_factory = sqlite3.Row
        return conn
    return None


# ── per-session event ring (sequence-monotonic) ──────────────────

_seqs: dict[str, int] = {}
_rings: dict[str, deque] = {}
_ring_lock = threading.RLock()  # reentrant: _ring_append runs inside the lock too
MAX_RING = 600  # events kept per session — plenty for a live view on a normal laptop; the
# journal on disk is the archive. (Memory pass 2026-12-02: no unbounded growth, but no
# aggressive trimming either — operator: "don't be too crazy with truncation and ringing".)
TOOL_OUTPUT_CAP = 1_000_000  # EXACT OUTPUT (operator 2026-12-02: "no truncation or
# modification in any way from our part"). One megabyte is an emergency valve for a runaway
# process, not an editing decision: normal command output arrives whole, whitespace intact.
_event_offsets: dict[str, int] = {}  # session → byte offset into events.jsonl
# ── ring memory ceiling (operator 2026-12-03: a 22 GB python process) ────────────────────
# The leak was not one session: every engagement ever opened kept a 600-event ring, and each
# tool result in a ring may hold up to a megabyte. Dozens of sessions × hundreds of megabytes
# = the RAM the machine lost. Two ceilings, both generous: 12 live rings, 8 MB per ring.
RING_MAX_BYTES = 8_000_000
RING_MAX_SESSIONS = 12
_ring_bytes: dict[str, int] = {}
_ring_touch: dict[str, float] = {}  # per-session last-append time — eviction is LRU


def _ring_push_locked(session: str, payload: dict) -> None:
    """Append one shaped event to a session's ring, honouring both ceilings.
    Caller holds _ring_lock. Never raises."""
    while len(_rings) >= RING_MAX_SESSIONS and session not in _rings:
        # EVICT THE COLDEST RING, not the oldest-created one: insertion-order eviction could
        # drop the session being actively streamed while idle pages kept their slots warm.
        # Eviction drops only the RAM cache — _seqs and _event_offsets stay, so sequences
        # continue monotonically and a client's cursor survives the eviction (a re-primed
        # ring used to restart sequences at 1 below the cursor and froze the live view).
        coldest = min(_rings, key=lambda s: _ring_touch.get(s, 0.0))
        _rings.pop(coldest, None)
        _ring_bytes.pop(coldest, None)
        _ring_touch.pop(coldest, None)
    ring = _rings.setdefault(session, deque(maxlen=MAX_RING))
    ring.append(payload)
    _ring_touch[session] = time.time()
    try:
        _ring_bytes[session] = _ring_bytes.get(session, 0) + len(str(payload))
    except Exception:  # noqa: BLE001 — a size estimate must never break delivery
        _ring_bytes[session] = _ring_bytes.get(session, 0)
    while ring and _ring_bytes[session] > RING_MAX_BYTES:
        removed = ring.popleft()
        try:
            _ring_bytes[session] -= len(str(removed))
        except Exception:  # noqa: BLE001
            _ring_bytes[session] = 0
    if not ring:
        _ring_bytes[session] = 0


def _ring_append(session: str, payload: dict) -> None:
    """Append one shaped event to a session's ring, honouring both ceilings. Never raises."""
    with _ring_lock:
        _ring_push_locked(session, payload)



# ── chat mode: the operator's conversation with Suijin (never spawns a hunt) ─
# A turn is one thread per session. Its finished records are appended to events.jsonl like any
# agent's, AND ringed the moment they exist — so the poller must skip the ones it already rang
# (`_chat_streamed`) or the operator would read every reply twice.
_chat_running: set[str] = set()
_chat_paused: set[str] = set()
_chat_named: set[str] = set()
_CHAT_JOBS: dict[str, dict] = {}  # job id -> {session, name, state, text} — finished results reach the AI via the journal
#: a gated tool still running at this many seconds becomes a job; a faster one
#: answers synchronously (restored 2026-12-13: Thread.join(timeout) returns None
#: unconditionally, so the old `if runner.join(10.0)` never fired and EVERY
#: gated tool became a job — the sync promise the block's comment once made)
_CHAT_JOB_GATE_S = 10.0
_chat_cancel: dict[str, threading.Event] = {}
_chat_queue: dict[str, list[dict]] = {}  # messages sent while a turn was answering: {text, attachments}
_chat_lock = threading.Lock()
_chat_streamed: dict[str, set[int]] = {}
CHAT_USER_CAP = 20000  # characters of one operator message kept


def _new_event_records(session: str) -> list[dict]:
    """Only the NEW tail of events.jsonl since the last read (the file
    grows while agents work — re-reading it all every poll throttled the
    whole console)."""
    f = _eng_dir(session) / "events.jsonl"
    if not f.exists():
        return []
    # OFFSET RMW IS LOCKED (field 2026-12-06, review): session_events runs on
    # the threadpool — two concurrent polls could both read the same stored
    # offset and re-append the same records as NEW events with fresh
    # sequences, which replayed duplicates into every client cursor.
    with _ring_lock:
        off = _event_offsets.get(session, 0)
        size = f.stat().st_size
        if off > size:
            # the journal was rotated (or recreated): start over from the
            # top instead of waiting for it to grow past the old offset —
            # otherwise the live feed goes blind after every rotation
            off = 0
        if size <= off:
            return []
        _event_offsets[session] = size
    out = []
    with contextlib.suppress(OSError):
        with f.open("r", errors="replace") as fh:
            fh.seek(off)
            chunk = fh.read()
        for line in chunk.splitlines():
            with contextlib.suppress(Exception):
                out.append(json.loads(line))
    return out


def _session_seq(session: str) -> int:
    with _ring_lock:
        return _seqs.setdefault(session, 0)


def _emit(session: str, payload: dict) -> dict:
    """Shape + ring an event for a session; returns the full event."""
    with _ring_lock:
        n = _seqs.get(session, 0) + 1
        _seqs[session] = n
        ev = {
            "schemaVersion": SCHEMA_VERSION,
            "sessionId": session,
            "sequence": n,
            "occurredAt": _now_iso(),
            **payload,
        }
        # EVERY ring write goes through the ceilings — this path used to bypass them
        # (memory pass 2026-12-03 follow-up: only the poller's _ring_append enforced them).
        _ring_push_locked(session, ev)
    return ev


# ── swarm/engagement state pulls ─────────────────────────────────


def _swarm_names() -> list[str]:
    """Live sessions only: a swarm lists while its agents heartbeat.
    Stopped/deleted swarms drop off (their history stays in engagements)."""
    conn = _db()
    if not conn:
        return []
    try:
        now = time.time()
        rows = conn.execute(
            "SELECT DISTINCT COALESCE(swarm,'default') FROM agents "
            "WHERE last_heartbeat > ?", (now - 90,)
        ).fetchall()
        return sorted({(r[0] or "default") for r in rows})
    finally:
        conn.close()


def _live_agents(session: str | None = None, include_stopped: bool = False) -> list[dict]:
    conn = _db()
    if not conn:
        return []
    try:
        now = time.time()
        q = ("SELECT id, swarm, current_intent, last_heartbeat, status FROM agents "
             "ORDER BY last_heartbeat DESC")
        out = []
        for r in conn.execute(q).fetchall():
            age = now - (r["last_heartbeat"] or 0)
            sw = r["swarm"] or "default"
            if session and sw != session:
                continue
            dead = age > HB_DEAD_S
            stopped = (r["status"] or "") == "stopped"
            # a STOPPED agent is not live (field 2026-11-17: cancel marked
            # rows stopped but liveness ignored the column — the next resume
            # saw the dying agent as live and skipped the spawn entirely)
            if (dead or stopped) and not include_stopped:
                continue
            out.append({
                "id": r["id"], "swarm": sw, "lane": r["current_intent"] or "idle",
                "hb_age": int(age), "dead": dead or stopped, "status": r["status"] or "",
                "boxed": "-sbx" in r["id"],
            })
        return out
    finally:
        conn.close()


def _intents(session: str | None = None) -> list[dict]:
    conn = _db()
    if not conn:
        return []
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(intents)").fetchall()]
        want = [c for c in ("id", "text", "title", "state", "created_at", "swarm", "updated_at", "engagement", "agent_id") if c in cols]
        if not want:
            return []
        q = f"SELECT {','.join(want)} FROM intents ORDER BY created_at DESC LIMIT 200"
        out = []
        for r in conn.execute(q).fetchall():
            d = dict(r)
            if not d.get("title"):
                d["title"] = d.get("text") or ""
            sw = d.get("swarm") or "default"
            if session and sw != session:
                continue
            out.append(d)
        return out
    finally:
        conn.close()


_FINDING_FRONTMATTER = re.compile(
    r"^(?:catalog_exploit|exploit)\s+confirmed:\s*"
    r"(?:(EXP-\d{1,4})\s+CONFIRMED\s+—\s*)?"
    r"(?:(CRITICAL|HIGH|MEDIUM|LOW|INFO)\s+)?"
    r"(?:CVSS\s+([\d.]+)\s*)?"
    r":?\s*(.+)$",
    re.I,
)
_FINDING_LEGACY_HEAD = re.compile(
    r"^(EXP-\d{1,4})\s+CONFIRMED\s+—\s*"
    r"(?:(CRITICAL|HIGH|MEDIUM|LOW|INFO)\s+)?"
    r"(?:CVSS\s+([\d.]+)\s*)?"
    r":?\s*(.+)$",
    re.I,
)


def _clean_finding_title(raw: str) -> tuple[str, str, str, float | None]:
    """Strip the old write-path frontmatter from a stored finding title.

    Field rows read `catalog_exploit confirmed: EXP-002 CONFIRMED — LOW
    CVSS 3.7 : <real title>`. The real title is the part after the last
    colon; the EXP id and CVSS ride along as structured display fields.
    """
    t = str(raw or "").strip()
    exp_id, sev_hint, cvss = "", "", None
    for pattern in (_FINDING_FRONTMATTER, _FINDING_LEGACY_HEAD):
        m = pattern.match(t)
        if not m:
            continue
        exp_id = (m.group(1) or "").upper()
        sev_hint = (m.group(2) or "").lower()
        with contextlib.suppress(TypeError, ValueError):
            cvss = float(m.group(3)) if m.group(3) else None
        t = m.group(4).strip()
        break
    t = re.sub(r"^(?:catalog_exploit|exploit)\s+confirmed:\s*", "", t, flags=re.I)
    t = re.sub(r"^EXP-\d{1,4}\s*[:\-]\s*", "", t, flags=re.I)
    # Legacy summaries appended the verifier sentence and were truncated at
    # 150 chars ("... primitive). The VERIF"). Strip that tail too.
    t = re.sub(r"\.\s+(?:The\s+)?VERIF\w*\b.*$", "", t, flags=re.I)
    return t.strip() or str(raw or "").strip(), exp_id, sev_hint, cvss


_CATALOG_INDEX_CACHE: dict = {"at": 0.0, "index": {}}


def _catalog_index() -> dict:
    """EXP id -> full catalog entries (title/target/class).

    Legacy findings stored a 150-char truncated title and no target. The
    exploit catalog still has the full title and target; join on EXP id +
    the stored prefix so the Findings page can show both.
    """
    now = time.time()
    if now - float(_CATALOG_INDEX_CACHE.get("at") or 0) < 60:
        return _CATALOG_INDEX_CACHE.get("index") or {}
    index: dict[str, list[dict]] = {}
    roots = [_ws() / "artifacts" / "exploits"]
    engagements = _ws() / "engagements"
    if engagements.is_dir():
        roots.extend(sorted(engagements.glob("*/exploits")))
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _reg
        roots.extend(sorted(_reg.targets_root().glob("*/swarms/*/exploits")))
    for root in roots:
        if not root.is_dir():
            continue
        for path in list(root.glob("catalog.json")) + list(root.glob("*/catalog.json")):
            with contextlib.suppress(Exception):
                data = json.loads(path.read_text())
                for eid, entry in (data.get("entries") or {}).items():
                    if not isinstance(entry, dict):
                        continue
                    title = str(entry.get("title") or "").strip()
                    if not title:
                        continue
                    last = entry.get("last_run") or {}
                    index.setdefault(str(eid).upper(), []).append({
                        "title": title,
                        "target": str(entry.get("target") or "").strip(),
                        "class": str(entry.get("class") or "").strip(),
                        "description": str(entry.get("description") or "").strip(),
                        "poc": entry.get("poc") or [],
                        "last_run": str((last.get("output") if isinstance(last, dict) else "") or ""),
                    })
    _CATALOG_INDEX_CACHE.update(at=now, index=index)
    return index


DESKTOP_DIR = Path.home() / "Desktop"


def _catalog_entry_for(rec: dict) -> dict | None:
    exp = str(rec.get("expId") or "").strip().upper()
    if not exp:
        return None
    prefix = str(rec.get("title") or "")[:60].casefold()
    for entry in _catalog_index().get(exp, []):
        full = str(entry.get("title") or "").casefold()
        if full.startswith(prefix[:40]) or prefix.startswith(full[:40]):
            return entry
    return None


def _submission_metadata(rec: dict, catalog: dict | None) -> dict:
    from suijin.server.tools.lib.submission_report import defaults

    meta = defaults(
        (catalog or {}).get("class") or rec.get("class") or "",
        str(rec.get("title") or ""),
        str(rec.get("target") or (catalog or {}).get("target") or ""),
    )
    db_path = _swarm_db()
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
             time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())),
        )
        db.commit()
    finally:
        db.close()
    return meta


def _finding_evidence(rec: dict) -> list[str]:
    db_path = _swarm_db()
    if not db_path.is_file():
        return []  # a fresh home: no db, no evidence rows — honest empty, not a crash
    db = sqlite3.connect(str(db_path), timeout=5)
    try:
        row = db.execute(
            "SELECT evidence_paths,description_md FROM findings_v2 "
            "WHERE engagement=? AND (legacy_id=? OR title LIKE ?) LIMIT 1",
            (rec.get("engagement") or "", rec.get("expId") or "", f"%{str(rec.get('title') or '')[:40]}%"),
        ).fetchone()
    except sqlite3.Error:
        row = None
    finally:
        db.close()
    out: list[str] = []
    if row and row[0]:
        with contextlib.suppress(Exception):
            out = [str(p) for p in json.loads(row[0]) if p]
    return out


def _write_submission_report(finding_id: str, platform: str) -> dict:
    from suijin.server.tools.lib.submission_report import render

    rec = next((f for f in _findings() if str(f.get("id")) == str(finding_id)), None)
    if not rec:
        raise KeyError(finding_id)
    catalog = _catalog_entry_for(rec)
    meta = _submission_metadata(rec, catalog)
    evidence = _finding_evidence(rec)
    target = rec.get("target") or (catalog or {}).get("target") or ""
    report_rec = {
        "title": rec.get("title") or (catalog or {}).get("title") or "Security finding",
        "description": _finding_description(rec) or (catalog or {}).get("description") or rec.get("title") or "",
        "target": target,
        "severity": rec.get("severity") or "",
        "cvss": rec.get("cvssScore"),
        "evidencePaths": evidence,
    }
    markdown = render(report_rec, meta, platform, catalog)
    DESKTOP_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", str(report_rec["title"]).lower()).strip("-")[:60] or "finding"
    program = re.sub(r"[^a-z0-9]+", "-", target.lower()).strip("-")[:32] or "target"
    label = platform if platform != "other" else "all"
    name = f"{time.strftime('%Y-%m-%d')}_{program}_{label}_{slug}.md"
    path = DESKTOP_DIR / name
    counter = 2
    while path.exists():
        path = DESKTOP_DIR / f"{path.stem}-{counter}.md"
        counter += 1
    path.write_text(markdown, encoding="utf-8")
    return {"path": str(path), "platform": platform, "bytes": len(markdown.encode())}


@router.post("/api/findings/{finding_id}/submission-report")
def finding_submission_report(finding_id: str, body: dict = Body(default={})):
    platform = str(body.get("platform") or "other").strip().lower()
    if platform not in ("hackerone", "bugcrowd", "intigriti", "other"):
        return JSONResponse({"error": "unknown platform"}, status_code=400)
    try:
        return _write_submission_report(finding_id, platform)
    except KeyError:
        return JSONResponse({"error": "finding not found"}, status_code=404)


def _explain_context(finding_id: str) -> tuple[dict, dict, list[str]]:
    rec = next((f for f in _findings() if str(f.get("id")) == str(finding_id)), None)
    if not rec:
        raise KeyError(finding_id)
    catalog = _catalog_entry_for(rec) or {}
    evidence = _finding_evidence(rec)
    return rec, catalog, evidence


def _explain_prompt(rec: dict, catalog: dict, evidence: list[str]) -> str:
    title = str(rec.get("title") or catalog.get("title") or "Security finding")
    target = rec.get("target") or catalog.get("target") or "unknown"
    severity = rec.get("severity") or "unknown"
    cvss = rec.get("cvssScore")
    description = catalog.get("description") or rec.get("description") or title
    names = ", ".join(Path(p).name for p in evidence) or "none listed"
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
    from suijin.modules.platform.lib.config_loader import load_config
    from suijin.modules.providers.lib import generate

    rec, catalog, evidence = _explain_context(finding_id)
    prompt = _explain_prompt(rec, catalog, evidence)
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
    DESKTOP_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "finding"
    path = DESKTOP_DIR / f"{time.strftime('%Y-%m-%d')}_explain_{slug}.md"
    counter = 2
    while path.exists():
        path = DESKTOP_DIR / f"{path.stem}-{counter}.md"
        counter += 1
    path.write_text(markdown, encoding="utf-8")
    return {"path": str(path), "markdown": markdown}


@router.get("/api/findings/{finding_id}/explain-prompt")
def finding_explain_prompt(finding_id: str):
    try:
        rec, catalog, evidence = _explain_context(finding_id)
        return {"prompt": _explain_prompt(rec, catalog, evidence)}
    except KeyError:
        return JSONResponse({"error": "finding not found"}, status_code=404)


@router.post("/api/findings/{finding_id}/explain")
def finding_explain(finding_id: str):
    try:
        return _write_explain_report(finding_id)
    except KeyError:
        return JSONResponse({"error": "finding not found"}, status_code=404)
    except Exception as exc:  # noqa: BLE001 — surface the leader model's real error
        return JSONResponse({"error": str(exc)}, status_code=502)


def _findings(session: str | None = None) -> list[dict]:
    conn = _db()
    if not conn:
        return []
    try:
        # Field 2026-12-06 (review): the session parameter was accepted and
        # then ignored — every engagement report listed ALL engagements'
        # findings and computed its counts over the wrong set. Findings are
        # keyed by TARGET (the report_finding tool's target arg), not by
        # slug: resolve the engagement's target from its engagement.json
        # and match BOTH. The filter engages only when the engagement
        # folder actually exists — an unknown session keeps the old
        # unfiltered view (mixed beats empty on a report page).
        params: list[str] = []
        if session:
            meta = _session_engagement_meta(str(session))
            if meta:
                params.append(str(session))
                t = str(meta.get("target") or "").strip()
                if t and t not in params:
                    params.append(t)
        if len(params) >= 2:
            q = ("SELECT severity, status, title, agent_id, created_at, id, engagement "
                 "FROM findings WHERE engagement IN (?, ?) ORDER BY created_at DESC LIMIT 100")
            rows = conn.execute(q, tuple(params[:2])).fetchall()
        elif params:
            q = ("SELECT severity, status, title, agent_id, created_at, id, engagement "
                 "FROM findings WHERE engagement = ? ORDER BY created_at DESC LIMIT 100")
            rows = conn.execute(q, (params[0],)).fetchall()
        else:
            q = ("SELECT severity, status, title, agent_id, created_at, id, engagement "
                 "FROM findings ORDER BY created_at DESC LIMIT 100")
            rows = conn.execute(q).fetchall()
        out = []
        for r in rows:
            with contextlib.suppress(Exception):
                title, exp_id, sev_hint, cvss = _clean_finding_title(r[2] or "")
                target = ""
                if exp_id:
                    prefix = title[:48].casefold()
                    for candidate in _catalog_index().get(exp_id.upper(), []):
                        full = candidate["title"]
                        if full.casefold().startswith(prefix) or prefix.startswith(full.casefold()[:48]):
                            title = full
                            target = candidate["target"]
                            break
                out.append({
                    "id": str(r[5] or ""), "severity": r[0] or sev_hint or "info", "status": r[1] or "new",
                    "title": title[:1000], "agent": r[3] or "",
                    "engagement": r[6] or "", "target": target,
                    "expId": exp_id, "cvssScore": cvss,
                    # findings.created_at is SECONDS; the frontend renders ms
                    "ts": float(r[4] or time.time()) * 1000.0,
                })
        return out
    finally:
        conn.close()


# session id for a swarm: the engagement name IS the session id
def _session_exists(session: str) -> bool:
    return session in _swarm_names() or _eng_dir(session).exists()


def _session_status(session: str) -> str:
    agents = _live_agents(session)
    live = [a for a in agents if not a["dead"]]
    if any(a["lane"] not in ("idle", "", None) for a in live):
        return "working"
    if live:
        return "idle"
    return "idle"


_TARGET_RE = re.compile(
    r"(?i)\b((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24})(?::(\d{2,5}))?\b"
)


def _target_from_text(text: str) -> str:
    """The host a session is about — explicit `target` first, else the typed
    mission. Auto target folders key off this; no manual setup."""
    match = _TARGET_RE.search(str(text or ""))
    if not match:
        return ""
    host = match.group(1).lower().rstrip(".")
    port = match.group(2)
    return f"{host}:{port}" if port else host


def _session_engagement_meta(session: str) -> dict:
    with contextlib.suppress(Exception):
        meta = _eng_dir(session) / "engagement.json"
        if meta.is_file():
            value = json.loads(meta.read_text())
            if isinstance(value, dict):
                return value
    # A SWARM'S DESK SESSION SPEAKS SWARM.JSON (field 2026-12-07): the registry folder
    # holds swarm.json, not engagement.json — without this the swarm's own row fell
    # back to the id-slug title ("swarm 2026 12 07 031226") and a "general" target,
    # and the spawn's sidebar showed junk instead of the operator's name. Match by the
    # id INSIDE the file, never by folder name — the slug is only an alias.
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _reg

        definition = _reg.load(session)
        if isinstance(definition, dict) and definition.get("id") == (session or ""):
            return {
                "name": str(definition.get("title") or ""),
                "target": str(definition.get("target") or ""),
                "kind": "swarm",
                "swarm": session,
            }
    return {}


def _target_for_meta(meta: dict, session: str = "") -> str:
    """AUTO TARGET FOLDERS: explicit target -> mission text -> slug.
    The sidebar groups sessions by this; the operator never creates a folder."""
    # An explicit target is the operator's label — often a PROGRAM name
    # ("Absolute"), not a host. Use it verbatim; only parse hits out of the
    # mission text when no explicit target was stored.
    explicit = str(meta.get("target") or meta.get("scope") or "").strip()
    if explicit:
        return _brand_label(explicit)
    target = (
        _brand_label(_target_from_text(meta.get("description") or ""))
        or _brand_label(_target_from_text(meta.get("name") or ""))
    )
    if not target:
        slug = re.sub(r"^\d{8}_\d{6}_", "", session)
        target = slug.replace("__", "-").replace("_", "-").strip("-") or session
    return target


_MODE_TAGS = {"vdp": "VDP", "bbp": "BBP", "pentest": "PT", "ctf": "CTF"}
_STOP_WORDS = {"hunt", "recon", "reconnaissance", "scan", "engagement", "bug", "bounty", "pentest",
               "start", "run", "the", "a", "an", "for", "of", "and", "on", "in", "with", "target", "look", "check"}


def _program_from_text(text: str) -> str:
    """A bare program word directly before a hunt verb names the engagement ("immutable hunt"
    → immutable). A generic word elsewhere does not (operator 2026-12-04)."""
    match = re.search(r"\b([A-Za-z0-9][A-Za-z0-9.-]{1,40})\s+(?:hunt|recon|reconnaissance|scan|engagement|pentest|bug\s*bounty|bounty)\b",
                      str(text or ""), re.I)
    return match.group(1).lower().strip(".-") if match else ""




def _next_hunt_number(home: str, mode: str) -> int:
    """The next free number for this program and tag. Counted from the live swarms and the
    engagement archive; a deleted hunt frees its number."""
    taken = 0
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _reg

        ids = [str(row.get("id") or "") for row in _reg.list_swarms()]
        legacy = [p.name for p in (_ws() / "engagements").glob("*") if p.is_dir()]
        for sid in ids + legacy:
            meta = _session_engagement_meta(sid)
            if str(meta.get("target") or "").strip().lower() == str(home or "").strip().lower() and str(meta.get("mode") or "").strip().lower() == str(mode or "").lower():
                taken += 1
    return taken + 1


def _hunt_identity(session: str, mission: str, generator=None) -> tuple[bool, str]:
    """THE AI NAMES AND HOMES THE HUNT BEFORE ANY AGENT RUNS.

    It is given one plain rule and trusted with the judgement: name the program the way the
    company spells it (PostHog, GitHub, Immutable), and say which program the mission is about.
    The syntax around it — `<Program> <TAG> #<n>` — is assembled here so the shape is always
    right. No hardcoded brand tables (operator 2026-12-05: "no hardcoded rules, let AI have
    sense"). On a missing program the engagement reports why and does NOT spawn.
    """
    meta = _session_engagement_meta(session)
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
                from suijin.modules.platform.lib.config_loader import load_config, load_env
                from suijin.modules.providers.lib import generate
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
        match = re.search(r"\{.*\}", str(raw or ""), re.S)
        if match:
            with contextlib.suppress(Exception):
                data = json.loads(match.group(0))
                program = " ".join(str(data.get("program") or "").split())[:60]
                home = str(data.get("home") or "").strip()
        home = re.sub(r"^(?:https?://)?(?:www\.)", "", home, flags=re.I).strip("/ ").lower()[:60]
        if len(program) >= 2:
            # THE FOLDER IS THE PROGRAM AS THE MODEL SPELLED IT (operator 2026-12-05: "PostHog
            # is PostHog"). The host stays on the record for scope.
            # VERBATIM NAMES, NO TAGS (operator 2026-12-10: a name is a label for a
            # folder — "Google", not "Google VDP #1"). The number still separates
            # repeated hunts of one program.
            meta["name"] = f"{program} #{_next_hunt_number(program, mode)}"
            meta["target"] = program
            meta["targetLabel"] = program
            meta["host"] = home or program.lower()
            meta["name_source"] = "model"
            (_eng_dir(session) / "engagement.json").write_text(json.dumps(meta, indent=2))
            return True, ""
        last = "the reply named no program"
    return False, last


def _engagement_display_name(target: str, mode: str) -> str:
    """`Immutable #3` — program and the Nth hunt of this program (operator
    2026-12-04; tags dropped 2026-12-10: no VDP/BBP/VRP decorations). Counted from
    the live swarms and the engagement archive; a deleted hunt frees its number."""
    clean = str(target or "").strip()
    program = "General" if not clean or clean.lower() == "general" else _brand_label(clean)
    taken = 0
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _reg

        ids = [str(row.get("id") or "") for row in _reg.list_swarms()]
        legacy = [p.name for p in (_ws() / "engagements").glob("*") if p.is_dir()]
        for sid in ids + legacy:
            meta = _session_engagement_meta(sid)
            if str(meta.get("target") or "").strip().lower() == clean.lower() and str(meta.get("mode") or "").strip().lower() == str(mode or "").lower():
                taken += 1
    return f"{program} #{taken + 1}"


def _brand_label(target: str) -> str:
    if str(target or "").strip().lower() in ("general", "default", ""):
        return "General"
    """A domain reads as its brand (operator, 2026-11-29: the folder said
    a bare domain — it should read as its brand). domains → brands,
    higgsfield.ai → Higgsfield, www.immutable.com → Immutable. Program
    names the operator typed ('Absolute') pass through untouched; multi-word
    or already-cased labels keep their shape."""
    raw = str(target or "").strip()
    if not raw or " " in raw or any(c.isupper() for c in raw[1:]):
        return raw
    if "." not in raw:
        # a bare program word is a title: immutable → Immutable (operator 2026-12-04)
        return raw[:1].upper() + raw[1:]
    host = raw.lower().removeprefix("http://").removeprefix("https://").removeprefix("www.").split("/")[0]
    # KNOWN consumer brands read as their name (operator: the folder said a bare
    # domain where "Google" was meant). Everything else — placeholders, unknown
    # registrables, subdomains — keeps its host text.
    _BRANDS = {
        "google": "Google", "webflow": "Webflow", "higgsfield": "Higgsfield",
        "absolute": "Absolute", "immutable": "Immutable", "github": "GitHub",
        "apple": "Apple", "gitlab": "GitLab", "cloudflare": "Cloudflare",
        "openai": "OpenAI", "anthropic": "Anthropic", "bugcrowd": "Bugcrowd",
        "hackerone": "HackerOne", "intigriti": "Intigriti",
    }
    base = host.split(".")[0] if host.count(".") == 1 else ""
    if not base:
        return raw
    return _BRANDS.get(base, raw)


def _real_target(meta: dict) -> str:
    """The target a session is ABOUT: the explicit one, FULL STOP (operator 2026-12-06,
    "always general, let agent decide"). The old host-in-its-text heuristic WAS the
    auto-homing — a session whose agent never named it has no target and files under
    General, no matter what domains the mission text mentions."""
    return str((meta or {}).get("target") or (meta or {}).get("scope") or "").strip()


def _session_kind(meta: dict) -> str:
    """``chat`` (a conversation with Suijin) or ``engagement`` (a hunt). Sessions older than chat
    mode have no ``kind`` and are engagements."""
    return "chat" if str((meta or {}).get("kind") or "").strip().lower() == "chat" else "engagement"


def _eng_meta_created(session: str) -> str:
    """The engagement folder's own createdAt, read once per call."""
    with contextlib.suppress(Exception):
        meta = _session_engagement_meta(session)
        if meta.get("createdAt"):
            return str(meta["createdAt"])
    return ""


def _classify_request(text: str) -> str:
    """Sort a request BEFORE the model speaks (operator 2026-12-02: name it and classify it
    first, not after). Deterministic and free — no second model call, no added latency:
    'engagement' when the words ask for a hunt, 'question' when it asks something, 'chat'
    otherwise. Stored on the session so the prompt and the page can both see it."""
    t = (text or "").strip().lower()
    hunt = ("hunt", "scan", "recon", "enumerate", "bug bounty", "pentest", "subdomain",
            "vuln", "exploit", "engagement", "target ", "start a hunt", "attack surface")
    if any(w in t for w in hunt):
        return "engagement"
    first = t.split(" ", 1)[0] if t else ""
    if t.endswith("?") or first in ("what", "why", "how", "who", "when", "where", "which",
                                    "can", "could", "should", "is", "are", "do", "does", "did"):
        return "question"
    return "chat"


def _desk_session(session: str) -> dict:
    """DesktopConsoleSession shape."""
    agents = _live_agents(session)
    live = [a for a in agents if not a["dead"]]
    # LIVE AGENTS = WORKING (field 2026-11-17: title-following agents never set lanes or claim
    # intents — the old lane-based check reported "idle" while agents hunted, so the composer
    # showed no Stop control). But a heartbeat is not work (2026-11-28): an agent failing every
    # model call, or one that had run out of work, kept its heartbeat, and the session said
    # "working" forever. What an agent is doing is in its own journal.
    views = _agent_views(session) if live else {}

    def _in(agent: dict, states: set[str]) -> bool:
        return str((views.get(agent["id"]) or {}).get("state") or "") in states

    paused = bool(live) and (
        all(str(a.get("status") or "") == "paused" for a in live)
        or all(_in(a, {"pausing", "paused"}) for a in live)
    )
    waiting = bool(live) and all(_in(a, {"waiting", "pausing", "paused"}) for a in live) and any(
        _in(a, {"waiting"}) for a in live
    )
    working = bool(live) and any(_in(a, {"", "working", "pausing", "retrying"}) for a in live)
    with _chat_lock:
        chatting = session in _chat_running
    status = "waiting" if paused or waiting else "working" if working or chatting else "idle"
    # THE REAL TITLE (field 2026-11-17: "example.com" displayed as "example com" — the title was
    # rebuilt from the slug, which ate the dot). The typed title is stored in engagement.json.
    # A session made before short titles (2026-11-28) holds the whole prompt in both `name` and
    # `description`: it is shown short, and its file is left as it is.
    meta = _session_engagement_meta(session)
    name = str(meta.get("name") or "").strip()
    description = str(meta.get("description") or "").strip()
    # A NAME IS VERBATIM (operator 2026-12-10: "a swarm name is just a label for a
    # folder"): the read-time clamp that reshaped an agent-chosen name back into a
    # `Program TAG #N` shape is gone. Whatever the agent or the operator wrote is
    # what the sidebar shows and the folder is.
    title = (_short_title(name) if name and name == description else name) or session.replace("-", " ")
    # Not about a target — a chat, or a run with no target (a tool test, a question) — files under
    # General with the chats, never in a target folder (operator 2026-11-27: anything not related
    # to engagements is general). A chat that IS about a target — it named a host, or it started
    # an engagement (_chat_start_engagement) — files with that target (2026-11-28).
    # Folders that predate the kind field keep their slug-derived filing.
    # NO AUTO-HOMING AT READ TIME (operator 2026-12-06, "always general, let agent decide"):
    # a session the agent has not named yet has target "" and stays in GENERAL — the slug no
    # longer invents a target for it. The agent's naming (name_source=model) or an explicit
    # create-time target is the only thing that files a session into a program folder.
    if "kind" in meta and not _real_target(meta):
        target = ""
    else:
        target = (str(meta.get("target") or "").strip() or _target_for_meta(meta, session))[:120]
    # THE FOLDER LABEL READS LIKE A NAME (field 2026-12-06, "immutable lower case"): an
    # all-lowercase single word is displayed capitalized — "immutable" → "Immutable".
    # The KEY stays lowercase; only the label changes.
    label = target[:1].upper() + target[1:] if target and target == target.lower() and " " not in target and "." not in target else target
    return {
        "id": session,
        "target": target,
        # WHICH BOX THIS SESSION IS FILED UNDER (UPLOADS-BOXES-PLAN phase 4):
        # the sidebar nests chats/swarms/engagements under their box by this.
        "box": str(meta.get("box") or ""),
        "role": "root",
        "kind": _session_kind(meta),
        "targetKey": target.lower(),
        "targetLabel": label,
        "autonomyMode": "standard",
        "scopeConfigured": False,
        "localScopeConfigured": False,
        "status": status,
        "paused": paused,
        "permissions": meta.get("permissions") or "exploitation",
        "mode": meta.get("mode") or "vdp",
        # THE REAL CREATION MOMENT (2026-11-30: hardcoded _now_iso() made every
        # snapshot "born this second" — and the fresh-engagement "Starting" gate
        # impossible). The engagement folder's own timestamp is the truth.
        "createdAt": str(meta.get("createdAt") or _eng_meta_created(session) or _now_iso()),
        # updatedAt = THE JOURNAL'S REAL LAST TOUCH (field 2026-12-06: "the panel rebuild"):
        # _now_iso() here stamped every read fresh, so each 2s poll invented new activity,
        # the recency reconcile re-sorted, and the dock's normalized flag flip-flopped —
        # rebuilding the chat panel 2-4×/second (the flashing). mtime moves only when the
        # journal actually grows.
        "updatedAt": (
            (lambda st: time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(st.st_mtime)) + f".{int((st.st_mtime % 1) * 1000):03d}Z")(
                (_eng_dir(session) / "events.jsonl").stat()
            )
            if (_eng_dir(session) / "events.jsonl").exists()
            else (meta.get("updatedAt") or meta.get("createdAt") or _now_iso())
        ),
        "title": title, "messageCount": _session_seq(session),
        # THE SESSION'S OWN MODEL PICK (operator 2026-12-13): the composer's chip reads
        # this after a reload — the pick is the session's brain, not the global runtime's.
        "runtimePick": meta.get("runtime_pick") or None,
    }


def _journal_tail(path: Path, max_bytes: int = 32768) -> list[dict]:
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
        with contextlib.suppress(Exception):
            record = json.loads(line)
            if isinstance(record, dict):
                out.append(record)
    return out


def _epoch_ms(stamp) -> int:
    """A journal's UTC stamp as milliseconds since the epoch (a worker turn's `ts`)."""
    text = str(stamp or "").strip()
    with contextlib.suppress(Exception):
        if text:
            import calendar

            return calendar.timegm(time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")) * 1000
    return int(time.time() * 1000)


def _agent_views(session: str) -> dict[str, dict]:
    """What each agent of a session is actually doing, from the records IT wrote.

    An agent with a fresh heartbeat used to be "working" by definition — it stayed that way while
    failing every model call, and again after it had run out of work — and the roster showed an
    empty transcript. An agent now journals its state (phase.transition), its failures, and each
    thought, reasoning piece and tool call as they happen (suijin/server/swarm/agent.py)."""
    views: dict[str, dict] = {}
    for r in _journal_tail(_eng_dir(session) / "events.jsonl"):
        agent = str(r.get("agent") or "")
        if not agent:
            continue
        view = views.setdefault(agent, {"state": "", "text": "", "error": "", "model": "", "turns": [], "_by_turn": {}})
        if r.get("model"):
            view["model"] = str(r["model"])
        kind = r.get("kind")
        if kind == "phase.transition":
            view["state"], view["text"] = str(r.get("to") or ""), str(r.get("text") or "")
            view["model"] = str(r.get("model") or view["model"])
            if view["state"] not in ("blocked", "retrying"):
                view["error"] = ""  # it moved on: the failure is history
            continue
        if kind == "assistant.message" and r.get("phase") == "error":
            view["error"] = " ".join(str(r.get("content") or "").split())
            continue
        if kind == "assistant.message" and r.get("phase") == "compaction":
            continue  # the compaction block is shaped into the transcript; not a worker turn
        if kind not in ("assistant.reasoning", "assistant.message", "tool.call", "tool.result"):
            continue
        turn_no = str(r.get("seq") or 0)
        key = (str(r.get("pass") or ""), turn_no)
        turn = view["_by_turn"].get(key)
        if turn is None:
            turn = {"turn": len(view["turns"]), "ts": _epoch_ms(r.get("ts")), "tools": []}
            view["_by_turn"][key] = turn
            view["turns"].append(turn)
        if kind == "assistant.reasoning":
            turn["reasoning_summary"] = (turn.get("reasoning_summary", "") + str(r.get("content") or ""))[-600:]
        elif kind == "assistant.message":  # phase "thought": the model's summary of that reasoning
            turn["assistant"] = " ".join(str(r.get("content") or "").split())[:400]
        elif kind == "tool.call":
            call_id = str(r.get("id") or "")
            turn["tools"] = [tool for tool in turn["tools"] if tool["call"]["id"] != call_id] + [
                {
                    "callIndex": len(turn["tools"]),
                    "call": {"id": call_id, "name": str(r.get("name") or "tool"), "arguments": r.get("args") or {}},
                    "result": None,
                    "running": True,
                }
            ]
        else:
            for tool in turn["tools"]:
                if tool["call"]["id"] == str(r.get("id") or ""):
                    # EXACTLY WHAT THE TOOL RETURNED (operator 2026-12-02: "no truncation or
                    # modification in any way from our part"). The old line collapsed every
                    # run of whitespace with " ".join(split()) — that flattened newlines and
                    # indentation, which is why command output never looked like a terminal.
                    tool["result"] = str(r.get("output") or "")[:TOOL_OUTPUT_CAP]
                    tool["running"] = False
    for view in views.values():
        view.pop("_by_turn", None)
        view["turns"] = view["turns"][-40:]
        for turn in view["turns"]:
            if not turn.get("assistant") and turn.get("reasoning_summary"):
                # reasoning and no summary of it: its first line stands in
                turn["assistant"] = " ".join(turn["reasoning_summary"].split())[:200]
    return views


def _worker_list(session: str) -> list[dict]:
    """The roster: every agent of the swarm, with what it is doing.

    A read that deletes nothing. (It used to delete this swarm's rows with a heartbeat older than
    ten minutes — a GET that destroyed the record of stopped agents. The coordinator's own sweep
    prunes dead rows; history lives in the engagement's journal.) Stopped agents stay visible —
    the operator must see what they stopped — and a long hunt shows its most recent ones."""
    try:
        conn = sqlite3.connect(str(_swarm_db()), timeout=5)
        statuses = {r[0]: (r[1] or "") for r in conn.execute(
            "SELECT id, status FROM agents WHERE swarm = ?", (session,)).fetchall()}
        conn.close()
    except Exception:  # noqa: BLE001
        statuses = {}
    views = _agent_views(session)
    out = []
    shown_stopped = 0
    for a in _live_agents(session, include_stopped=True):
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
            if shown_stopped > ROSTER_STOPPED_CAP:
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


def _usage() -> dict:
    with contextlib.suppress(Exception):
        from suijin.server.providers.lib import get_usage

        u = get_usage()
        return {"inputTokens": int(u.get("input_tokens") or 0),
                "outputTokens": int(u.get("output_tokens") or 0),
                "costUsd": float(u.get("cost_usd") or 0)}
    return {"inputTokens": 0, "outputTokens": 0}


_runtime_cache: dict = {"value": None, "at": 0.0}


def _runtime() -> dict | None:
    """The model that runs this engagement: {providerId, model} from the
    operator config (z-ai + glm-5.3 on this box). Cached 30s."""
    import time as _t

    if _runtime_cache["value"] and _t.time() - _runtime_cache["at"] < 30:
        return _runtime_cache["value"]
    with contextlib.suppress(Exception):
        from suijin.modules.platform.lib.config_loader import load_config

        cfg = load_config() or {}
        provider = str(cfg.get("provider") or "z-ai").lower()
        # M1 IS THE SOURCE OF TRUTH (operator 2026-12-05: "the hero doesn't show what I
        # configured in m1"). Settings writes model_1; this reader preferred the old
        # provider-specific key and kept answering the previous model. M1 wins; a qualified
        # M1 ("zai:glm-5.3-flash") also carries its provider.
        m1 = str(cfg.get("model_1") or "").strip()
        if ":" in m1:
            head, wire = m1.split(":", 1)
            key = _provider_key(head)
            if key and wire:
                provider, m1 = key, wire
        model = m1 or str(cfg.get(f"{provider}_model") or "").strip()
        if provider == "zai":
            provider = "z-ai"  # the catalog's provider id
        if model:
            value = {"providerId": provider, "model": model}
            _runtime_cache.update(value=value, at=_t.time())
            return value
    return None



def _wire_model(model: str, provider: str = "") -> str:
    """The id models.dev indexes: no provider prefix, no ":variant" suffix (operator 2026-12-03:
    "remove the :free, some providers do that — anything with : on the end is sanitised").
    "numes:deepseek/deepseek-v4.1-flash:free" → "deepseek/deepseek-v4.1-flash"."""
    wire = str(model or "").strip()
    if ":" in wire:
        head, rest = wire.split(":", 1)
        key = _provider_key(head)
        if key and rest:
            provider = provider or key
            wire = rest
    # trailing variant, whatever it is ("free", "latest", "beta"…) — never part of the id
    if ":" in wire:
        wire = wire.rsplit(":", 1)[0].strip() or wire
    if "/" in wire and not provider:
        head, rest = wire.split("/", 1)
        if _provider_key(head) and rest:
            wire = rest
        provider = _provider_key(head) or provider
    return wire


def _context_window() -> int:
    """The active model's context window, fetched from models.dev (operator 2026-12-03: "make
    sure context window is also remote fetched"). The old call used a function that does not
    exist and fell back to a hardcoded 200k for every model."""
    cfg = load_config_safe()
    provider = str(cfg.get("provider") or "")
    model = _wire_model(str(cfg.get("model_1") or cfg.get("final_model_id") or ""), provider)
    if model:
        with contextlib.suppress(Exception):
            from suijin.server.providers.lib.model_meta import resolve_context_window
            from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

            for candidate in [provider, *[k for k in PROVIDER_REGISTRY if k != provider]]:
                window = int(resolve_context_window(candidate, model, cfg) or 0)
                if window:
                    return window
    return 0



def load_config_safe() -> dict:
    with contextlib.suppress(Exception):
        from suijin.modules.platform.lib.config_loader import load_config

        return load_config() or {}
    return {}


def _bus():
    from suijin.server.mesh.bus import BusClient, discover_bus

    addr = discover_bus()
    if not addr:
        return None
    bc = BusClient()
    return bc if bc.connect(addr[0], addr[1], "console-api") else None


def _publish(topic: str, payload: dict) -> bool:
    with contextlib.suppress(Exception):
        bc = _bus()
        if bc:
            bc.publish(topic, payload)
            bc.close()
            return True
    return False


def _ev_records(session: str, limit: int = 400) -> list[dict]:
    """Raw agent event records from the engagement's events.jsonl."""
    f = _eng_dir(session) / "events.jsonl"
    if not f.exists():
        return []
    out = []
    for line in f.read_text(errors="replace").splitlines()[-limit:]:
        with contextlib.suppress(Exception):
            out.append(json.loads(line))
    return out


def _shape_events(session: str, records: list[dict]) -> list[dict]:
    """events.jsonl records → DesktopConsoleEvent payloads (ring-fed)."""
    shaped = []
    for r in records:
        kind = r.get("kind")
        phase = str(r.get("phase") or "")
        if kind == "assistant.message" and phase == "error":
            # A RETRY attempt is not a new failure (operator 2026-12-15): the record keeps
            # its audit trail, but the transcript shows ONE red block whose text updates.
            shaped.append({"type": "error", "message": str(r.get("content") or ""), **({"retry": True} if r.get("retry") else {})})
        elif kind == "assistant.message" and phase == "thought":
            # An agent's thought. The record stays assistant.message (the terminal UIs read it
            # from there); here it is reasoning, shown as such — not as the agent's answer.
            shaped.append({"type": "reasoning-delta", "text": str(r.get("content") or ""), "occurredAt": str(r.get("ts") or "")})
        elif kind == "assistant.message" and phase == "say":
            # THE SAY (operator 2026-11-30): one short spoken sentence between the thinking
            # and the tool block. Rendered as normal speech, never as the answer.
            shaped.append({"type": "say", "text": str(r.get("content") or ""), "occurredAt": str(r.get("ts") or "")})
        elif kind == "assistant.message" and phase == "step":
            # chat steps with a tool: the reply IS the say-line (chat dialect) — spoken.
            shaped.append({"type": "say", "text": str(r.get("content") or ""), "occurredAt": str(r.get("ts") or "")})
        elif kind == "assistant.message" and phase == "compaction":
            # THE CONTEXT WAS COMPACTED (operator 2026-12-15): a block in the transcript,
            # in the thinking style - "Compacting" with a spinner while it runs, then
            # "Compacted in Ns" - and the conversation continues as if nothing happened.
            elapsed = r.get("elapsed_ms")
            shaped.append({
                "type": "compaction",
                "state": "done" if isinstance(elapsed, (int, float)) else "running",
                **({"elapsedMs": int(elapsed)} if isinstance(elapsed, (int, float)) else {}),
                "occurredAt": str(r.get("ts") or ""),
            })
        elif kind == "assistant.message":
            shaped.append({"type": "assistant-delta", "text": str(r.get("content") or ""), "occurredAt": str(r.get("ts") or "")})
        elif kind == "phase.transition":
            # An agent's own account of what it is doing (suijin/server/swarm/agent.py). The states
            # worth a line in the transcript; "working" and "resumed" are not.
            agent, to, text = str(r.get("agent") or "agent"), str(r.get("to") or ""), str(r.get("text") or "")
            if to == "waiting":
                shaped.append({"type": "notice", "text": f"{agent} is waiting for you — {text}"})
            elif to in ("pausing", "paused", "idle", "stopped"):
                shaped.append({"type": "notice", "text": f"{agent}: {text}"})
            else:
                continue
        elif kind == "guidance.delivered":
            shaped.append({"type": "notice", "text": f"message delivered to {r.get('agent') or 'the agent'}"})
        elif kind == "user.message":
            # The attachments travel with the message (the console's user event carries them),
            # so the live view shows them exactly like a reloaded transcript does.
            shaped.append({"type": "user", "text": str(r.get("content") or ""),
                           "attachments": r.get("attachments") or None,
                           "occurredAt": str(r.get("ts") or "")})
        elif kind == "assistant.reasoning":
            # THE REAL THINKING SPAN (operator 2026-12-13): the record carries the reasoning's
            # own started/ended stamps when the turn streamed them — the reloaded transcript
            # shows the genuine "Thought for Xs", and a record without stamps shows no number
            # at all (the frontend never invents one). The swarm path journals one record per
            # streamed piece stamped with its arrival time (agent.py): such a record IS the
            # span's end stamp, so a piece with no started/ended still carries its occurredAt.
            shaped.append({
                "type": "reasoning-delta",
                "text": str(r.get("content") or ""),
                "occurredAt": str(r.get("ts") or ""),
                **({"started": str(r["started"]), "ended": str(r["ended"])} if r.get("started") and r.get("ended") else {}),
            })
        elif kind == "tool.call":
            shaped.append({"type": "tool-start", "call": {
                "id": str(r.get("id") or ""), "name": str(r.get("name") or "tool"),
                "arguments": r.get("args") or {}}})
        elif kind == "tool.result":
            shaped.append(
                {
                    "type": "tool-result",
                    "call": {"id": str(r.get("id") or ""), "name": str(r.get("name") or "tool"), "arguments": {}},
                    "result": str(r.get("output") or "")[:TOOL_OUTPUT_CAP],
                }
            )
        elif kind == "finding":
            shaped.append({"type": "notice", "text": f"finding: {r.get('title','')}"})
        elif kind == "tool.job":
            shaped.append({"type": "tool-job", "id": str(r.get("id") or ""), "name": str(r.get("name") or "")})
        else:
            continue
        # stamp session envelope
        shaped[-1] = {"schemaVersion": SCHEMA_VERSION, "sessionId": session,
                      "sequence": 0, "occurredAt": str(r.get("ts") or _now_iso()),
                      **shaped[-1]}
    return shaped


def _prime_ring(session: str) -> None:
    """First touch of a session: load history into the ring with
    monotonic sequences so cursors work from zero."""
    if session in _seqs:
        return
    with _ring_lock:
        if session in _seqs:
            return
        _seqs[session] = 0
        _event_offsets[session] = (_eng_dir(session) / "events.jsonl").stat().st_size if (_eng_dir(session) / "events.jsonl").exists() else 0
        for payload in _shape_events(session, _ev_records(session)):
            n = _seqs[session] + 1
            _seqs[session] = n
            payload["sequence"] = n
            # Through the ceilings like every other ring write — priming a tail full of
            # large tool outputs used to load ~400 MB past any ceiling (22 GB leak path).
            _ring_push_locked(session, payload)


_messages_cache: dict[str, tuple[tuple[int, int], list[dict]]] = {}
_messages_lock = threading.Lock()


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
            match = re.match(r"^data:([\w.+-]+/[\w.+-]+);base64,(.*)$", value, re.S)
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
    f = _eng_dir(session) / "events.jsonl"
    try:
        st = f.stat()
        key = (st.st_size, st.st_mtime_ns)
    except OSError:
        key = (0, 0)
    with _messages_lock:
        hit = _messages_cache.get(session)
        if hit and hit[0] == key:
            return hit[1]
    out: list[dict] = []
    for r in _ev_records(session):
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
                *_journaled_attachment_blocks(r.get("attachments"), str(r.get("ts") or "")),
            ]})
        elif kind == "tool.call":
            out.append({"role": "assistant", "content": [{"type": "tool_use", "id": str(r.get("id") or ""),
                        "name": str(r.get("name") or "tool"), "input": r.get("args") or {}, "occurredAt": str(r.get("ts") or "")}]})
        elif kind == "tool.result":
            # THE LAST RESULT FOR A CALL WINS (job system, 2026-12-05): a long command first
            # records a placeholder, then its real output under the same call id. The rebuild
            # shows the final one; an earlier record for the same id is replaced.
            block = {"type": "tool_result", "tool_use_id": str(r.get("id") or ""),
                     "content": str(r.get("output") or "")[:TOOL_OUTPUT_CAP],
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
    with _messages_lock:
        if session not in _messages_cache and len(_messages_cache) >= 8:
            _messages_cache.pop(next(iter(_messages_cache)), None)
        _messages_cache[session] = (key, out)
    return out


# ── host/backend handshake ───────────────────────────────────────

_CAPS = ["sessions", "workflows", "workflow-engine", "schedules", "approvals", "events",
         "workspaces", "artifacts", "model-connections", "provider-relay",
         "process-controls", "operator-services", "learning"]


def _descriptor() -> dict:
    return {
        "id": "local", "name": "Suijin", "transport": "local",
        "status": "connected",
        "protocolVersion": 1, "capabilities": _CAPS,
        "platform": {"os": "darwin", "pathStyle": "posix"},
    }


@router.get("/api/backends")
def backends():
    return {"backends": [_descriptor()]}


@router.get("/api/backends/{backend_id}/handshake")
def handshake(backend_id: str):
    d = _descriptor()
    return {"backend": d, "handshake": {
        "protocolVersion": 1, "engineId": "local", "capabilities": _CAPS,
        "platform": d["platform"], "serverInstanceId": "suijin",
    }}


@router.get("/api/team/session")
def team_session():
    return {"enabled": False, "sso": False}


@router.get("/api/team/users")
def team_users():
    return {"users": []}


# ── dashboard / scans / findings ─────────────────────────────────

def _scan_shape(i: dict) -> dict:
    state = (i.get("state") or "open").lower()
    status = {"running": "running", "done": "completed", "blocked": "failed",
              "exhausted": "failed", "open": "queued"}.get(state, state)
    started = float(i.get("created_at") or time.time())
    done = status == "completed"
    return {
        "id": str(i.get("id") or ""), "target": (i.get("title") or "")[:120],
        "depth": "default", "runtime": "api", "mode": "hunt", "status": status,
        "startedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "completedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)) if done else None,
        "durationMs": None, "summary": _scan_summary(),
    }


def _scan_summary() -> dict:
    fs = _findings()
    sev = {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
    for f in fs:
        s = (f["severity"] or "info").lower()
        sev[s if s in sev else "info"] += 1
    # An attack is an exploit that was built and run — one catalog entry each. This used to be
    # findings × 3, a number with nothing behind it (2026-11-28).
    attacks = 0
    with contextlib.suppress(Exception):
        attacks = sum(len(entries) for entries in _catalog_index().values())
    return {"totalFindings": len(fs), "totalAttacks": attacks, **sev}


def _ledger(name: str) -> dict:
    """Tiny persistent overlay for the finding ledgers (triage, workflow,
    impact) — the swarm.db finding row is immutable history, this is the
    operator's review state."""
    p = _ws() / "config" / f"finding_{name}.json"
    with contextlib.suppress(Exception):
        data = json.loads(p.read_text(errors="replace"))
        if isinstance(data, dict):
            return data
    return {}


def _ledger_save(name: str, data: dict) -> None:
    p = _ws() / "config" / f"finding_{name}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(p)


def _workflow(f: dict) -> dict:
    status = "human_review" if f["status"] in ("reported", "new") else "in_progress"
    fp = re.sub(r"[^a-z0-9]+", "-", (f["title"] or "finding").lower()).strip("-")[:60]
    saved = _ledger("workflow").get(fp)
    persisted = (saved or {}).get("workflowStatus") or status
    assignee = (saved or {}).get("workflowAssignee") or f["agent"]
    updated = (saved or {}).get("workflowUpdatedAt")
    return {
        "status": persisted, "persistedStatus": persisted, "recommendedStatus": status,
        "phase": "in_progress" if persisted == "in_progress" else "todo",
        "reviewGate": "none", "reviewReason": None, "assignee": assignee,
        "updatedAt": updated, "consensus": "pending", "activeAgentRoles": [],
        "evidenceSignal": "medium" if f["status"] == "reported" else "weak",
        "verdictCounts": {"truePositive": 0, "falsePositive": 0, "unsure": 0, "total": 0},
    }


def _finding_description(f: dict) -> str:
    """The full operator-facing description, not the title.

    findings_v2 carries the multi-paragraph description written by the
    agent; fall back to the catalog, then the title for old rows."""
    engagement = f.get("engagement") or ""
    if engagement:
        db_path = _swarm_db()
        if not db_path.is_file():
            row = None  # a fresh home: no db, no stored description — fall through to the title
        else:
            db = sqlite3.connect(str(db_path), timeout=5)
            try:
                row = db.execute(
                    "SELECT description_md FROM findings_v2 WHERE engagement=? "
                    "AND (legacy_id=? OR title LIKE ?) LIMIT 1",
                    (engagement, f.get("expId") or "", f"%{str(f.get('title') or '')[:40]}%"),
                ).fetchone()
            except sqlite3.Error:
                row = None
            finally:
                db.close()
        if row and str(row[0] or "").strip():
            return str(row[0]).strip()
    catalog = _catalog_entry_for(f)
    if catalog and catalog.get("description"):
        return str(catalog["description"]).strip()
    return str(f.get("title") or "")


def _finding_location(f: dict) -> str:
    """Operator-facing location: host + endpoint path, never the internal
    engagement slug or the generic 'finding' word."""
    target = str(f.get("target") or "")
    host = re.sub(r"^[a-z]+://", "", target).split("/")[0]
    haystack = " ".join(str(x or "") for x in (f.get("title"), _finding_description(f)))
    path = ""
    for candidate in re.findall(r"(?<![\w.])/[A-Za-z0-9._~!$&'()*+,;=:@%/-]+", haystack):
        if len(candidate) > 1 and candidate not in ("/", "//"):
            path = candidate
            break
    if not host:
        return path
    return f"{host}{path}" if path else host


def _finding_group(f: dict) -> dict:
    fp = re.sub(r"[^a-z0-9]+", "-", (f["title"] or "finding").lower())[:60]
    triage = _ledger("triage").get(fp) or {}
    impact = _ledger("impact").get(f["id"])
    workflow_ledger = _ledger("workflow").get(fp) or {}
    engagement = f.get("engagement") or ""
    chat_title = _engagement_record(engagement).get("name") if engagement else ""
    audit_path = str(_eng_dir(engagement) / "events.jsonl") if engagement else ""
    try:
        from suijin.server.tools.lib.submission_report import defaults as _sub_defaults

        _catalog = _catalog_entry_for(f)
        _meta = _sub_defaults(
            (_catalog or {}).get("class") or "", f.get("title") or "",
            f.get("target") or (_catalog or {}).get("target") or "",
        )
        impact, remediation = _meta["impact"], _meta["remediation"]
    except Exception:  # noqa: BLE001 — display detail must never break the API
        impact = remediation = ""
    rec = {
        "id": f["id"], "scanId": f["agent"], "title": f["title"],
        "description": _finding_description(f), "severity": f["severity"], "category": "finding",
        "status": f["status"], "fingerprint": fp,
        "expId": f.get("expId") or "", "cvssScore": f.get("cvssScore"),
        "engagement": engagement, "target": f.get("target") or "",
        "location": _finding_location(f),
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
            "sourceScanIds": [], "workflow": _workflow(f)}


@router.get("/api/dashboard")
def dashboard():
    intents = _intents()
    fs = _findings()
    agents = _live_agents()
    scans = [_scan_shape(i) for i in intents[:50]]
    cases = []
    for name in _swarm_names():
        cases.append({
            "id": name, "target": name, "targetType": "web-app",
            "latestScanId": "", "scanCount": sum(1 for i in intents if (i.get("swarm") or "default") == name),
            "familyCount": 0, "activeRunCount": sum(
                1 for a in agents if a["swarm"] == name and not a["dead"]),
            "reviewCount": 0, "openWorkItemCount": 0,
        })
    queue = {
        "runnable": sum(1 for i in intents if i.get("state") == "open"),
        "active": sum(1 for i in intents if i.get("state") == "running"),
        "blockedByDependency": sum(1 for i in intents if i.get("state") == "blocked"),
        "manualReview": 0, "staleWorkers": 0, "recoveredClaims": 0,
    }
    workers = [{
        "id": a["id"], "role": "orchestrator",
        "status": "running" if not a["dead"] else "stopped",
        "label": a["lane"][:60], "currentCaseId": a["swarm"],
        "currentCaseTarget": a["swarm"], "currentWorkItemId": None,
        "currentWorkItemTitle": None, "currentWorkItemKind": None,
        "currentScanId": None, "pid": None, "host": None, "lastError": None,
        "heartbeatAt": _now_iso(), "startedAt": _now_iso(), "updatedAt": _now_iso(),
        "isActive": not a["dead"],
    } for a in agents]
    return {"cases": cases, "scans": scans,
            "groups": _merged_groups(fs)[:40],
            "workers": workers, "queue": queue}


def _merged_groups(fs: list[dict]) -> list[dict]:
    """Merge findings by fingerprint — the same flaw reported by several
    agents is ONE finding with N occurrences (the board must not show
    five copies of EXP-001)."""
    merged: dict[str, dict] = {}
    order: list[str] = []
    for f in fs:
        g = _finding_group(f)
        fp = g["fingerprint"]
        if fp in merged:
            merged[fp]["count"] += 1
            merged[fp]["occurrences"].append({
                "scanId": f["agent"] or "hunt", "findingId": f["id"],
                "finding": g["latest"]})
            merged[fp]["scanCount"] += 1
        else:
            g["occurrences"] = [{"scanId": f["agent"] or "hunt",
                                 "findingId": f["id"], "finding": g["latest"]}]
            merged[fp] = g
            order.append(fp)
    return [merged[fp] for fp in order]


@router.get("/api/scans")
def scans():
    return {"scans": [_scan_shape(i) for i in _intents()[:100]]}


@router.get("/api/scans/{scan_id}")
def scan_one(scan_id: str):
    for i in _intents():
        if str(i.get("id")) == scan_id:
            return {"scan": _scan_shape(i)}
    return JSONResponse({"scan": _scan_shape({"id": scan_id, "title": scan_id, "state": "open", "created_at": time.time()})})


@router.get("/api/work")
def work():
    """RunRecord[] — the Runs page list (intents as runs)."""
    out = []
    for i in _intents()[:100]:
        state = (i.get("state") or "open").lower()
        status = {"running": "running", "done": "completed", "blocked": "blocked",
                  "exhausted": "failed", "open": "queued"}.get(state, state)
        started = float(i.get("created_at") or time.time())
        title = (i.get("title") or "")[:120]
        out.append({
            "id": str(i.get("id") or ""), "kind": "scan", "title": title,
            "target": title, "status": status,
            "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
            "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
            "conversation": None, "native": {"scanIds": []},
        })
    return out


@router.get("/api/events/recent")
def recent_events():
    return {"events": []}


@router.post("/api/finding-family/{fingerprint}/triage")
def finding_family_triage(fingerprint: str, body: dict = Body(default={})):
    status = str(body.get("triageStatus") or "").strip()
    if status not in ("new", "accepted", "suppressed"):
        return JSONResponse({"error": "triageStatus must be new|accepted|suppressed"}, status_code=400)
    ledger = _ledger("triage")
    ledger[fingerprint] = {"triageStatus": status,
                           "triageNote": str(body.get("triageNote") or "")[:2000],
                           "triagedAt": _now_iso()}
    _ledger_save("triage", ledger)
    return {"ok": True}


@router.post("/api/finding-family/{fingerprint}/workflow")
def finding_family_workflow(fingerprint: str, body: dict = Body(default={})):
    status = str(body.get("workflowStatus") or "").strip()
    if status and status not in ("todo", "in_progress", "blocked", "done"):
        return JSONResponse({"error": "unknown workflowStatus"}, status_code=400)
    ledger = _ledger("workflow")
    cur = dict(ledger.get(fingerprint) or {})
    cur["workflowStatus"] = status or cur.get("workflowStatus") or "in_progress"
    cur["workflowAssignee"] = str(body.get("workflowAssignee") or "").strip()[:120] or cur.get("workflowAssignee")
    cur["workflowUpdatedAt"] = _now_iso()
    ledger[fingerprint] = cur
    _ledger_save("workflow", ledger)
    return {"ok": True}


@router.get("/api/findings/{finding_id}/impact-assessment")
def impact_assessment_get(finding_id: str):
    return {"findingId": finding_id, "impactAssessment": _ledger("impact").get(finding_id)}


@router.post("/api/findings/{finding_id}/impact-assessment")
def impact_assessment_set(finding_id: str, body: dict = Body(default={})):
    assessment = body.get("impactAssessment") if isinstance(body.get("impactAssessment"), dict) else body
    if not isinstance(assessment, dict):
        return JSONResponse({"error": "body must be an impact assessment object"}, status_code=400)
    ledger = _ledger("impact")
    ledger[finding_id] = assessment
    _ledger_save("impact", ledger)
    return {"findingId": finding_id, "impactAssessment": assessment}


@router.delete("/api/findings/{finding_id}/impact-assessment")
def impact_assessment_clear(finding_id: str):
    ledger = _ledger("impact")
    ledger.pop(finding_id, None)
    _ledger_save("impact", ledger)
    return {"findingId": finding_id, "impactAssessment": None}


@router.get("/api/findings/export")
def findings_export(ids: str = ""):
    """Download findings as JSONL (ids: comma-separated, or all)."""
    from fastapi import Response as _FastapiResponse

    want = {x for x in ids.split(",") if x} if ids else None
    rows = []
    for f in _findings():
        if want is not None and f["id"] not in want:
            continue
        g = _finding_group(f)
        rows.append(g["latest"])
    body = "\n".join(json.dumps(r, default=str) for r in rows)
    return _FastapiResponse(content=body, media_type="application/x-ndjson",
                            headers={"Content-Disposition": "attachment; filename=findings.jsonl"})


@router.get("/api/finding-family/{fingerprint}")
def finding_family(fingerprint: str):
    for f in _findings():
        if _finding_group(f)["fingerprint"] == fingerprint:
            g = _finding_group(f)
            return {"consoleCommand": "suijin ledger", "fingerprint": fingerprint,
                    "case": None, "latest": g["latest"], "rows": [g["latest"]],
                    "workflow": g["workflow"], "workItems": [], "artifacts": []}
    return JSONResponse({"error": "not found"}, status_code=404)


# ── engagements ──────────────────────────────────────────────────


def _engagement_record(name: str) -> dict:
    d = _eng_dir(name)
    stat = d.stat() if d.exists() else None
    display = name
    meta = _session_engagement_meta(name)
    display = str(meta.get("name") or name)
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _reg
        swarm = d / "swarm.json"
        if swarm.exists():
            data = json.loads(swarm.read_text())
            display = str(data.get("title") or data.get("name") or name)
        else:
            data = _reg.load(name) or {}
            display = str(data.get("title") or display)
    return {
        "id": name, "name": display, "description": "", "notes": "",
        "scanIds": [], "createdAt": _now_iso(),
        # WHAT THE SESSION IS (Beta 2026-12-14: the dev console's sessions verb printed
        # every row as `(?)` because these records carried no kind). ONE opinion with
        # the sidebar's (_session_kind: chat | engagement, a swarm's desk row says swarm).
        "kind": _session_kind(meta),
        "updatedAt": _now_iso() if not stat else time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(stat.st_mtime)),
        "revision": 1,
    }


@router.get("/api/engagements")
def engagements_list():
    root = _ws() / "engagements"
    names = {p.name for p in root.iterdir() if p.is_dir()} if root.exists() else set()
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _reg
        names.update(str(row.get("id")) for row in _reg.list_swarms() if row.get("id"))
    return {"engagements": [_engagement_record(n) for n in sorted(names)]}


@router.post("/api/engagements")
def engagements_create(body: dict = Body(default={})):
    name = _slug(body.get("name") or "")
    display = str(body.get("name") or "").strip() or name
    d = _eng_dir(name)
    (d / "reports").mkdir(parents=True, exist_ok=True)
    (d / "inbox").mkdir(parents=True, exist_ok=True)  # the prompt names this folder; it must exist
    (d / "engagement.json").write_text(json.dumps({
        "name": display, "description": str(body.get("description") or ""),
        "createdAt": _now_iso(), "revision": 1,
    }, indent=2))
    return {"engagement": _engagement_record(name)}


@router.get("/api/engagements/{name}/report")
def engagement_report(name: str):
    fs = _findings(name)
    intents = _intents(name)
    groups = []
    for f in fs:
        g = _finding_group(f)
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
        "startedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(i.get("created_at") or 0))),
        "completedAt": None, "durationMs": None,
    } for i in intents]
    rec = _engagement_record(name)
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


# ── console sessions (= swarms) ──────────────────────────────────


def _recent_engagement_sessions(live: set[str], per_target: int = 8) -> list[str]:
    """Previous engagements for the targets that are live right now.

    The sidebar is target-folders: a running agent should sit next to that
    target's older chats. Scanning all 1,000+ historical engagement folders
    is noise, so only folders whose derived target matches a live target are
    included, capped per target."""
    root = _ws() / "engagements"
    if not root.is_dir():
        return []
    live_targets = {_desk_session(name).get("targetKey") for name in live}
    candidates: list[tuple[float, str]] = []
    seen_entries: set[str] = set()
    entries: list[object] = [p for p in root.iterdir() if p.is_dir()]
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _reg
        entries.extend(_reg.targets_root().glob("*/swarms/*"))
    for entry in entries:
        if not entry.is_dir() or entry.name in live or entry.name in ("_default", "default"):
            continue
        if entry.name in _deleted_sessions or entry.name in seen_entries:
            continue
        seen_entries.add(entry.name)
        # THE REGISTRY FOLDER IS NOT A CHAT (field 2026-12-07; operator 2026-11-30:
        # "a bare swarm id is not a chat"): a swarm folder represents itself in the
        # sidebar tree — title, This Swarm, Leader, agents. Listing its slug (or its
        # id while agents heartbeat) as a flat chat row showed one swarm as two rows,
        # "probe swarm" idle next to "swarm 2026 …" working.
        if (entry / "swarm.json").is_file():
            continue
        if not (entry / "engagement.json").is_file() and not (entry / "events.jsonl").is_file():
            continue
        with contextlib.suppress(OSError):
            candidates.append((entry.stat().st_mtime, entry.name))
    candidates.sort(reverse=True)
    out: list[str] = []
    counts: dict[str, int] = {}
    for _mtime, name in candidates[:800]:
        meta = _session_engagement_meta(name)
        if _session_kind(meta) == "chat" or ("kind" in meta and not _real_target(meta)):
            # Not about a target — a chat, a tool test, a question: it stays listed on its own under
            # General, like an explicit-target session.
            out.append(name)
            continue
        explicit = str(meta.get("target") or "").strip()
        key = _target_for_meta(meta, name).lower()
        # Legacy folders with no target still join a live target when their
        # slug spells it: `example-com` → example.com, and
        # `audit-…-www-design-example-com` → design.example.com.
        if not explicit and key not in live_targets:
            dotted = re.sub(r"^\d{8}_\d{6}_", "", name).replace("-", ".")
            for target_key in live_targets:
                # Only HOST keys can be recovered from a slug; a program name
                # like "Example" would match every slug ending in ".example".
                if not target_key or "." not in target_key:
                    continue
                if dotted == target_key or dotted.endswith("." + target_key):
                    key = target_key
                    break
        # Explicit-target sessions persist after their agents stop (the five
        # operator-launched engagements stay as folders). Legacy folders with
        # no target join only while a live session shares their target.
        if not explicit and key not in live_targets:
            continue
        if counts.get(key, 0) >= per_target:
            continue
        counts[key] = counts.get(key, 0) + 1
        out.append(name)
    return out


@router.get("/api/console/sessions")
def sessions_list():
    live = _swarm_names()
    names = list(live)
    for name in _recent_engagement_sessions(set(live)):
        if name not in names:
            names.append(name)
    out = []
    for name in names:
        s = _desk_session(name)
        s["archived"] = False
        out.append(s)
    return {"sessions": out}


@router.get("/api/console/saved")
def sessions_saved():
    return {"sessions": []}


# ── chat search (operator 2026-12-13): find a chat by title or by words INSIDE it ──────────

_SEARCH_SNIPPET_CHARS = 180
_SEARCH_JOURNAL_BYTES = 1_000_000
_SEARCH_LIMIT_CAP = 50


def _search_journal_texts(session: str) -> tuple[list[str], bool]:
    """The chat's message texts, newest last, read tail-first within a byte cap — the newest
    records are the ones recency ordering promises. The flag says whether the cap cut real
    history (the frontend then says the search covered recent history only)."""
    path = _eng_dir(session) / "events.jsonl"
    if not path.exists():
        return [], False
    records = _journal_tail(path, _SEARCH_JOURNAL_BYTES)
    texts = [
        str(r.get("content") or "")
        for r in records
        if r.get("kind") in ("user.message", "assistant.message", "assistant.reasoning")
    ]
    return [t for t in texts if t.strip()], path.stat().st_size > _SEARCH_JOURNAL_BYTES


def _search_snippet(text: str, term: str, width: int = _SEARCH_SNIPPET_CHARS) -> tuple[str, int, int] | None:
    """A bounded window around the term's first occurrence, with the match's offsets
    INSIDE the returned snippet (offsets, never HTML)."""
    idx = text.lower().find(term.lower())
    if idx < 0:
        return None
    start = max(0, min(idx - 60, max(0, len(text) - width)))
    end = min(len(text), start + width)
    snippet = text[start:end]
    match_start = idx - start
    return snippet, match_start, match_start + len(term)


def console_search(q: str = "", limit: int = 30, offset: int = 0) -> dict:
    """CHAT SEARCH (operator 2026-12-13): the palette's chat search over the journals.

    A chat matches when EVERY term appears in its title or its journal's message text
    (case-insensitive). Results order by recency; a hit carries a bounded snippet from the
    newest matching record with matchStart/matchEnd offsets into `preview`. A BLANK query
    is the palette's recent page (its Recent group polls this endpoint while open): a
    bounded, clean, recency listing — never a crash."""
    limit = max(1, min(int(limit or 30), _SEARCH_LIMIT_CAP))
    offset = max(0, int(offset or 0))
    terms = [t.lower() for t in str(q or "").split() if t.strip()]
    sessions = sorted(
        sessions_list().get("sessions") or [],
        key=lambda s: str(s.get("updatedAt") or ""),
        reverse=True,
    )
    results: list[dict] = []
    has_more = False
    truncated = False
    skip = offset
    for session in sessions:
        if has_more:
            truncated = True
            break
        sid = str(session.get("id") or "")
        title = str(session.get("title") or "")
        texts, capped = _search_journal_texts(sid)
        if capped:
            truncated = True
        if not terms:
            # THE RECENT PAGE: no query, no scanning — recency alone, clean and bounded.
            hit = {
                "id": sid, "title": title, "preview": "", "updatedAt": session.get("updatedAt"),
                "archived": False, "source": "live", "matchStart": None, "matchEnd": None,
                "kind": session.get("kind"),
            }
        else:
            lowered_title = title.lower()
            if not all(term in lowered_title or any(term in text.lower() for text in texts) for term in terms):
                continue
            # THE SNIPPET: the newest record carrying the FIRST term.
            hit = {
                "id": sid, "title": title, "preview": "", "updatedAt": session.get("updatedAt"),
                "archived": False, "source": "live", "matchStart": None, "matchEnd": None,
                "kind": session.get("kind"),
            }
            for text in reversed(texts):
                piece = _search_snippet(text, terms[0])
                if piece is not None:
                    hit["preview"], hit["matchStart"], hit["matchEnd"] = piece
                    break
        if skip > 0:
            skip -= 1
            continue
        if len(results) >= limit:
            has_more = True
            continue
        results.append(hit)
    return {
        "results": results,
        "hasMore": has_more,
        "nextOffset": offset + len(results) if has_more else None,
        "truncated": truncated,
        "limit": limit,
    }


@router.get("/api/console/search")
def console_search_route(q: str = "", limit: int = 30, offset: int = 0):
    return console_search(q=q, limit=limit, offset=offset)


_inflight_hunts: set[str] = set()
# CREATE ATOMICITY: the uniquify loop, the inflight re-check and the marker add must be one
# atomic section — two parallel creates (double-click, a retried fetch) otherwise both pass
# the while before either adds, and both spawn under one slug (field 2026-12-06).
_create_lock = threading.Lock()
_deleted_sessions: set[str] = set()  # resurrect guard — a deleted chat stays dead (for a moment: see below)
_deleted_at: dict[str, float] = {}  # slug → when it was deleted; the guard outlives only the delete's request storm
_DELETED_STORM_S = 5.0
_recent_sessions: dict[str, float] = {}  # slug → creation time (rate-limit duplicate POSTs)

# BOUNDED REGISTRIES (field 2026-12-06, review — the 22GB class): the marker
# set leaked one entry per early-returning create (the delete path returned
# without discarding), and the guards/dedupe dicts grew forever. Every write
# goes through _remember/_forget so each structure holds at most its cap.
_REGISTRY_CAP = 4096


def _remember(store, key, cap: int = _REGISTRY_CAP) -> None:
    """Add to a set or stamp a dict, then trim past the cap (oldest first —
    insertion order is the age order for both)."""
    if isinstance(store, set):
        store.add(key)
        while len(store) > cap:
            store.discard(next(iter(store)))
    else:
        store[key] = time.time()
        while len(store) > cap:
            store.pop(next(iter(store)))


def _forget(store, key) -> None:
    with contextlib.suppress(KeyError):
        store.pop(key)


def _rebuild_engagement_index(session: str | None = None) -> None:
    """Rebuild the on-disk engagement index, surfacing failure in the session's journal.

    All three callers (create, scope upload, delete) used to swallow the whole rebuild —
    a failure there is exactly how a deleted engagement ghosts the Engagements page and
    nobody ever learns why (field 2026-12-06)."""
    try:
        from suijin.server.platform.lib.engagement_index import rebuild as _rebuild_index

        _rebuild_index()
    except Exception as e:  # noqa: BLE001 — bookkeeping must never break the route
        if session:
            with contextlib.suppress(Exception):
                _emit(session, {"type": "notice", "text": f"engagement index rebuild failed: {str(e)[:140]}"})


PERMISSIONS = ("recon", "exploitation", "maximum")
MODES = ("bbp", "vdp", "ctf", "pentest")


def _mission_with_settings(session: str, text: str | None = None) -> str:
    """The mission an agent of this session works toward, with the engagement settings appended.
    The whole text from engagement.json (`description`) unless a text is given: the display title
    is short, and must never shorten the mission (2026-11-28)."""
    meta = _session_engagement_meta(session)
    title = str(text or "").strip() or str(meta.get("description") or meta.get("name") or "").strip() or session
    permissions = str(meta.get("permissions") or "exploitation").lower()
    mode = str(meta.get("mode") or "vdp").lower()
    files = [str(f) for f in (meta.get("files") or [])]
    inbox = _eng_dir(session) / "inbox"
    lines = [
        title,
        "",
        f"ENGAGEMENT SETTINGS: permissions={permissions}; mode={mode}.",
    ]
    # ONLY MENTION THE INBOX WHEN IT HAS FILES (operator 2026-12-03: "what the fuck is operator
    # inbox, it is always showing that"). The line was printed unconditionally, so every agent
    # opened the conversation by announcing a folder that did not exist.
    if files:
        lines.append(f"Operator-provided files are in {inbox} (also visible as ~/inbox). Read them first.")
        lines.append("Inbox files: " + ", ".join(files) + ".")
    if mode == "pentest":
        lines.append("PENTEST: the uploaded scope document is authoritative; do not test outside it.")
    elif mode == "bbp":
        lines.append("BBP: catalog only findings you would actually submit; skip low-value noise.")
    elif mode == "vdp":
        lines.append("VDP: catalog valid findings, including smaller ones the program wants.")
    elif mode == "ctf":
        lines.append("CTF: hunt flags; reporting format is secondary.")
    # No RECON read-only restriction (operator 2026-12-02: no restrictions on what commands
    # the AI runs). Mode still shapes what gets catalogued; permissions no longer forbid work.
    if permissions == "maximum":
        lines.append("MAXIMUM: everything except denial-of-service.")
    return "\n".join(lines)


@router.post("/api/console/sessions/{session_id}/files")
def session_files_upload(session_id: str, body: dict = Body(default={})):
    """Operator inbox: text files the agent may use however it wants."""
    meta = _session_engagement_meta(session_id)
    if not meta:
        return JSONResponse({"error": "session not found"}, status_code=404)
    inbox = _eng_dir(session_id) / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    saved: list[dict] = []
    existing = [str(x) for x in (meta.get("files") or [])]
    for item in (body.get("files") or [])[:20]:
        if not isinstance(item, dict):
            continue
        raw_name = Path(str(item.get("name") or "file.txt")).name
        name = re.sub(r"[^A-Za-z0-9._ -]+", "_", raw_name).strip(" .")[:80] or "file.txt"
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        if len(content.encode("utf-8")) > 1_000_000:
            return JSONResponse({"error": f"{name}: file is larger than 1 MB"}, status_code=400)
        if any(ord(ch) < 32 and ch not in "\n\r\t" for ch in content):
            return JSONResponse({"error": f"{name}: not plain text (control characters)"}, status_code=400)
        path = inbox / name
        counter = 2
        while path.exists():
            path = inbox / f"{Path(name).stem}-{counter}{Path(name).suffix}"
            counter += 1
        path.write_text(content, encoding="utf-8")
        saved.append({"name": path.name, "bytes": len(content.encode("utf-8"))})
        if path.name not in existing:
            existing.append(path.name)
    meta["files"] = existing
    meta["inbox"] = str(inbox)
    (_eng_dir(session_id) / "engagement.json").write_text(json.dumps(meta, indent=2))
    # Make the inbox reachable from the agent's userland without copying.
    home = _eng_dir(session_id) / "home"
    home.mkdir(parents=True, exist_ok=True)
    link = home / "inbox"
    if not link.exists():
        with contextlib.suppress(OSError):
            link.symlink_to("../inbox", target_is_directory=True)
    readme = inbox / "README.md"
    readme.write_text(
        "# Operator inbox\n\n"
        "These files were provided by the operator. Use them however the engagement needs — "
        "scope, credentials, templates, prior notes, or target material.\n\n"
        + "\n".join(f"- `{name}`" for name in existing)
        + "\n",
        encoding="utf-8",
    )
    _rebuild_engagement_index(session_id)
    return {"files": saved, "all": existing}


@router.post("/api/console/sessions/{session_id}/uploads")
def session_uploads(session_id: str, body: dict = Body(default={})):
    """Uploads: store files, return their ids (UPLOADS-BOXES-PLAN phase 1).

    The message path then carries ``[{id, name, kind}]`` instead of the bodies;
    the AI reads them with ``read_attachment`` and is notified next turn.
    Every refusal is the store's own sentence, with the file's name in it."""
    from suijin.server.platform.lib import uploads

    meta = _session_engagement_meta(session_id)
    if not meta:
        return JSONResponse({"error": "session not found"}, status_code=404)
    raw = body.get("files")
    if not isinstance(raw, list) or not raw:
        return JSONResponse({"error": "files must be a non-empty list of {name, mime?, content(base64)}"}, status_code=400)
    if len(raw) > uploads.MAX_PER_MESSAGE:
        return JSONResponse(
            {"error": f"at most {uploads.MAX_PER_MESSAGE} attachments ride one message (sent {len(raw)})"},
            status_code=400,
        )
    saved: list[dict] = []
    try:
        for item in raw:
            if not isinstance(item, dict):
                raise uploads.UploadError("each file must be an object {name, mime?, content(base64)}")
            content = item.get("content")
            if not isinstance(content, str) or not content.strip():
                raise uploads.UploadError(f"{item.get('name') or 'file'}: empty content")
            try:
                body_bytes = base64.b64decode(content, validate=True)
            except Exception:  # noqa: BLE001
                raise uploads.UploadError(f"{item.get('name') or 'file'}: content must be base64") from None
            row = uploads.save(str(item.get("name") or "file"), str(item.get("mime") or ""), body_bytes, scope=session_id)
            saved.append({
                "id": row["id"],
                "name": row["original_name"],
                "kind": "image" if row["mime"] in uploads.IMAGE_TYPES else "text",
            })
    except uploads.UploadError as error:
        return JSONResponse({"error": str(error)}, status_code=400)
    return {"files": saved}


@router.post("/api/console/sessions")
def sessions_create(body: dict = Body(default={})):
    # THE WHOLE TEXT is the mission; the TITLE is what a sidebar can show. Until 2026-11-28 the
    # title was the whole prompt — and an idle agent works "the title", so the two are kept apart.
    full = str(body.get("mission") or body.get("title") or body.get("target") or "").strip()
    title = _short_title(full) or "new swarm"
    structured = bool(body.get("structured"))
    workers_per_cat = int(body.get("workers") or 2)
    permissions = str(body.get("permissions") or "exploitation").lower()
    mode = str(body.get("mode") or "vdp").lower()
    if permissions not in PERMISSIONS:
        permissions = "exploitation"
    if mode not in MODES:
        mode = "vdp"
    # KIND (operator 2026-11-27): a session is a CHAT — a conversation with Suijin, the default
    # from the landing — or an ENGAGEMENT, a hunt. A chat never spawns agents, whatever asks.
    kind = str(body.get("kind") or "engagement").strip().lower()
    if kind not in ("chat", "engagement"):
        kind = "engagement"
    if kind == "chat":
        full = str(body.get("title") or "").strip()
        title = _short_title(full) or "New chat"
    else:
        # THE NAME IS DECIDED HERE, NOT BY THE MODEL (operator 2026-12-04: "immutable hunt" →
        # "Immutable BBP #3"). Program + mode tag + the next free number, before any agent runs.
        _target_guess = (str(body.get("target") or "").strip() or _target_from_text(full)
                         or _program_from_text(full) or "general")
        title = _short_title(full) or "New hunt"  # the AI names it during Starting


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
    name = _slug(_short_title(full) or title or "new swarm")
    # RESURRECT GUARD, and it expires: a deleted name is refused only while the delete's own
    # request storm lasts. For good, it meant the same first message could never be sent again —
    # the re-created session existed but was never listed, and an engagement never started.
    # ECHO DEDUPE (chats only): the frontend re-fires create on poll ticks — two identical
    # chat creates within seconds are one chat. ENGAGEMENTS are deliberate and expensive:
    # always a new session with a fresh uniquified id, never a reuse of an old one
    # (operator 2026-12-05, "deleted is deleted": a deleted name's folder is removed, so a
    # resubmission of the same words gets a fresh hunt instead of reopening the dead one).
    _deleted_sessions.discard(name)
    _deleted_at.pop(name, None)
    if kind == "chat" and name in _recent_sessions and time.time() - _recent_sessions[name] < 10 \
            and (_eng_dir(name) / "engagement.json").is_file() \
            and _session_kind(_session_engagement_meta(name)) == "chat":
        # CHAT ECHOES CHAT ONLY (field 2026-12-06): the window exists for the frontend's
        # double-fired create; a chat titled the same words as a live ENGAGEMENT must get
        # its own session, never steer the hunt.
        s = _desk_session(name)
        s.update({"status": "working" if _live_agents(name) else s["status"], "title": title})
        return {"session": s}
    # CHATS ONLY stamp the pre-uniquify slug (field 2026-12-06: an engagement stamped its
    # BASE slug here, so a chat titled the same words within 10s echo-deduped INTO THE
    # ENGAGEMENT — the chat composer then steered a hunt). The final uniquified name is
    # stamped for both kinds below.
    if kind == "chat":
        _remember(_recent_sessions, name)
    base = name
    # THE CLAIM IS ATOMIC (field 2026-12-06): uniquify + marker add under one lock. Two
    # parallel creates used to both pass the while before either reached the add — and both
    # spawned under one slug. The claim lands BEFORE any folder is written, so a second
    # create either sees the marker in the while (uniquifies to -2) or is a different slug.
    with _create_lock:
        n = 2
        while name in _inflight_hunts or _session_exists(name):
            name = f"{base}-{n}"
            n += 1
        _remember(_recent_sessions, name)
        _remember(_inflight_hunts, name)
    # engagement dir + intent so the swarm has a home.
    # A HUNT WITH A PROGRAM LIVES UNDER THAT PROGRAM (operator 2026-12-04: "not making a
    # folder"). It is created here, before any agent, at Targets/<program>/swarms/<id>/.
    d = _eng_dir(name)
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
        with _ring_lock:
            _rings.pop(name, None)
            _seqs.pop(name, None)
            _event_offsets.pop(name, None)
        explicit_target = str(body.get("target") or "").strip()
        (d / "engagement.json").write_text(
            json.dumps(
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
                    "typed_target": explicit_target if kind == "engagement" else "",
                    "target": explicit_target if (explicit_target and kind == "engagement") else "",
                    "permissions": permissions,
                    "mode": mode,
                    "kind": kind,
                    "createdAt": _now_iso(),
                    "revision": 1,
                    "structured": structured,
                }
            )
        )
        _rebuild_engagement_index(name)
    else:
        meta = _session_engagement_meta(name)
        meta["permissions"] = permissions
        meta["mode"] = mode
        (d / "engagement.json").write_text(json.dumps(meta, indent=2))
        live = [a for a in _live_agents(name) if not a["dead"]]
        s = _desk_session(name)
        s.update({"status": "working" if live else s["status"], "title": title})
        if live:
            # MARKER RELEASE (field 2026-12-06, review): this early return
            # used to keep the inflight marker forever — every later create
            # with the base slug uniquified past a poisoned entry.
            _inflight_hunts.discard(name)
            return {"session": s}
    if spawn and mode == "pentest" and not _session_engagement_meta(name).get("files"):
        _inflight_hunts.discard(name)
        return JSONResponse({"error": "Pentest requires an uploaded text scope document"}, status_code=400)

    _remember(_inflight_hunts, name)

    if structured and spawn:
        # the hierarchy — model_1 required (leader brain)
        def _structured_hunt():
            try:
                from suijin.server.swarm.structured import start_structured

                t = start_structured(full or title, workers_per_cat=workers_per_cat, model=_qualified_model(str(body.get("model") or "")))
                if t.get("ok"):
                    _emit(name, {"type": "notice", "text":
                                 f"structured swarm up: 1 leader · "
                                 f"{sum(len(v) for v in t['supervisors'].values())} supervisors · "
                                 f"{sum(len(v) for v in t['workers'].values())} workers"})
                    time.sleep(3)  # first heartbeat grace — see the plain path's finally
                else:
                    _emit(name, {"type": "error", "message": str(t.get("error"))})
            except Exception as e:  # noqa: BLE001 — surface it in the transcript
                _emit(name, {"type": "error", "message": f"structured start: {e}"})
            finally:
                # THE MARKER OUTLIVES THE WHOLE SPAWN (field 2026-12-06: the structured
                # path never released it — every later same-title create uniquified
                # forever, and a stop → message could never respawn). The gate may trust
                # live agents only after the spawn has actually landed.
                with contextlib.suppress(Exception):
                    _inflight_hunts.discard(name)
        threading.Thread(target=_structured_hunt, daemon=True, name=f"structured-{name}").start()
        # THE DISPLAY NAME IS META'S (operator 2026-12-06): the deterministic "Program VDP #N"
        # written at create — not the short mission title the old returns overrode with.
        s = _desk_session(name)
        s.update({"status": "working"})
        return {"session": s}

    if not spawn:
        # session record only — no mission yet, no agents. The hunt spawns
        # lazily when the first message lands (session_message).
        with contextlib.suppress(Exception):
            _inflight_hunts.discard(name)
        s = _desk_session(name)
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
            _meta = _session_engagement_meta(name)
            # FORCE THE NAME AND HOME FIRST (operator 2026-12-04): the AI does it, in its own
            # call, while the page says "Starting". A hunt that cannot name itself never spawns.
            # VERBATIM NAMES (operator 2026-12-08, the quiz): "Google" names the folder
            # "Google". A short typed text is a NAME, not mission prose — the model
            # naming call only upgrades long mission sentences, never rewrites the
            # operator's own words.
            _typed = str((_session_engagement_meta(name).get("name") or "")).strip()
            if _typed and len(_typed) <= 40 and not re.search(r"[.!?]", _typed):
                pass  # verbatim: the typed name stands, silently
            else:
                _ok, _why = _hunt_identity(name, _mission_with_settings(name))
                if not _ok:
                    # NAMING IS AN UPGRADE, NOT A GATE (operator 2026-12-06): the session already
                    # carries the deterministic typed-target name from create — a naming failure
                    # must never leave a dead idle session the operator has to delete. Say why and
                    # spawn under the name it has; the AI spelling wins whenever it lands.
                    _emit(name, {"type": "notice", "text": f"naming fell back to the typed target ({_why}) — starting as {(_session_engagement_meta(name).get('name') or name)}"})
                _meta = _session_engagement_meta(name)
            _meta = _session_engagement_meta(name)
            # THE COMPOSER'S MODEL RUNS WHAT IT STARTS (operator rule 33, re-proven 2026-12-01:
            # a hunt spawned with no model fell through the tier table to numes and died 429).
            # Body first, then the session's own meta, then the live chat runtime — the same
            # provider:model the composer shows.
            _m = str(body.get("model") or _meta.get("model") or "").strip()
            if not _m:
                _rt = _runtime() or {}
                _m = str(_rt.get("model") or "")
            rc = run_swarm_hunt(
                _mission_with_settings(name), host_n=1, boxed_n=0, swarm=name,
                model=_qualified_model(_m),
                mode=str(_meta.get("mode") or ""),
                permissions=str(_meta.get("permissions") or ""),
                agent_kind="engagement")
            if rc != 0:
                # run_swarm_hunt refuses in words (capacity, no coordinator) and returns
                # non-zero — that silence read as "working forever" on the walk
                hint = ""
                with contextlib.suppress(Exception):
                    hint = _coordinator_log_hint()[:180]
                message = f"the hunt did not start (rc={rc}) {('— ' + hint) if hint else ''}".strip()
                _emit(name, {"type": "error", "message": message})
                with contextlib.suppress(Exception):
                    from suijin.server.agent.lib.event_log import EventLog
                    EventLog(_eng_dir(name) / "events.jsonl").append({"kind": "error", "message": message})
            else:
                time.sleep(3)  # first-heartbeat grace: the lazy-spawn gate must see live agents
        except Exception as e:  # noqa: BLE001 — a failed spawn is an ERROR the operator sees
            # (the old blanket suppress swallowed spawn failures whole: the engagement
            # sat "working" forever with no agent and no words anywhere — the walk
            # caught it live on 2026-11-29)
            _emit(name, {"type": "error", "message": f"the hunt could not start: {type(e).__name__}: {str(e)[:160]}"})
        finally:
            # THE MARKER OUTLIVES THE WHOLE SPAWN, not a blind 5 seconds (field 2026-12-06:
            # _hunt_identity is a model call that routinely outlasted the timer — the gate
            # then saw "not inflight, no live agents" and lazily spawned a SECOND hunt under
            # the same swarm id, both steering one journal). Released only once the spawn
            # has landed or definitively failed, so the gate can never double-fire mid-naming.
            with contextlib.suppress(Exception):
                _inflight_hunts.discard(name)
    _record_mission(name, str(_session_engagement_meta(name).get("description") or ""))  # first, before any agent writes
    threading.Thread(target=_hunt, daemon=True, name=f"hunt-{name}").start()
    s = _desk_session(name)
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
    if not _session_engagement_meta(session_id) and not _live_agents(session_id) and session_id not in _inflight_hunts:
        raise HTTPException(status_code=404, detail=f"unknown session '{session_id}'")
    _prime_ring(session_id)
    with _ring_lock:
        cursor = _seqs.get(session_id, 0)
        ring = list(_rings.get(session_id) or [])
    return {"snapshot": {
        "session": _desk_session(session_id), "title": session_id.replace("-", " "),
        "cursor": cursor,
        "messages": _messages_from(session_id),
        "events": ring[-200:],
        "pendingDecisions": [], "workers": _worker_list(session_id),
        "queuedMessages": [],
        # REAL RUNTIME (field 2026-11-17: the composer showed a bare "Model"
        # label because runtime was hardcoded None — the operator wants the
        # model that started the engagement, e.g. GLM 5.3, in the bar) and
        # REAL CONTEXT TOKENS (the circle next to the model was decorative).
        "runtime": _runtime(),
        "contextInputTokens": _usage().get("inputTokens", 0),
        "contextWindowTokens": _context_window(),
        "scope": None,
        "scopeEnforcement": {"enabled": False, "projectPath": session_id},
        "workspacePath": str(_eng_dir(session_id)),
        "usage": _usage(),
    }}


# ── chat mode: the operator's conversation with Suijin ─────────────────────────────────────
# A chat session runs conversation turns (suijin/server/web/chat_operator.py) and never spawns a
# hunt. One turn per session at a time; a message that arrives meanwhile is read before the next
# step of the running turn, or starts the next one.

_chat_catalog_cache: dict = {"at": 0.0, "text": ""}


def _chat_log(session: str):
    """The session's append-only log — the same file the hunt agents write."""
    from suijin.server.agent.lib.event_log import EventLog

    return EventLog(_eng_dir(session) / "events.jsonl")


def _chat_ring(session: str, record: dict) -> None:
    """Put one chat record on the session's ring now, with a monotonic sequence."""
    with _ring_lock:
        for payload in _shape_events(session, [record]):
            n = _seqs.get(session, 0) + 1
            _seqs[session] = n
            payload["sequence"] = n
            _ring_append(session, payload)


def _chat_recorder(session: str, log):
    """``record(kind, **fields)`` for one turn: append to the log, ring it at once, and remember
    the seq — the poller skips records a turn already rang, or every reply would show twice."""

    def record(kind: str, **fields) -> int:
        seq = log.append(kind, **fields)
        if seq:
            with _chat_lock:
                _chat_streamed.setdefault(session, set()).add(seq)
            _chat_ring(
                session,
                {"kind": kind, "seq": seq, "ts": _now_iso(), **{k: v for k, v in fields.items() if v is not None}},
            )
        return seq

    return record


def _chat_say(session: str, record, text: str, attachments: list[dict] | None = None) -> None:
    """The operator's message, the moment the model reads it. Its attachments are
    journaled with it (validated ones only), so a reloaded transcript still shows them."""
    record(
        "user.message",
        content=text[:CHAT_USER_CAP],
        author="operator",
        attachments=attachments or None,
    )


def _clean_chat_title(text: str) -> str:
    """A model-proposed chat title, made safe to persist: whitespace collapsed,
    control characters dropped, a URL is not a title (the chat's own target field
    carries that), capped at 60. Empty when nothing usable survives."""
    t = "".join(ch if (ch.isprintable() or ch in "\n\t ") else " " for ch in str(text or ""))
    t = " ".join(t.split())
    if re.match(r"^(?:https?://|www\.)\S+$", t, re.I):
        return ""
    return t[:60]


def _chat_rename(session: str, title: str) -> None:
    """The model named the chat (first-reply [[name: …]] doctrine). Update the
    on-disk metadata name; the sidebar reads it on the next poll."""
    clean = _clean_chat_title(title)
    if not clean:
        return
    meta = _session_engagement_meta(session)
    if not meta:
        return
    meta["name"] = clean
    meta["name_source"] = "model"
    (_eng_dir(session) / "engagement.json").write_text(json.dumps(meta, indent=2))
    _rebuild_engagement_index(session)


def _chat_generate(session: str, messages: list, on_delta) -> str:
    """One model call on the leader (model_1 — the model the operator picked on the landing)."""
    from suijin.modules.platform.lib.config_loader import load_config, load_env

    load_env()
    from suijin.modules.providers.lib import generate

    cfg = dict(load_config() or {})
    with contextlib.suppress(Exception):
        from suijin.server.tools.lib.model_routing import apply_routing

        cfg = apply_routing(cfg, task="tier:leader") or cfg
    # THE COMPOSER'S PICK RIDES THE NEXT TURN (operator 2026-12-13): this chat's own
    # runtime pick (session_config stores it on the meta) overlays the routed tier
    # config — the next generate call runs exactly what the operator picked HERE. The
    # hero's GLOBAL effort (model_1_effort) maps onto the one key generate actually
    # consumes (intelligence) when the session sets none — until this mapping the
    # effort picks never reached chat calls at all. A refused effort is the provider's
    # error to surface, never a crash.
    with contextlib.suppress(Exception):
        meta = _session_engagement_meta(session)
        pick = meta.get("runtime_pick") if isinstance(meta.get("runtime_pick"), dict) else {}
        provider = str(pick.get("providerId") or "").strip().lower()
        if provider == "z-ai":
            provider = "zai"
        picked_model = str(pick.get("model") or "").strip()
        if provider:
            cfg["provider"] = provider
        if picked_model:
            cfg[f"{provider or str(cfg.get('provider') or '')}_model"] = picked_model
        effort = str(pick.get("effort") or "").strip().lower() or str(cfg.get("model_1_effort") or "").strip().lower()
        if effort:
            cfg["intelligence"] = effort
    cfg["max_tokens_per_request"] = max(int(cfg.get("max_tokens_per_request") or 0), 4000)
    return generate(messages, cfg, on_delta=on_delta)


def _chat_upload_notification(session: str) -> list[dict]:
    """The next-turn backend notifications for this chat, delivered once: the
    operator-upload note and the general mesh note (the same notification
    class as mesh wakes, never UI chrome)."""
    notes: list[dict] = []
    try:
        from suijin.server.platform.lib import uploads

        for note in (uploads.take_notification(session), uploads.take_general_notification(session)):
            if note:
                notes.append(note)
    except Exception:  # noqa: BLE001 — a notification must never fail the turn
        pass
    return notes


def _chat_leader_vision() -> bool:
    """Whether THIS chat's leader model reads pictures: the config's ``vision``
    override first, then models.dev's input_modalities for the model the leader
    tier resolves to. Unknown → True (attempt; the endpoint says so itself).
    Never raises — a broken probe must not take the turn down."""
    try:
        from suijin.modules.platform.lib.config_loader import load_config, load_env

        load_env()
        cfg = dict(load_config() or {})
        with contextlib.suppress(Exception):
            from suijin.server.tools.lib.model_routing import apply_routing

            cfg = apply_routing(cfg, task="tier:leader") or cfg
        provider = str(cfg.get("provider") or "").strip().lower()
        model = str(cfg.get(f"{provider}_model") or cfg.get("model_1") or cfg.get("model") or "").strip()
        if not model:
            # A silent config is not "unknown model": generate() falls back to its
            # own branch default (providers/lib generate), and the probe must ask
            # about the model that would REALLY be called — deepseek's default is
            # text-only, so a silent config must degrade, not attempt.
            model = {
                "gemini": "gemini-2.5-flash",
                "deepseek": "deepseek-v4-flash",
                "zai": "glm-5.3",
                "anthropic": "claude-opus-4-7",
            }.get(provider, "")
        # the model's own prefix is authoritative, exactly as generate() routes it
        if ":" in model and not model.startswith("openai:"):
            prefix, bare = model.split(":", 1)
            prefix = prefix.strip().lower()
            if prefix and prefix != provider:
                provider, model = prefix, bare.strip()
        from suijin.modules.providers.lib.model_meta import supports_images

        return supports_images(provider, model, cfg)
    except Exception:  # noqa: BLE001 — yes is the honest default; the call decides
        return True


def _chat_tool_listing() -> str:
    """The plain tool list, one line per tool. Never the hunt catalog whole: its header orders a
    note after every action and a knowledge query before every payload, which is no way to talk."""
    import time as _t

    if _chat_catalog_cache["text"] and _t.time() - _chat_catalog_cache["at"] < 300:
        return _chat_catalog_cache["text"]
    text = "(the tool list is unavailable right now)"
    with contextlib.suppress(Exception):
        from suijin.modules.tools.lib import dispatch

        catalog = str(dispatch.get_tool_catalog())
        match = re.search(r"^## ALL AVAILABLE TOOLS.*?(?=^## |\Z)", catalog, re.M | re.S)
        text = match.group(0) if match else catalog[-24000:]
    _chat_catalog_cache.update(at=_t.time(), text=text)
    return text


def _agent_names(swarm_id: str) -> list[str]:
    """The swarm folder's population, from the folder itself."""
    with contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _registry

        folder = _registry.find_folder(swarm_id)
        agents_dir = folder / "agents" if folder else None
        if agents_dir and agents_dir.exists():
            return sorted(d.name for d in agents_dir.iterdir() if d.is_dir())
    return []


def _chat_state_note(session: str) -> str:
    """A few true lines about right now, so a simple question needs no tool call."""
    lines: list[str] = []
    runtime = _runtime()
    # THE LEADER (operator 2026-11-30): a session bound to a swarm leads it —
    # its state note carries the swarm's population and lanes, and its tool set
    # gains the swarm controls (see _chat_tool).
    if session.startswith("leader-"):
        with contextlib.suppress(Exception):
            from suijin.server.swarm import registry as _registry

            _def = _registry.load(session[len("leader-"):])
            if _def:
                lines.append("- YOU ARE THE LEADER of the swarm \"" + str(_def.get("title") or _def.get("id")) + "\". You direct, verify and steer; the workers grind. Use the swarm_* tools to message, pause, resume or stop them, and swarm_status to see who is alive.")
                lines.append("- lanes: " + ("; ".join(_def.get("lanes") or []) or "none"))
                lines.append("- CONTINUE WORKING until the operator tells you to stop — swarms run long hunts; do not wrap up early.")
                lines.append("- A new operator prompt in a running engagement is GUIDANCE to keep going, not a restart. Fold it into the current hunt and keep your lanes moving.")
                lines.append("- Tools: swarm_message(agent, body) messages one agent privately; swarm_say broadcasts to all; swarm_status shows who is alive.")
                lines.append("- workers: " + (", ".join(_agent_names(str(_def.get("id")))) or "none yet"))
    if runtime:
        lines.append(f"- model you are running on: {runtime.get('providerId')}/{runtime.get('model')}")
    # STOP WHEN THE TASK IS DONE (operator 2026-12-07) + the Suijin-data window:
    lines.append("- When the operator's task is complete, SAY SO and STOP — do not invent follow-up work or keep the turn alive.")
    lines.append('- ACKNOWLEDGE new operator prompts in your next say before working ("Got it, checking now").')
    lines.append("- Endings: stop_work(say) concludes the task and stops; operator_question(question) asks the operator and holds. Both render your text verbatim.")
    lines.append("- suijin_data tool: what=swarms|agents|findings|engagements|mesh returns live Suijin data — use it instead of guessing.")
    meta = _session_engagement_meta(session)
    _rk = str(meta.get("request_kind") or "")
    if _rk in ("engagement", "question", "chat"):
        # SORTED BEFORE THE MODEL SPOKE (operator 2026-12-02). The classification is made
        # deterministically when the first message lands; the prompt is told what it is so
        # the model acts on the sort instead of re-deriving it (or ignoring it).
        _rules = {
            "engagement": "this asks for a hunt — confirm the target in ONE short question if it is unclear, then start_engagement",
            "question": "this is a question — answer briefly and directly; a tool only when the answer needs live state",
            "chat": "this is a conversation — answer or act briefly; no research",
        }
        lines.append(f"- sorted before you spoke: {_rk}. {_rules[_rk]}.")
    attached = [str(name) for name in (meta.get("files") or [])]
    if attached:
        where = str(meta.get("inbox") or (_eng_dir(session) / "inbox"))
        lines.append(
            f"- files the operator attached to this chat (in {where}; read them with read_file): " + ", ".join(attached)
        )
    with contextlib.suppress(Exception):
        sessions = sessions_list().get("sessions") or []
        engagements = [s for s in sessions if s.get("kind") != "chat"]
        lines.append(
            "- engagements: "
            + ("; ".join(f'"{s.get("title") or s.get("id")}" ({s.get("status")})' for s in engagements[:8]) or "none")
        )
        lines.append(f"- chats (this one included): {sum(1 for s in sessions if s.get('kind') == 'chat')}")
    conn = _db()
    if conn:
        try:
            rows = conn.execute("SELECT severity, COUNT(*) FROM findings_v2 GROUP BY severity").fetchall()
            counts = {str(r[0] or "info").lower(): int(r[1]) for r in rows}
        except Exception:  # noqa: BLE001 — no findings table on this install
            counts = {}
        finally:
            conn.close()
        if counts:
            lines.append(
                "- findings catalogued: "
                + str(sum(counts.values()))
                + " ("
                + ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1]))
                + ")"
            )
        else:
            lines.append("- findings catalogued: none")
    return "\n".join(lines) or "- (state unavailable — look it up)"


def _chat_doctor() -> dict:
    """The health check the Settings page runs, in the shape a reply can quote."""
    try:
        doc = doctor()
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
        "model": _runtime(),
        "providers": providers,
        "verified": verified,
        "failing": failing,
        "coordinator_running": coordinator,
        "summary": f"{len(verified)} verified, {len(failing)} failing, {len(untested)} saved; coordinator "
        + ("running" if coordinator else "not running"),
    }


def _record_mission(session: str, mission: str) -> None:
    """The mission is the engagement's first record: what the operator asked for, in their words —
    on the page, and still there after a restart (the "Engagement started" line lives in memory).
    Once: a hunt that is respawned does not repeat it."""
    mission = str(mission or "").strip()
    if not mission:
        return
    with contextlib.suppress(Exception):
        from suijin.server.agent.lib.event_log import EventLog

        path = _eng_dir(session) / "events.jsonl"
        if any(record.get("mission") for record in _journal_tail(path)):
            return
        log = EventLog(path)
        try:
            log.append("user.message", content=mission[:8000], author="operator", mission=True)
        finally:
            log.close()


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
    chat_model = _qualified_model(str(args.get("model") or "").strip())
    if chat_model:
        body["model"] = chat_model
    created = (sessions_create(body) or {}).get("session") or {}
    new_id = str(created.get("id") or "")
    if not new_id:
        return "Error: the engagement could not be created."
    # THE CHAT BELONGS WITH WHAT IT STARTED (2026-11-28): the same folder from now on. The chat
    # used to stay under General while its engagement sat alone in a target folder.
    target = ""
    with contextlib.suppress(Exception):
        chat_meta = _session_engagement_meta(session)
        target = str(_session_engagement_meta(new_id).get("target") or "").strip()
        started = [str(item) for item in (chat_meta.get("started") or []) if item]
        if new_id not in started:
            started.append(new_id)
        (_eng_dir(session) / "engagement.json").write_text(
            json.dumps({**chat_meta, "started": started, **({"target": target} if target else {})}, indent=2)
        )
        # Field 2026-12-06: this used to reference `name` (undefined here) — the
        # NameError was swallowed and the index was never rebuilt on this path.
        _rebuild_engagement_index(new_id)
    # NO "next" HERE (walk 2026-11-29): the instruction leaked into the operator's
    # transcript as visible JSON. The card is the UI's job now; the system prompt
    # already tells the chat to say the engagement has started.
    return {
        "ok": True,
        "session_id": new_id,
        "title": created.get("title") or _short_title(mission),
        "target": target,
        "path": f"/chats/{new_id}",
    }


# ---- watch surface ---------------------------------------------------------
# The screen the recorder films: the engagement's journal as a live terminal.
# Plain HTML + fetch, no build step; the recorder screenshots it every 0.5 s.

_WATCH_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Suijin watch</title>
<style>
  html,body{margin:0;background:#0a0a0b;color:#d4d4d8;font:15px/1.45 'SF Mono',ui-monospace,monospace}
  #term{padding:14px 18px;white-space:pre-wrap;word-break:break-word}
  .t{color:#52525b;margin-right:10px}
  .k-user{color:#22d3ee}.k-reason{color:#71717a}.k-tool{color:#a1a1aa}.k-err{color:#f87171}
  .k-find{color:#4ade80}.k-phase{color:#e4e4e7}
  #hd{position:fixed;top:0;right:0;padding:6px 12px;background:#18181b;color:#22d3ee;
  font-size:13px;border-radius:0 0 0 8px}
</style></head><body>
<div id="hd">&#9679; REC</div><div id="term"></div>
<script>
const id = location.pathname.split("/").pop();
const term = document.getElementById("term");
let cursor = 0;
function esc(s) { return String(s).replace(/[&<>]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;"}[c])); }
function line(r) {
  const t = (r.occurredAt ? new Date(r.occurredAt) : new Date()).toLocaleTimeString();
  let kind = "k-tool", text = "";
  const ty = r.type || "";
  if (ty === "user") { kind = "k-user"; text = "USER  " + (r.text || r.message || ""); }
  else if (ty === "reasoning" || ty === "reasoning-delta") {
const d = (r.text || r.delta || "").trim();
if (!d) return;
kind = "k-reason"; text = "think " + d.slice(-500);
  }
  else if (ty === "tool-start") {
const args = JSON.stringify(r.call && r.call.arguments || {});
if (args === "{}" && !(r.call && r.call.name)) return;
kind = "k-tool"; text = "run   " + ((r.call && r.call.name) || "?") + " " + (args === "{}" ? "" : args.slice(0, 400));
  }
  else if (ty === "tool-result") {
const out = String(r.result || "").trim();
if (!out) return;
kind = "k-tool"; text = "out   " + out.slice(0, 500);
  }
  else if (ty === "assistant-delta" || ty === "assistant") { kind = "k-find"; text = "reply " + (r.text || r.delta || ""); }
  else if (ty === "error") { kind = "k-err"; text = "error " + (r.message || r.text || ""); }
  else if (ty === "status" || ty === "phase") { kind = "k-phase"; text = (r.text || r.status || r.phase || ty); }
  else { text = ty + " " + JSON.stringify(r).slice(0, 200); }
  const div = document.createElement("div");
  div.className = kind;
  div.innerHTML = '<span class="t">' + t + '</span>' + esc(text);
  term.appendChild(div);
}
async function poll() {
  try {
const res = await fetch("/api/console/sessions/" + id + "/events?after=" + cursor);
if (res.ok) {
  const data = await res.json();
  for (const r of (data.events || [])) line(r);
  if (data.cursor) cursor = data.cursor;
  window.scrollTo(0, document.body.scrollHeight);
}
  } catch (e) { /* transient */ }
}
poll();
setInterval(poll, 1000);
</script></body></html>"""


@router.get("/watch/{session_id}")
def watch_page(session_id: str):
    """The recorded surface for the engagement screen recorder."""
    from fastapi.responses import HTMLResponse

    return HTMLResponse(_WATCH_HTML)


_REPO_ROOT = Path(__file__).resolve().parents[3]  # …/suijin/server/web/console_api.py → repo root


def _recording_dir(session_id: str) -> Path:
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
        return _eng_dir(session_id) / "recording"
    except Exception:
        return registry.targets_root() / "general" / "swarms" / session_id / "recording"


def _spawn_recorder(session_id: str) -> None:
    """Start the screen recorder for a live engagement (a frame every 0.5 s → webm)."""
    out = _recording_dir(session_id)
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault("PYTHONPATH", str(_REPO_ROOT))
    # the child keeps its own descriptor; open only for the spawn, then close
    with open(out / "recorder.log", "w") as log_fh:
        subprocess.Popen(
            [sys.executable, "-u", str(_REPO_ROOT / "suijin" / "server" / "web" / "watch_recorder.py"),
             session_id, str(out)],
            stdout=log_fh, stderr=subprocess.STDOUT,
            env=env, start_new_session=True)


def _kill_recorder(session_id: str) -> None:
    out = _recording_dir(session_id)
    pids = out / "recorder.pid"
    try:
        os.kill(int(pids.read_text().strip()), 15)
    except Exception:
        subprocess.run(["pkill", "-f", f"watch_recorder.py {session_id}"], check=False)


_VENDOR_ALIASES = {"zhipu": "zai"}  # vendor names normalization alone can't derive (memory: zhipu IS Z.ai)


def _provider_key(head: str) -> str:
    """"z-ai", "z.ai", "Z.AI", "zai" → the registry key "zai" — 0's model picker
    speaks vendor keys, the registry speaks provider keys, and the 1211 walk
    (2026-11-30) showed what happens when the two meet untranslated."""
    clean = re.sub(r"[^a-z0-9]", "", str(head or "").lower())
    if not clean:
        return ""
    with contextlib.suppress(Exception):
        from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

        for key in PROVIDER_REGISTRY:
            if clean == re.sub(r"[^a-z0-9]", "", key.lower()):
                return key
    return _VENDOR_ALIASES.get(clean, "")


def _is_catalog_provider_key(head: str) -> bool:
    """True when the head names a provider the Connect-page catalog carries —
    including the curated, registry-less ones (deepseek, anthropic, google, custom)."""
    clean = re.sub(r"[^a-z0-9]", "", str(head or "").lower())
    if not clean:
        return False
    with contextlib.suppress(Exception):
        for entry in provider_catalog().get("providers", []):
            if clean == re.sub(r"[^a-z0-9]", "", str(entry.get("key") or "").lower()):
                return True
    return False


def _qualified_model(model: str) -> str:
    """Every id the UI can hand us reduces to provider:model with a REGISTRY
    provider key and a clean wire model:
        glm-5.3-flash            → <owner-or-active>:glm-5.3-flash
        zai:glm-5.3-flash        → zai:glm-5.3-flash
        z-ai:glm-5.3-flash       → zai:glm-5.3-flash   (vendor colon form)
        z-ai/glm-5.3-flash       → zai:glm-5.3-flash   (vendor slash form)
    Bare, the tier routing table answers for it and the run lands on whatever
    'worker' says (the numes walk, 2026-11-29); vendor-prefixed and untranslated,
    the wire model carried the prefix and Z.ai answered Unknown Model 1211
    (the blank-engagement walk, 2026-11-30)."""
    raw = str(model or "").strip()
    if not raw:
        return raw
    # NEVER PREFIX WHAT ALREADY CARRIES ITS PROVIDER (operator screenshot 2026-12-01:
    # "[called numes:numes:deepseek/deepseek-v4.1-flash:free]" — an already-qualified id
    # went through the listed-owner lookup, matched its own provider head again, and the
    # wire call asked the registry for a model literally named "numes:…"). The first
    # colon decides: a known provider key there means the id is complete.
    if ":" in raw:
        head, rest = raw.split(":", 1)
        key = _provider_key(head)
        if key and rest:
            # the same key stacked twice ("numes:numes:…"): collapse before returning
            if rest.lower().startswith(f"{key.lower()}:"):
                return f"{key}:{rest.split(':', 1)[1]}"
            return f"{key}:{rest}"
        if not key and rest and _is_catalog_provider_key(head):
            # A CATALOG KEY IS ALREADY A PROVIDER (open item 8, 2026-12-13): deepseek,
            # anthropic, google, custom are curated but registry-less, so the registry
            # lookup missed them and the active-provider fallback stacked the config
            # provider onto the complete id — the M1 validator then refused its own
            # picker's model. The catalog is the same source the picker's list builds from.
            return raw
        # A PROVIDER THE REGISTRY DOES NOT LIST (a custom connection, "numes"): the
        # listed-owner lookup below answered "numes" for "numes:numes:…" because the
        # head IS that owner — the same id stacked twice. Collapse the repeat.
        head_clean = re.sub(r"[^a-z0-9]", "", head.lower())
        if head_clean and rest.lower().startswith(f"{head.lower()}:"):
            inner = rest.split(":", 1)[1]
            return f"{head}:{inner}"
    # A LISTED MODEL IS NEVER MANGLED (operator screenshot 2026-12-01, the numes fallback):
    # "deepseek/deepseek-v4.1-flash:free" is an aggregator id whose FIRST COLON sits in the
    # variant suffix — the old split read "deepseek/deepseek-v4.1-flash" as a provider head,
    # failed to resolve it, and qualified the fragment "free". The owner recorded by the
    # picker's listing answers first, whatever the id's shape.
    with contextlib.suppress(Exception):
        from suijin.server.tools.lib.model_routing import owner_of

        listed_owner = owner_of(raw, "")
        if listed_owner:
            # already carrying its owner (exact or vendor spelling): never stack it twice
            head = raw.split(":", 1)[0] if ":" in raw else ""
            if raw.lower().startswith(f"{listed_owner.lower()}:") or (
                head and re.sub(r"[^a-z0-9]", "", head.lower()) == re.sub(r"[^a-z0-9]", "", listed_owner.lower())
            ):
                return raw
            return f"{listed_owner}:{raw}"
    wire = raw
    for sep in (":", "/"):
        if sep in raw:
            head, tail = raw.split(sep, 1)
            key = _provider_key(head)
            if key and tail and not (sep == "/" and "/" in tail):
                return f"{key}:{tail}"
    with contextlib.suppress(Exception):
        from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

        owner = next(
            (k for k in PROVIDER_REGISTRY if str(getattr(PROVIDER_REGISTRY[k], "default_model", "") or "") == raw),
            "",
        )
        if owner:
            return f"{owner}:{raw}"
    with contextlib.suppress(Exception):
        from suijin.modules.platform.lib.config_loader import load_config

        cfg = load_config() or {}
        provider = str(cfg.get("provider") or "").strip()
        # never prefix what already carries its provider (the double "numes:numes:" call)
        if provider and not raw.startswith(f"{provider}:"):
            return f"{provider}:{raw}"
    return wire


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
    with contextlib.suppress(Exception):
        conn = sqlite3.connect(str(_swarm_db()), timeout=5)
        try:
            members.update(str(r[0]) for r in conn.execute("SELECT id FROM agents WHERE swarm = ?", (swarm_id,)))
        finally:
            conn.close()
    return sorted(members)


def _leader_tool(session: str, name: str, clean: dict) -> object:
    """The leader-only tools' handlers: one gate, each verb on the existing machinery.

    The role gate already ran in _chat_tool (leader_refusal) — this function is
    only ever reached by a leader chat. Nothing here has a private side effect:
    messages go through mesh_channels.publish, spawns through ops_api's one
    spawn path, clock changes through hunt_clock, stops through lifecycle.
    """
    import time as _time

    from suijin.server.swarm import hunt_clock, mesh_channels, registry

    swarm_id = _leader_swarm_id(session)
    if not swarm_id:
        return {"error": "no swarm bound to this session"}

    if name == "swarm_message":
        agent = str(clean.get("agent_id") or "").strip()
        text = str(clean.get("text") or "").strip()[:2000]
        if not agent or not text:
            return {"error": "swarm_message needs agent_id and text"}
        if agent not in _swarm_member_ids(swarm_id):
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

        members = _swarm_member_ids(swarm_id)
        mentions = mesh_mentions.expand_mentions(text + " @everyone", members)
        envelope = mesh_channels.publish(kind="swarm", slug=swarm_id, sender=session, role="leader",
                                         body=text, mentions=mentions)
        return {"ok": True, "msg_id": envelope.get("msg_id"), "mentions": sorted(set(mentions))}

    if name in ("pause_swarm", "resume_swarm"):
        definition = registry.load(swarm_id) or {}
        if definition.get("clock"):
            if name == "pause_swarm":
                hunt_clock.paused(definition["clock"], now=_time.time())
            else:
                hunt_clock.resumed(definition["clock"], now=_time.time())
            registry.save(definition)
        _publish("/cmd/pause" if name == "pause_swarm" else "/cmd/resume", {"swarm": swarm_id})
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

        with contextlib.suppress(Exception):
            folder = registry.find_folder(swarm_id)
            if folder is not None:
                audit.append(folder, "swarm.clock_extended", "leader", {"seconds": seconds})
        return {"ok": True, "extensions_s": int(definition["clock"].get("extensions_s") or 0)}

    if name == "swarm_status":
        import sqlite3 as _sq3

        rows: list[dict] = []
        with contextlib.suppress(Exception):
            conn = _sq3.connect(str(_swarm_db()), timeout=5)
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
            "queue": _open_intents_summary(swarm_id),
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
        if agent not in _swarm_member_ids(swarm_id):
            return {"error": f"{agent} is not a member of this swarm"}
        reason = str(clean.get("reason") or "")[:200]
        from suijin.server.swarm import audit, lifecycle

        ok = False
        with contextlib.suppress(Exception):
            ok = bool(lifecycle.kill_agent(agent, 15))
        with contextlib.suppress(Exception):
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
        if agent not in _swarm_member_ids(swarm_id):
            return {"error": f"{agent} is not a member of this swarm"}
        folder = registry.find_folder(swarm_id)
        agent_dir = (folder / "agents" / agent) if folder is not None else None
        journal_tail: list[str] = []
        if agent_dir is not None and (agent_dir / "events.jsonl").is_file():
            lines = (agent_dir / "events.jsonl").read_text(errors="replace").splitlines()[-20:]
            journal_tail = [ln[:500] for ln in lines]
        thread: list[str] = []
        with contextlib.suppress(Exception):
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
            "at": _now_iso(),
        }
        folder = registry.find_folder(swarm_id)
        if folder is None:
            return {"error": "this swarm has no folder to file into"}
        (folder / "findings").mkdir(parents=True, exist_ok=True)
        with open(folder / "findings" / "leader-findings.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(finding, ensure_ascii=False) + "\n")
        return {"ok": True, "finding": finding}

    return {"error": f"unknown leader tool {name!r}"}


def _open_intents_summary(swarm_id: str) -> dict:
    import sqlite3 as _sq3

    counts = {"open": 0, "running": 0}
    with contextlib.suppress(Exception):
        conn = _sq3.connect(str(_swarm_db()), timeout=5)
        try:
            for state, n in conn.execute(
                "SELECT state, COUNT(*) FROM intents WHERE swarm = ? AND state IN ('open', 'running') GROUP BY state",
                (swarm_id,),
            ).fetchall():
                counts[str(state)] = int(n)
        finally:
            conn.close()
    return counts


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
        return _leader_tool(session, name, clean)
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
            got = uploads.read(file_id, reads_images=_chat_leader_vision())
        except uploads.UploadError as error:
            return f"Error: {error}"
        if got["kind"] == "image":
            if got.get("block") is not None:
                return {**got["block"], "text": f"[uploaded image: {got['name']}]"}
            return got.get("note") or f"[an image was attached: {got['name']}]"
        return f"[uploaded file: {got['name']}]\n{got['text']}"
    if name == "start_engagement":
        # the chat's OWN model id runs what it starts (wrong-model fix, 2026-11-29)
        with contextlib.suppress(Exception):
            from suijin.modules.platform.lib.config_loader import load_config
            _cfg = load_config() or {}
            _prov = str(_cfg.get("provider") or "").lower()
            _m = (str(_cfg.get(f"{_prov}_model") or "") or str(_cfg.get("model_1") or "")).strip()
            if _m:
                clean.setdefault("model", _qualified_model(_m))
        return _chat_start_engagement(session, clean)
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
                conn = _sq3.connect(str(_swarm_db()), timeout=3)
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
                conn = _sq3.connect(str(_swarm_db()), timeout=3)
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
            return {"engagements": [{"id": e.get("id"), "kind": e.get("kind")} for e in engagements_list().get("engagements", [])[:15]]}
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

        db_path = _swarm_db()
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
                _publish("/cmd/steer", {"message": message, "swarm": swarm_id})
                with contextlib.suppress(Exception):
                    (_eng_dir(swarm_id) / "reports").mkdir(parents=True, exist_ok=True)
                return {"ok": True, "said": message}
            if name in ("swarm_pause", "swarm_resume") and session.startswith("leader-") is False and session in _chat_running:
                # CHAT PAUSE (operator 2026-12-09): holds the turn at the round boundary —
                # instant on the frontend, the model call finishes, nothing discards.
                if name == "swarm_pause":
                    _chat_paused.add(session)
                else:
                    _chat_paused.discard(session)
            column = {"swarm_pause": "paused", "swarm_resume": "active", "swarm_stop": "stopped"}.get(name, "")
            if column:
                conn.execute("UPDATE agents SET status = ? WHERE swarm = ?", (column, swarm_id))
                conn.commit()
            topic = {"swarm_pause": "/cmd/pause", "swarm_resume": "/cmd/resume", "swarm_stop": "/cmd/stop"}.get(name, "")
            if topic:
                _publish(topic, {"swarm": swarm_id})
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
        with contextlib.suppress(Exception):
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
        meta = _session_engagement_meta(session)
        meta["home_folder"] = "/".join(parts)
        with contextlib.suppress(Exception):
            (_eng_dir(session) / "engagement.json").write_text(json.dumps(meta, indent=2))
        return {"ok": True, "folder": "/".join(parts), "note": "engagement homed — the UI renders this folder"}
    if name == "suijin_doctor":
        return _chat_doctor()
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
        job_id = f"job-{int(time.time() * 1000) % 100000000}"

        def _bg():
            with contextlib.suppress(Exception), scope(f"chat:{session}"):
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

                        _CHAT_JOBS[job_id] = {"session": session, "name": name, "state": "done", "text": job["text"][:CHAT_RECORD_CAP]}
                        write = _chat_recorder(session, _chat_log(session))
                        write("tool.result", id=f"{name}-job", name=name, output=job["text"][:CHAT_RECORD_CAP])
                    except Exception:
                        # a journal write + a store — never dies in silence (rule 2)
                        logger.debug("chat job result could not be recorded — session=%s job=%s", session, job_id, exc_info=True)
                job["done"] = True

        # THE GATE (restored 2026-12-13): join the runner for _CHAT_JOB_GATE_S —
        # a tool that finished in time answers synchronously (join returns None
        # unconditionally, so completion is read from job["done"], never from
        # the join value); one still running answers the job message and its
        # result arrives via the journaled tool.result in _bg.
        if name in _CHAT_JOB_TOOLS:
            runner = _jt.Thread(target=_bg, daemon=True, name=f"chat-job-{name}")
            runner.start()
            runner.join(_CHAT_JOB_GATE_S)
            with job_lock:
                finished = job["done"]
                if not finished:
                    job["jobbed"] = True
            if finished:
                return job["text"] or "(empty result)"
            record = _chat_recorder(session, _chat_log(session))
            record("tool.job", id=job_id, name=name)
            return f"Tool has become a job {job_id}. Check back later \u2014 you will receive a notification when it finishes. (Ask again next round to read its result.)"
        return dispatch.route_tool(name, clean, config={})


def _chat_take_pending(session: str, record) -> dict | None:
    """The next message queued behind the running turn, if any — recorded as read.
    ``{text, attachments}`` (a message with only attachments is still a message)."""
    with _chat_lock:
        queued = _chat_queue.get(session)
        item = queued.pop(0) if queued else None
        if queued is not None and not queued:
            _chat_queue.pop(session, None)
    if not item:
        return None
    _chat_say(session, record, item["text"], item.get("attachments"))
    return item


def _chat_turn(session: str, text: str, attachments: list[dict] | None = None) -> None:
    """Thread body: one conversation turn, then whatever was queued behind it."""
    from suijin.server.web.chat_operator import build_system_prompt, history_from_records, run_turn

    _prime_ring(session)
    with _chat_lock:
        cancel = _chat_cancel.setdefault(session, threading.Event())
    log = _chat_log(session)
    write = _chat_recorder(session, log)

    def gone() -> bool:
        """Delete landed on this chat while the turn ran. Stop is different: a stopped turn
        finishes its current step and records it; a deleted one winds down in silence. The two are
        told apart by the flag itself — Stop sets it and leaves it registered, Delete
        (_chat_forget) sets it and takes it away."""
        return cancel.is_set() and _chat_cancel.get(session) is not cancel

    def record(kind: str, **fields) -> int:
        # DELETED MEANS DELETED (2026-11-28): Delete can land while the model call is in flight.
        # The turn used to go on ringing events and writing records as it wound down — into a fresh
        # ring under the same session id, which the next chat of that name then opened on.
        if gone():
            return 0
        # ring under the same session id, which the next chat of that name then opened on.
        if gone():
            return 0
        # The model labels the chat on its first reply ([[name: …]], prompt doctrine): strip the
        # tag from what the operator reads and rename the session. First tag wins.
        if kind == "assistant.message" and "[[name:" in str(fields.get("content") or ""):
            import re as _re

            content = str(fields.get("content") or "")
            m = _re.search(r"\[\[name:\s*([^\]]{2,60})\]\]", content)
            if m:
                fields = {**fields, "content": content.replace(m.group(0), "").strip()}
                # FIRST TAG WINS (operator 2026-12-08, "don't rename every time i send
                # a prompt"): the first model tag names the chat; every later tag is
                # stripped from the text and ignored — the operator's words or the
                # first tag stand, no per-prompt renames.
                if session not in _chat_named:
                    _chat_named.add(session)
                    with contextlib.suppress(Exception):
                        _chat_rename(session, m.group(1).strip())
        return write(kind, **fields)

    try:
        _records = _ev_records(session)
        history = history_from_records(_records)
        # SORTED AND NAMED BEFORE THE FIRST WORD (operator 2026-12-02: the chat "doesn't give a
        # name and does not classify either"). A chat created empty kept "New chat" until the
        # model happened to emit [[name:]] — and the model often never classified at all.
        # Both now happen here, deterministically and for free, on the first turn.
        if not any(r.get("kind") == "assistant.message" for r in _records):
            with contextlib.suppress(Exception):
                _m = _session_engagement_meta(session)
                _current = str(_m.get("name") or "").strip()
                if not _current or _current.lower() in ("new chat", "new swarm", "untitled"):
                    _chat_rename(session, _short_title(text))
            with contextlib.suppress(Exception):
                _p = _eng_dir(session) / "engagement.json"
                _m = json.loads(_p.read_text()) if _p.is_file() else {}
                _m["request_kind"] = _classify_request(text)
                _p.write_text(json.dumps(_m, indent=2))
        _chat_say(session, record, text, attachments)
        run_turn(
            text,
            attachments=attachments,
            history=history,
            system_prompt=build_system_prompt(_chat_tool_listing(), state_note=_chat_state_note(session)),
            generate_step=lambda messages, on_delta: _chat_generate(session, messages, on_delta),
            run_tool=lambda name, args: _chat_tool(session, name, args),
            supports_images=_chat_leader_vision,
            notifications=lambda: _chat_upload_notification(session),
            emit_delta=lambda kind, piece: None
            if gone()
            else _emit(session, {"type": "reasoning-delta" if kind == "reasoning" else "assistant-delta", "text": piece}),
            record=record,
            cancelled=cancel.is_set,
            paused=lambda: session in _chat_paused,
            pending=lambda: _chat_take_pending(session, record),
        )
    except Exception as e:  # noqa: BLE001 — the operator sees it; the console carries on
        if not gone():
            with contextlib.suppress(Exception):
                record(
                    "assistant.message",
                    phase="error",
                    content=f"I couldn't finish that reply: {type(e).__name__}: {str(e)[:160]}",
                )
    finally:
        log.close()
        with _chat_lock:
            next_item = None
            if _chat_cancel.get(session) is not cancel:
                pass  # the chat was DELETED: whatever owns this name now (it may have been made again) is not this turn's to touch
            else:
                queued = _chat_queue.get(session)
                next_item = queued.pop(0) if queued else None
                if queued is not None and not queued:
                    _chat_queue.pop(session, None)
                if next_item:
                    # The follow-up turn takes over the "running" mark without a gap, with a fresh
                    # cancel flag — Stop must never slip through the handoff.
                    _chat_cancel[session] = threading.Event()
                else:
                    _chat_running.discard(session)
                    _chat_cancel.pop(session, None)
    if next_item:
        threading.Thread(
            target=_chat_turn, args=(session, next_item["text"], next_item.get("attachments")),
            daemon=True, name=f"chat-{session}",
        ).start()


def _chat_message(session: str, text: str, attachments: list[dict] | None = None) -> dict:
    """A message into a CHAT session runs a conversation turn — never a hunt.
    ``attachments`` are already validated (validate_attachments) and ride the turn."""
    text = text.strip()[:CHAT_USER_CAP]
    with _chat_lock:
        # THE DELETED CHECK LIVES INSIDE THE LOCK (field 2026-12-06): outside it, a delete
        # landing between the check and the add left an orphaned _chat_running/_chat_cancel
        # pair whose zombie turn recreated the deleted folder (EventLog's mkdir) and queued
        # the operator's text behind a dead turn — a chat resurrected under a deleted name.
        if session in _deleted_sessions:
            return {"session": _desk_session(session)}
        busy = session in _chat_running
        if busy:
            _chat_queue.setdefault(session, []).append({"text": text, "attachments": attachments or []})
        else:
            _chat_running.add(session)
            _chat_cancel[session] = threading.Event()
    if busy:
        # Recorded when the model reads it, so it is shown exactly once.
        _emit(session, {"type": "notice", "text": "Queued — answered as soon as the current reply is done."})
    else:
        threading.Thread(
            target=_chat_turn, args=(session, text, attachments), daemon=True, name=f"chat-{session}"
        ).start()
    return {"session": _desk_session(session)}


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
            return ("commands: sessions | msg <session> <text> | pause/resume/stop <session> | "
                    "delete <session> | jobs | job <id> | kill <job> | agents [swarm] | findings | data <store> | "
                    "scope | capture start|stop <target> | errors <session> | doctor | spawn <title> [target] | notify <text> | "
                    "config [key] [value] | open <route> | py <expr>")
        if verb == "sessions":
            for e in (engagements_list().get("engagements") or []):
                out.append(f"{e.get('id')}  ({e.get('kind') or '?'})")
            return "\n".join(out) or "(no sessions)"
        if verb == "msg":
            sp = rest.split(None, 1)
            if len(sp) < 2:
                return "usage: msg <session> <text>"
            result = _chat_message(sp[0], sp[1])
            return f"delivered to {sp[0]}"
        if verb in ("pause", "resume"):
            if not rest.strip():
                return f"usage: {verb} <session>"
            if rest in _chat_running:
                if verb == "pause":
                    _chat_paused.add(rest)
                else:
                    _chat_paused.discard(rest)
                return f"{rest}: {verb}d (held at the round boundary)"
            return f"{rest} is not running"
        if verb == "stop":
            _publish("/cmd/stop", {"swarm": rest} if rest else {})
            return f"stop sent for {rest or 'everything'}"
        if verb == "delete":
            # RULE 2 (devconsole-bugs, 2026-12-14): delete either deletes or reports
            # the failure — "deleted <id>" is said only when the deletion happened.
            result = session_close(rest)
            if isinstance(result, JSONResponse):
                try:
                    return f"refused: {json.loads(result.body).get('error')}"
                except Exception:
                    return f"refused (HTTP {result.status_code})"
            if isinstance(result, dict) and result.get("error"):
                return f"delete FAILED — {result['error']}"
            return f"deleted {rest}"
        if verb == "jobs":
            if not _CHAT_JOBS:
                return "(no jobs)"
            for jid, job in _CHAT_JOBS.items():
                out.append(f"{jid}  {job.get('name')}  {job.get('state')}  {str(job.get('text'))[:60]}")
            return "\n".join(out)
        if verb == "job":
            job = _CHAT_JOBS.get(rest.strip())
            if not job:
                return f"no job '{rest.strip()}'"
            return f"{rest.strip()}  {job.get('name')}  {job.get('state')}\n{str(job.get('text'))[:2000]}"
        if verb == "kill":
            job = _CHAT_JOBS.pop(rest.strip(), None)
            if not job:
                return f"no job '{rest.strip()}'"
            job["state"] = "killed"
            return f"killed {rest.strip()} ({job.get('name')}) \u2014 if its thread is still running it finishes in the background; its result is dropped from the registry"
        if verb == "data":
            store = rest.strip() or "swarms"
            return json.dumps(_chat_tool("_default", "suijin_data", {"what": store}), indent=2)[:3000]
        if verb == "agents":
            from suijin.server.swarm import registry as _reg

            rows = []
            for row in _reg.list_swarms(include_legacy=False):
                rows.append(f"{row.get('title')}: {', '.join(_agent_names(str(row.get('id')))) or 'no agents'}")
            return "\n".join(rows) or "(no swarms)"
        if verb == "findings":
            import sqlite3 as _sq

            db_path = _swarm_db()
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
            journal = _eng_dir(session) / "events.jsonl"
            if not journal.is_file():
                return "(no errors recorded)"
            recs: list[str] = []
            for line in journal.read_text(errors="replace").splitlines():
                with contextlib.suppress(Exception):
                    record = json.loads(line)
                    if record.get("kind") == "assistant.message" and str(record.get("phase") or "") == "error":
                        recs.append(str(record.get("content") or ""))
            return "\n".join(recs[-10:]) or "(no errors recorded)"
        if verb == "doctor":
            d = _chat_doctor()
            return d.get("summary") or json.dumps(d)[:200]
        if verb == "spawn":
            sp = rest.split(None, 1)
            title = sp[0] if sp else "dev swarm"
            target = sp[1] if len(sp) > 1 else "general"
            body = {"title": title, "mission": title, "spawn": True, "kind": "engagement", "target": target}
            created = (sessions_create(body) or {}).get("session") or {}
            return f"spawned: {created.get('id')} — title {created.get('title')}"
        if verb == "notify":
            _emit("_default", {"type": "notice", "text": rest})
            return "notice emitted"
        if verb == "config":
            from suijin.modules.platform.lib.config_loader import _write_config, load_config

            kp = rest.strip().split(None, 1)
            key = kp[0] if kp else ""
            cfg = load_config() or {}
            if not key:
                return "\n".join(f"{k} = {json.dumps(v)[:80]}" for k, v in sorted(cfg.items()) if isinstance(v, (str, int, float, bool)))
            if len(kp) == 1:
                return f"{key} = {json.dumps(cfg.get(key))}"
            raw = kp[1].strip()
            try:
                value = json.loads(raw)
            except Exception:
                value = raw
            cfg[key] = value
            ok = _write_config(cfg)
            return f"{key} = {json.dumps(value)} ({'written' if ok else 'WRITE FAILED'})"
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
                    exec(code, {"api": _sys.modules[__name__], "json": json, "time": time})
                except Exception as e:
                    print(f"{type(e).__name__}: {e}")
            return buf.getvalue().strip("\n") or "(no output)"
        return f"unknown command '{verb}' \u2014 try help"
    except Exception as e:  # noqa: BLE001 — the console reports, never crashes
        return f"{type(e).__name__}: {str(e)[:200]}"


def record_error_note(session: str, text: str) -> None:
    """A VISIBLE failure (field 2026-12-08): errors land in the journal AND the ring
    so the console renders them — a turn that dies never dies quietly."""
    log = _chat_log(session)
    write = _chat_recorder(session, log)
    write("assistant.message", content=str(text or "")[:400], phase="error")
    _emit(session, {"type": "error", "message": str(text or "")[:400]})


def _chat_forget(session: str) -> None:
    """Delete: stop a running turn at the end of its current step and drop its chat state."""
    with _chat_lock:
        cancel = _chat_cancel.get(session)
        if cancel is not None:
            cancel.set()
        _chat_cancel.pop(session, None)
        _chat_queue.pop(session, None)
        _chat_streamed.pop(session, None)
        # Not "running" from this moment: its turn winds down in silence, and a chat made again
        # under this name must not queue its first message behind a deleted one.
        _chat_running.discard(session)


@router.get("/api/console/sessions/{session_id}/events")
def session_events(session_id: str, after: int = 0):
    _prime_ring(session_id)
    # pull the NEW tail into the ring first (incremental file read) — minus the records a chat
    # turn already rang live
    already_rang = _chat_streamed.get(session_id)
    fresh_records = [r for r in _new_event_records(session_id) if not (already_rang and r.get("seq") in already_rang)]
    if fresh_records:
        with _ring_lock:
            for payload in _shape_events(session_id, fresh_records):
                n = _seqs.get(session_id, 0) + 1
                _seqs[session_id] = n
                payload["sequence"] = n
                _ring_append(session_id, payload)
    with _ring_lock:
        cursor = _seqs.get(session_id, 0)
        ring = list(_rings.get(session_id) or [])
    fresh = [e for e in ring if e["sequence"] > after]
    return {"events": fresh, "cursor": max(cursor, after), "gap": False}


@router.post("/api/console/sessions/{session_id}/messages")
def session_message(session_id: str, body: dict = Body(default={})):
    text = str(body.get("text") or "").strip()
    # A CHAT session answers with a conversation turn; everything below is the engagement path.
    if (text or body.get("attachments")) and _session_kind(_session_engagement_meta(session_id)) == "chat":
        # NEVER TRUST THE CLIENT (operator ask 2026-12-13): the attachments are checked here,
        # once, and a rejected batch comes back as a 400 with a sentence the chat can show.
        # A missing or malformed field is no attachments at all, exactly as before.
        from suijin.server.web.chat_operator import AttachmentError, validate_attachments

        try:
            attachments = validate_attachments(body.get("attachments"))
        except AttachmentError as error:
            raise HTTPException(status_code=400, detail=f"attachments refused: {error}") from error
        return _chat_message(session_id, text, attachments)
    # PHANTOM GUARD (field 2026-12-06): a message to a slug with no session at all used to
    # fall into the lazy-spawn branch below — the slug string became the mission, EventLog's
    # mkdir conjured the folder, and a real agent hunted a typo'd or stale id. A lazily
    # spawnable session ALWAYS has engagement.json from its create; anything else is a 404.
    if text and not _session_engagement_meta(session_id) and not _live_agents(session_id):
        raise HTTPException(status_code=404, detail=f"unknown session '{session_id}'")
    # LAZY SPAWN (pairs with the create-time spawn gate): a message into a
    # swarm that never spawned starts its hunt. The swarm title is the
    # standing mission; this message steers on top of it.
    if text and not _live_agents(session_id) and session_id not in _inflight_hunts \
            and session_id not in _deleted_sessions and not body.get("steerOnly"):
        s = _desk_session(session_id)
        meta = _session_engagement_meta(session_id)
        if str(meta.get("mode") or "").lower() == "pentest" and not meta.get("files"):
            _emit(session_id, {"type": "error", "message": "Pentest requires an uploaded text scope document in the inbox."})
            return {"session": s}
        mission = str(meta.get("description") or meta.get("name") or "").strip() or session_id  # the whole text, not the short title
        _remember(_inflight_hunts, session_id)
        with contextlib.suppress(Exception):
            (d := _eng_dir(session_id) / "reports").mkdir(parents=True, exist_ok=True)

        def _lazy_hunt():
            try:
                from suijin.server.swarm.lifecycle import run_swarm_hunt

                # ONE AGENT — see the spawn-gate comment in sessions_create
                stored = _qualified_model(str(_session_engagement_meta(session_id).get("model") or ""))
                _meta = _session_engagement_meta(session_id)
                run_swarm_hunt(
                    _mission_with_settings(session_id), host_n=1, boxed_n=0, swarm=session_id, model=stored,
                    mode=str(_meta.get("mode") or ""),
                    permissions=str(_meta.get("permissions") or ""),
                    agent_kind="engagement")
                _spawn_recorder(session_id)
                time.sleep(3)  # first-heartbeat grace: the gate must see live agents
            except Exception as e:  # noqa: BLE001 — the failure is an event, not silence
                _emit(session_id, {"type": "error", "message": f"the hunt could not start: {type(e).__name__}: {str(e)[:160]}"})
            finally:
                # Same release discipline as the create path (field 2026-11-17 never-recycled
                # marker; field 2026-12-06 timer-outlived-the-naming-call double spawn).
                with contextlib.suppress(Exception):
                    _inflight_hunts.discard(session_id)
        _record_mission(session_id, mission)  # first, before any agent writes
        threading.Thread(target=_lazy_hunt, daemon=True, name=f"lazyspawn-{session_id}").start()
        # no notice: the ENGAGEMENT STARTED card is the announcement — notice + card
        # printed the same words twice (beta test 2026-11-30)
    if text:
        # A paused session — or the one agent a message is addressed to (the agents panel's
        # composer) — resumes on the operator's message. That agent alone is told; the rest of
        # the swarm is left alone.
        agent_id = str(body.get("workerId") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,159}", agent_id):
            agent_id = ""  # nothing, or not an id: the message goes to the swarm
        with contextlib.suppress(Exception):
            db = sqlite3.connect(str(_swarm_db()), timeout=5)
            if agent_id:
                paused = db.execute(
                    "SELECT COUNT(*) FROM agents WHERE id = ? AND status = 'paused'", (agent_id,)
                ).fetchone()[0]
                if paused:
                    db.execute("UPDATE agents SET status = 'active' WHERE id = ?", (agent_id,))
                    db.commit()
                    _publish("/cmd/resume", {"swarm": session_id, "agent": agent_id})
            else:
                paused = db.execute(
                    "SELECT COUNT(*) FROM agents WHERE swarm = ? AND status = 'paused'", (session_id,)
                ).fetchone()[0]
                if paused:
                    db.execute("UPDATE agents SET status = 'active' WHERE swarm = ? AND status = 'paused'", (session_id,))
                    db.commit()
                    _publish("/cmd/resume", {"swarm": session_id})
            db.close()
        if agent_id:
            # once: the agent listens on both topics and would read a second copy twice
            _publish(f"/agent/{agent_id}/steer", {"swarm": session_id, "message": text[:500]})
        else:
            _publish("/cmd/steer", {"message": text[:500], "swarm": session_id})
        with contextlib.suppress(Exception):
            from suijin.server.agent.lib.mesh import mesh_dir

            d = mesh_dir()
            d.mkdir(parents=True, exist_ok=True)
            with (d / "gc.log").open("a") as f:
                f.write(f"{time.strftime('%m-%d %H:%M:%S')}|{os.getpid()}|operator|{text[:400]}\n")
        # EVERY PROMPT IS A BUBBLE (operator 2026-12-06: follow-ups rendered as "normal AI
        # app stuff" — steering only rang a 500-char in-memory event and never journaled,
        # so the bubble vanished on the next snapshot rebuild/reload). The prompt is now a
        # real user.message record: same bubble as the first prompt, survives resyncs.
        # NOT on a spawn message: the lazy-spawn path just journaled it as the mission
        # (_record_mission) — journaling here would double the first prompt.
        if session_id not in _inflight_hunts:
            with contextlib.suppress(Exception):
                from suijin.server.agent.lib.event_log import EventLog

                # append(kind, **fields) — the dict-as-kind form raised TypeError inside the
                # suppress and the prompt never journaled (the bubble vanished on rebuild).
                EventLog(_eng_dir(session_id) / "events.jsonl").append(
                    "user.message", content=text[:8000], author="operator"
                )
    return {"session": _desk_session(session_id)}


@router.patch("/api/console/sessions/{session_id}/configuration")
def session_config(session_id: str, body: dict = Body(default={})):
    # THE COMPOSER'S MODEL IS THE RUN'S BRAIN (2026-11-29: a run ignored the
    # operator's pick and used tier defaults — wrong model, seen live). Stored on
    # the session meta; the launchers read it.
    model = str(body.get("model") or "").strip()
    if model:
        with contextlib.suppress(Exception):
            meta = _session_engagement_meta(session_id)
            (_eng_dir(session_id) / "engagement.json").write_text(
                json.dumps({**meta, "model": model}, indent=2)
            )
            _runtime_cache.update(value=None, at=0.0)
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
            with contextlib.suppress(Exception):
                cfg = load_config_safe()
                target_provider = provider or str(cfg.get("provider") or "")
                target_model = picked_model or str(cfg.get("model_1") or _active_model_id(cfg))
                from suijin.server.providers.lib.model_meta import supported_effort_levels

                allowed = supported_effort_levels(target_provider, target_model, cfg)
                if allowed and effort not in allowed:
                    return JSONResponse(
                        {"error": f"{target_model} accepts {', '.join(allowed)} — not {effort}."},
                        status_code=400,
                    )
        if provider or picked_model or effort:
            with contextlib.suppress(Exception):
                meta = _session_engagement_meta(session_id)
                previous = meta.get("runtime_pick") if isinstance(meta.get("runtime_pick"), dict) else {}
                previous_model = str(previous.get("model") or "")
                previous_provider = str(previous.get("providerId") or "")
                # THE CARRIED EFFORT FOLLOWS THE MODEL (tester bug 2026-12-13): switching
                # models revalidates what the previous model allowed — a level the new
                # model refuses resets to its default instead of persisting an invalid pair.
                carried = effort or str(previous.get("effort") or "")
                target_provider = provider or previous_provider
                target_model = picked_model or previous_model
                effort = _effort_for_model(target_provider, target_model, carried, load_config_safe())
                meta["runtime_pick"] = {
                    "providerId": provider or previous_provider,
                    "model": picked_model or previous_model,
                    "effort": effort,
                }
                (_eng_dir(session_id) / "engagement.json").write_text(json.dumps(meta, indent=2))
    return {"session": _desk_session(session_id)}


@router.post("/api/console/sessions/{session_id}/configuration")
def session_config_post(session_id: str, body: dict = Body(default={})):
    return session_config(session_id, body)


@router.post("/api/console/sessions/{session_id}/workers/stop")
def workers_stop_all(session_id: str):
    """PAUSE every sub-agent of this swarm (the agents panel's stop).
    Stop is a pause now — agents hold between turns and resume on /resume."""
    _publish("/cmd/pause", {"swarm": session_id})
    workers = _worker_list(session_id)
    for w in workers:
        _publish("/cmd/pause", {"agent": w["id"]})
        # stream the pause INTO the transcript so the panel updates live
        _emit(session_id, {"type": "worker", "worker": {**w, "status": "parked"}})
    with contextlib.suppress(Exception):
        db = sqlite3.connect(str(_swarm_db()), timeout=5)
        db.execute("UPDATE agents SET status = 'paused' WHERE swarm = ?", (session_id,))
        db.commit()
        db.close()
    _emit(session_id, {"type": "notice", "text": "pause requested for all sub-agents"})
    return {"session": _desk_session(session_id)}


@router.get("/api/console/sessions/{session_id}/export")
def session_export(session_id: str):
    return {"ok": True, "session": session_id}


@router.post("/api/console/sessions/{session_id}/connection/reload")
def session_connection_reload(session_id: str):
    return {"ok": True}


@router.post("/api/console/sessions/{session_id}/queue")
def session_queue_add(session_id: str, body: dict = Body(default={})):
    return {"session": _desk_session(session_id)}


@router.delete("/api/console/sessions/{session_id}/queue")
@router.delete("/api/console/sessions/{session_id}/queue/{queue_id}")
def session_queue_remove(session_id: str, queue_id: str = ""):
    return {"ok": True}


@router.post("/api/console/saved/{session_id}/resume")
def saved_resume(session_id: str, body: dict = Body(default={})):
    return {"session": _desk_session(session_id)}


@router.get("/api/console/saved/{session_id}")
def saved_one(session_id: str):
    return {"session": {**_desk_session(session_id), "archived": False}}


@router.delete("/api/console/saved/{session_id}")
def saved_delete(session_id: str):
    """The sidebar trash hits this path for saved rows — same delete as
    live: hard-stop agents, remove rows, drop the chat."""
    return session_close(session_id)


def _mirror_swarm_status(session_id: str, status: str, only_paused: bool = False) -> str:
    """Mirror a pause/resume/stop into the agents roster. Returns "" or the reason it failed.

    The roster row is what the console reads back, so a failed mirror used to leave the
    page showing the old state while the notice claimed the action happened. The bus
    command still goes out either way; the failure rides the notice."""
    try:
        db = sqlite3.connect(str(_swarm_db()), timeout=5)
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


@router.post("/api/console/sessions/{session_id}/{action}")
def session_action(session_id: str, action: str, body: dict = Body(default={})):
    if action not in SESSION_ACTIONS:
        # Until 2026-11-28 an unknown action fell through every branch and answered 200 with the
        # unchanged session — a control that silently did nothing looked like success.
        raise HTTPException(status_code=400, detail=f"unknown session action '{action}' — one of: {', '.join(SESSION_ACTIONS)}")
    if action in ("cancel", "pause", "stop"):
        # STOP = PAUSE (2026-11-23 operator ruling): the agents hold between
        # turns and keep their process/context. Delete is the destructive one.
        if _session_kind(_session_engagement_meta(session_id)) == "chat":
            # A chat has no agents: Stop ends the turn at the close of its current step (a model
            # call in flight finishes first); the next message starts a new turn.
            with _chat_lock:
                cancel = _chat_cancel.get(session_id)
            if cancel is not None:
                cancel.set()
            _emit(session_id, {"type": "notice", "text": "stopped — send a message to continue"})
            return {"session": _desk_session(session_id)}
        _publish("/cmd/pause", {"swarm": session_id})
        mirror_error = _mirror_swarm_status(session_id, "paused")
        _emit(
            session_id,
            {
                "type": "notice",
                "text": "paused — send a message or Resume to continue"
                + (f" (roster not updated: {mirror_error})" if mirror_error else ""),
            },
        )
    elif action == "force-stop":
        _publish("/cmd/stop", {"swarm": session_id})
        with contextlib.suppress(Exception):
            _inflight_hunts.discard(session_id)
        mirror_error = _mirror_swarm_status(session_id, "stopped")
        _emit(session_id, {"type": "notice", "text": "force-stopped" + (f" (roster not updated: {mirror_error})" if mirror_error else "")})
    elif action in ("resume", "clear"):
        _publish("/cmd/resume", {"swarm": session_id})
        mirror_error = _mirror_swarm_status(session_id, "active", only_paused=True)
        _emit(session_id, {"type": "notice", "text": "resumed" + (f" (roster not updated: {mirror_error})" if mirror_error else "")})
    elif action == "delete":
        # the sidebar trash lands here — same as pressing delete
        return session_close(session_id)
    return {"session": _desk_session(session_id)}


@router.post("/api/console/sessions/{session_id}/decisions/{decision_id}")
def session_decision(session_id: str, decision_id: str, body: dict = Body(default={})):
    return {"session": _desk_session(session_id)}


def _bus_addr_direct():
    with contextlib.suppress(Exception):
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
    eng = _eng_dir(session_id)
    if not eng.is_dir():
        return
    if (eng / "engagement.json").is_file():
        return  # its metadata is there: the engagement is alive (the same title may have been made again)
    evidence = False
    db_path = _swarm_db()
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


@router.delete("/api/console/sessions/{session_id}")
def session_close(session_id: str, _via_swarm_delete: bool = False):
    """Delete the chat: send the backend PAUSE then DELETE commands, then
    hard-stop any agent that ignored them, and remove the swarm's rows.

    DELETION GUARD (operator 2026-12-07: agents delete like engagements, but a
    swarm and its leader do NOT): a bare swarm id or leader-<id> is refused on
    the route — they leave through ops swarm delete only, which calls this
    internally with _via_swarm_delete=True. Workers (agent-NNNN-*) delete here."""
    if not _via_swarm_delete and re.match(r"^(?:leader-)?swarm-\d{4}-(?:\d{2}-){2}\d{6}$", session_id or ""):
        return JSONResponse(
            {"error": "that id is a swarm or its leader — delete it from the swarm's This Swarm page (or its Spawn row), not here"},
            status_code=409,
        )
    _publish("/cmd/pause", {"swarm": session_id})
    _publish("/cmd/delete", {"swarm": session_id})
    _chat_forget(session_id)
    for a in _live_agents(session_id, include_stopped=True):
        with contextlib.suppress(Exception):
            from suijin.server.mesh.bus import BusClient

            addr = _bus_addr_direct()
            if addr:
                bc = BusClient()
                if bc.connect(addr[0], addr[1], "console-kill"):
                    bc.publish(f"/agent/{a['id']}/kill", {})
                    bc.close()
    _publish("/cmd/stop", {"swarm": session_id})
    with contextlib.suppress(Exception):
        db = sqlite3.connect(str(_swarm_db()), timeout=5)
        # Kill the agents by pid BEFORE touching rows — a heartbeat re-inserts a deleted row.
        # The pid column is optional in old stores: the bare SELECT used to raise there, the
        # suppress ate it, and every kill silently did nothing while the rows were deleted
        # anyway — the live process then re-inserted itself on its next heartbeat and the
        # "deleted" session resurrected as a ghost. Pids live in the lifecycle's
        # per-identity files (the roster has no pid column — field 2026-12-07); the
        # earlier schema-guard silently never killed on a real install.
        with contextlib.suppress(Exception):
            from suijin.server.swarm.lifecycle import kill_agent as _kill_agent

            for row in db.execute("SELECT id FROM agents WHERE swarm = ?", (session_id,)).fetchall():
                with contextlib.suppress(Exception):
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
    with contextlib.suppress(Exception):
        _kill_recorder(session_id)
    (_eng_dir(session_id) / "engagement.json").unlink(missing_ok=True)
    # …and take the folder with it when nothing of value references the chat.
    # RULE 2 (devconsole-bugs, 2026-12-14): the prune is the part that actually
    # removes the chat from disk — swallowing its failure here made delete claim
    # success while the chat stayed listed and on disk. The cleanup continues
    # either way; the failure travels to the caller and is REPORTED.
    prune_error = ""
    try:
        _prune_engagement(session_id)
    except Exception as prune_exc:  # noqa: BLE001 — reported, never silently eaten
        prune_error = f"{type(prune_exc).__name__}: {str(prune_exc)[:160]}"
    # An agent that was inside a model call when Delete landed can still write as it exits. Prune
    # again once it has gone (2026-11-28: a deleted engagement came back as a ghost on the
    # Engagements page). The prune itself leaves any live engagement alone.
    for delay in REPRUNE_DELAYS_S:

        def _prune_later(delay: float = delay, session: str = session_id) -> None:
            def _prune() -> None:
                with contextlib.suppress(Exception):
                    _prune_engagement(session)

            timer = threading.Timer(delay, _prune)
            timer.daemon = True
            timer.start()

        _prune_later()
    with _ring_lock:
        _rings.pop(session_id, None)
        _seqs.pop(session_id, None)
    _remember(_deleted_sessions, session_id)
    _remember(_deleted_at, session_id)
    _rebuild_engagement_index(session_id)
    if prune_error:
        return JSONResponse(
            {"error": f"deleted from the list, but the disk folder could not be removed: {prune_error}"},
            status_code=500,
        )
    return {"ok": True}


@router.post("/api/console/sessions/{session_id}/workers/{worker_id}/stop")
def worker_stop(session_id: str, worker_id: str):
    """Pause one sub-agent. Stop is a pause now; Delete removes it."""
    _publish("/cmd/pause", {"agent": worker_id})
    with contextlib.suppress(Exception):
        db = sqlite3.connect(str(_swarm_db()), timeout=5)
        db.execute("UPDATE agents SET status = 'paused' WHERE id = ?", (worker_id,))
        db.commit()
        db.close()
    return {"ok": True}


# ── providers / models ───────────────────────────────────────────


def _zai_configured() -> bool:
    if os.environ.get("ZAI_API_KEY"):
        return True
    # the runtime .env lives in the CONFIG dir (~/.suijin/config/.env —
    # what load_env() reads); the package-dir .env is the fallback
    for candidate in (_env_write_path(),
                      Path(__file__).resolve().parents[3] / ".env",
                      Path(__file__).resolve().parents[2] / ".env"):
        with contextlib.suppress(Exception):
            if "ZAI_API_KEY=" in candidate.read_text():
                return True
    return False


def _provider_diagnostics(configured: bool, verified: bool | None = None,
                          status: int | None = None, error: str | None = None) -> dict:
    """Honest per-provider diagnostics. A saved key is NOT "verified" — it's
    "key saved · untested" until a real ping succeeds. verified=None means
    we haven't pinged (the default); verified True/False is a live result."""
    if not configured:
        return {"valid": False, "reason": None, "message": "not connected"}
    if verified is True:
        return {"valid": True, "reason": "verified", "message": "verified"}
    if verified is False:
        msg = f"failing ({status})" if status else "failing"
        if error:
            msg = f"{msg}: {error[:160]}"
        return {"valid": False, "reason": "failing", "message": msg}
    # A saved key reads "saved" — not an alarm category (operator 2026-12-07:
    # drop the untested surface). Verify-all still pings for real.
    return {"valid": False, "reason": "saved", "message": "key saved"}


# Last real verify result per provider (Check again / Verify all). WITHOUT this
# the ping result was thrown away and every doctor/providers call recomputed
# "untested" — clicking Check again could never change anything. TTL 5 min.
_verify_results: dict[str, dict] = {}
_VERIFY_TTL_S = 300.0


def _store_verify_result(key: str, result: dict) -> None:
    import time as _t

    _verify_results[str(key)] = {"ok": bool(result.get("ok")),
                                 "status": result.get("status"),
                                 "error": str(result.get("error") or "")[:200],
                                 "at": _t.time()}


def _cached_diagnostics(provider_id: str, configured: bool) -> dict:
    """Diagnostics overlaying the last persisted verify result (if fresh)."""
    import time as _t

    entry = _verify_results.get(provider_id)
    if entry and _t.time() - entry.get("at", 0) < _VERIFY_TTL_S:
        return _provider_diagnostics(configured, verified=entry["ok"],
                                     status=entry.get("status"), error=entry.get("error"))
    return _provider_diagnostics(configured)


def _provider_verify_state(provider_id: str) -> dict | None:
    import time as _t

    entry = _verify_results.get(provider_id)
    if entry and _t.time() - entry.get("at", 0) < _VERIFY_TTL_S:
        return entry
    return None


@router.get("/api/console/providers")
def providers():
    """Every provider in the registry with its real state: which ones have a key, which one is
    active, and — from the last real verify — which was tested. Nothing hardcoded: until
    2026-11-28 this listed Z.ai and four "unconfigured" names while the active provider (another
    one) was not on the page at all."""
    cfg = _cfg()
    runtime = _runtime() or {}
    active_id = str(runtime.get("providerId") or "")
    provs = []
    for entry in provider_catalog()["providers"]:
        key, label = str(entry["key"]), str(entry["label"])
        display = "z-ai" if key == "zai" else key  # the id the console has always used for Z.ai
        configured = bool(entry.get("configured"))
        provs.append(
            {
                "id": display,
                "key": key,
                "label": label,
                "methods": ["api-key"],
                "configured": configured,
                "source": "env" if configured else None,
                "connectionIdentity": f"suijin-{display}" if configured else None,
                "active": key == active_id or display == active_id,
                "diagnostics": _cached_diagnostics(display, configured),
                "accounts": (
                    [{"accountId": "suijin", "kind": "api-key", "active": True, "label": "api key", "status": "active"}]
                    if configured
                    else []
                ),
                "auth": {
                    "phase": "connected" if configured else "unconfigured",
                    "message": "connected" if configured else f"no key saved for {label}",
                    "lines": [],
                    "verificationUrl": None,
                    "userCode": None,
                    "available": True,
                },
                "configuration": {"model": entry.get("defaultModel") or cfg.get(f"{key}_model") or ""},
            }
        )
    provs.sort(key=lambda p: (not p["active"], not p["configured"], p["label"]))
    return {
        "providers": provs,
        "active": active_id,
        "preference": {
            "providerId": active_id,
            "model": runtime.get("model"),
            "connectionIdentity": f"suijin-{active_id}",
        }
        if active_id
        else None,
    }


@router.get("/api/console/models")
def models():
    cfg = _cfg()
    primary = _active_model_id(cfg)
    # THE ROWS SPEAK FOR THE CONFIGURED PROVIDER (beta 2026-12-13, the stray triangle):
    # a literal "z-ai" here labeled a deepseek-configured instance's rows with another
    # provider's key, and the composer's key hint read the model as not connected. This
    # catalog is still the small placeholder list — wiring it to the full models.dev
    # catalog is the Leader's call — but its attribution must not lie.
    provider = str(cfg.get("provider") or "zai")
    routing = cfg.get("model_routing") or {}
    cat = [
        {"id": primary, "provider": provider, "price": "coding plan", "contextWindowTokens": 200000, "source": "account"},
        {"id": "glm-4.7-air", "provider": provider, "price": "coding plan", "contextWindowTokens": 128000, "source": "account"},
        {"id": "glm-4.6", "provider": provider, "price": "coding plan", "contextWindowTokens": 200000, "source": "public-catalog"},
    ]
    return {"models": cat, "providerId": provider, "diagnostics": [],
            "roles": [routing.get("planner") or "planner", routing.get("worker") or primary]}


# ── settings (real config keys — the pills flip real behavior) ───

_SETTING_DEFS = [
    {"key": "swarm_autopilot", "label": "Autopilot", "description": "Coordinator requeues and summons on its own.", "kind": "boolean", "default": True, "group": "swarm"},
    {"key": "swarm_turn_cap", "label": "Turn cap", "description": "Per-agent turn budget. 0 = unlimited.", "kind": "enum", "default": "0", "choices": ["0", "25", "50", "100"], "group": "swarm"},
    {"key": "complexity", "label": "Complexity", "description": "Gates advanced swarm verbs.", "kind": "enum", "default": "basic", "choices": ["basic", "advanced"], "group": "swarm"},
    {"key": "sandbox_pool_size", "label": "Warm pool", "description": "Idle boxes kept ready.", "kind": "enum", "default": "0", "choices": ["0", "2", "4", "8"], "group": "sandbox"},
    {"key": "transport_scope_guard", "label": "Scope guard", "description": "Drop requests outside engagement scope at the transport layer.", "kind": "boolean", "default": True, "group": "transport"},
    {"key": "transport_method_guard", "label": "Method guard", "description": "Restrict unsafe methods at the transport layer.", "kind": "boolean", "default": True, "group": "transport"},
    {"key": "transport_rate_limit", "label": "Rate limit", "description": "Requests/second ceiling.", "kind": "enum", "default": "off", "choices": ["off", "10", "50", "200"], "group": "transport"},
    {"key": "ledger_retest_days", "label": "Retest window", "description": "Stale verdicts invite retesting after this many days.", "kind": "enum", "default": "90", "choices": ["30", "90", "180"], "group": "ledger"},
    {"key": "routing_worker_model", "label": "Worker model", "description": "Volume model for engagements.", "kind": "enum", "default": "", "choices": [], "group": "models"},
    {"key": "model_1", "label": "M1 · Leader model", "description": "REQUIRED for structured mode — the strongest brain.", "kind": "enum", "default": "", "choices": [], "group": "models"},
    {"key": "model_1_effort", "label": "M1 effort", "description": "Only the levels that model accepts (xhigh/max/high/medium/low differ per model).", "kind": "enum", "default": "", "choices": [], "group": "models"},
    {"key": "model_2", "label": "M2 · Supervisor model", "description": "Defaults to M1 when unset.", "kind": "enum", "default": "", "choices": [], "group": "models"},
    {"key": "model_2_effort", "label": "M2 effort", "description": "Options come from the M2 model's own list.", "kind": "enum", "default": "", "choices": [], "group": "models"},
    {"key": "model_3", "label": "M3 · Worker model", "description": "Defaults to M2 when unset. Cascade m3→m2→m1.", "kind": "enum", "default": "", "choices": [], "group": "models"},
    {"key": "model_3_effort", "label": "M3 effort", "description": "Options come from the M3 model's own list.", "kind": "enum", "default": "", "choices": [], "group": "models"},
    {"key": "memory_preflight_guard", "label": "Memory guard", "description": "Refuse spawn plans exceeding the RAM budget.", "kind": "boolean", "default": True, "group": "swarm"},
]


@router.post("/api/console/connections")
def _env_write_path():
    """The .env the key writers must touch: config_loader.ENV_PATH (SUIJIN_ENV-aware) —
    the same file env_key() reads. Writers never build their own path (Beta retest5)."""
    from suijin.modules.platform.lib.config_loader import ENV_PATH

    return Path(ENV_PATH)


def _custom_provider_name(raw: str) -> str:
    """A provider name as an id: [a-z0-9_-], the sanitization the custom
    card promises. "custom" is the card's placeholder, not a name; anything
    that sanitizes to nothing or to "custom" is unnamed."""
    name = re.sub(r"[^a-z0-9_-]+", "-", str(raw or "").strip().lower()).strip("-")
    return "" if name == "custom" else name[:64]


def _save_custom_provider_entry(name: str, entry: dict) -> None:
    """Merge one entry into config['custom_providers'] (replacing the entry
    with the same name) and write config.json. The list is what
    resolve_dynamic_provider reads at call time, so a connect is live."""
    import json as _jx

    from suijin.modules.platform.lib.config_loader import CONFIG_PATH

    cfg = load_config_safe()
    entries = [e for e in (cfg.get("custom_providers") or []) if str(e.get("name", "")).strip() != name]
    entries.append({"name": name, **{k: v for k, v in entry.items() if str(v).strip()}})
    cfg["custom_providers"] = entries
    CONFIG_PATH.write_text(_jx.dumps(cfg, indent=2))


def connections_post(body: dict = Body(default={})):
    """Connect/clear a provider key. Keys live in the workspace .env —
    never in config.json, never in the db, never echoed back."""
    provider = str(body.get("providerId") or "")
    action = str(body.get("action") or "")
    env_names = {"z-ai": "ZAI_API_KEY", "zai": "ZAI_API_KEY",
                 "anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY",
                 "google": "GEMINI_API_KEY", "openrouter": "OPENROUTER_API_KEY",
                 "deepseek": "DEEPSEEK_API_KEY"}
    env_name = env_names.get(provider)
    if not env_name:
        # resolve from the registry — all 51 providers connect here
        with contextlib.suppress(Exception):
            from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

            spec = PROVIDER_REGISTRY.get(provider)
            if spec and spec.key_envs:
                env_name = spec.key_envs[0]
    if not env_name:
        # A DYNAMIC PROVIDER (operator 2026-12-15: the custom card answered
        # "unknown provider 'custom'"): a named provider the registry does not
        # list gets its key env derived from the name (<NAME>_API_KEY) and its
        # entry stored in custom_providers. "custom" alone is only the UI's
        # placeholder id for the card, never a provider.
        from suijin.server.providers.lib.registry import dynamic_provider_env_name

        name = _custom_provider_name(provider)
        if not name:
            return JSONResponse({"error": "name the provider first"}, status_code=400)
        provider, env_name = name, dynamic_provider_env_name(name)
    env_path = _env_write_path()
    lines = []
    with contextlib.suppress(OSError):
        lines = env_path.read_text().splitlines()
    kept = [ln for ln in lines if not ln.startswith(f"{env_name}=")]
    if action == "connect" and str(body.get("apiKey") or "").strip():
        kept.append(f"{env_name}={str(body['apiKey']).strip()}")
        # BASE URL OVERRIDE + EXTRA FIELDS (Models page): <PROV>_BASE_URL
        # env override + per-provider extras in config provider_extras.
        base_url = str(body.get("baseUrl") or "").strip()
        kept = [ln for ln in kept if not ln.startswith(f"{env_name}_BASE_URL=")]
        if base_url:
            kept.append(f"{env_name}_BASE_URL={base_url}")
        extras = body.get("extras") or {}
        if isinstance(extras, dict) and extras:
            with contextlib.suppress(Exception):
                cfgx = load_config_safe()
                px = dict(cfgx.get("provider_extras") or {})
                px[provider] = {k: str(v)[:200] for k, v in extras.items() if str(v).strip()}
                cfgx["provider_extras"] = px
                import json as _jx

                from suijin.modules.platform.lib.config_loader import CONFIG_PATH

                CONFIG_PATH.write_text(_jx.dumps(cfgx, indent=2))
        # A provider the REGISTRY does not list keeps its own entry: name,
        # base URL, api style and model, so models listing, effort metadata
        # and the wire call all resolve it later (resolve_dynamic_provider).
        with contextlib.suppress(Exception):
            from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

            if provider not in PROVIDER_REGISTRY:
                _save_custom_provider_entry(provider, {
                    "base_url": base_url,
                    "api_style": str(body.get("apiStyle") or ""),
                    "model": str(body.get("model") or ""),
                    "label": str(body.get("label") or ""),
                })
        message = f"{provider} connected."
    elif action in ("clear", "disconnect"):
        message = f"{provider} credential removed."
    else:
        return JSONResponse({"error": "nothing to do"}, status_code=400)
    with contextlib.suppress(OSError):
        env_path.parent.mkdir(parents=True, exist_ok=True)
        env_path.write_text("\n".join(kept) + "\n")
    result = providers()
    return {**result, "message": message}


@router.post("/api/control/stop-daemon")
def stop_daemon():
    """The dashboard's Stop engine — stop every agent for real.

    KILL BEFORE THE ROWS GO (field 2026-12-07, same lesson as ops_swarm_delete): this
    used to publish /cmd/stop fire-and-forget, flip the table to 'stopped', and answer
    {"ok": true, "stopped": true} without touching a single process. The processes are
    named in the roster while it still exists — read them, SIGTERM each, then update."""
    _publish("/cmd/stop", {})
    killed = 0
    with contextlib.suppress(Exception):
        db = sqlite3.connect(str(_swarm_db()), timeout=5)
        try:
            # pids live in the lifecycle's per-identity files — the roster has no pid column
            from suijin.server.swarm.lifecycle import kill_agent as _kill_agent

            identities = [r[0] for r in db.execute("SELECT id FROM agents WHERE status != 'dead'").fetchall()]
            for identity in identities:
                if _kill_agent(str(identity), 15):
                    killed += 1
            db.execute("UPDATE agents SET status = 'stopped' WHERE status != 'dead'")
            db.commit()
        finally:
            db.close()
    return {"ok": True, "stopped": True, "signalled": killed}


@router.post("/api/control/start-daemon")
def start_daemon(body: dict = Body(default={})):
    """The dashboard's Start engine — bring the coordinator up from this tree.

    Shared with the hunt's cold start and `swarm init`, so all three start the coordinator the
    same way: this interpreter's code, logging inside the runtime root, and reported as started
    only once it actually answers.
    """
    from suijin.server.swarm.lifecycle import start_coordinator

    started = bool(_bus()) or start_coordinator()
    return {"ok": True, "pid": None, "label": "suijin coordinator", "started": started}


@router.post("/api/control/recover-stale-workers")
def recover_stale():
    return {"ok": True, "recovered": 0}


@router.post("/api/control/prune-stopped-workers")
def prune_stopped():
    deleted = 0
    with contextlib.suppress(Exception):
        db = sqlite3.connect(str(_swarm_db()), timeout=5)
        cur = db.execute("DELETE FROM agents WHERE status = 'stopped' OR last_heartbeat < ?", (time.time() - 300,))
        deleted = max(0, cur.rowcount or 0)  # it always reported 0, right after deleting
        db.commit()
        db.close()
    return {"ok": True, "deleted": deleted}


@router.get("/api/console/settings")
def settings_get():
    cfg = _cfg()
    defs, values, sources = [], {}, {}
    model_keys = {"routing_worker_model", "model_1", "model_2", "model_3"}
    model_choices: list[str] = []
    with contextlib.suppress(Exception):
        model_choices = [m["value"] for m in available_models()["models"]][:400]
    for d in _SETTING_DEFS:
        k = d["key"]
        cur = cfg.get(k, d["default"])
        cur = bool(cur) if d["kind"] == "boolean" else str(cur)
        choices = d.get("choices") or []
        if k in model_keys:
            choices = ([""] if k in ("model_2", "model_3") else []) + model_choices
            if cur and cur not in choices:
                choices = [cur] + choices
        defs.append({**d, "choices": choices, "operatorOnly": False})
        values[k] = cur
        sources[k] = "global"
    return {"settings": values, "sources": sources, "definitions": defs,
            "defaultWriteLayer": "global", "persisted": True}


@router.patch("/api/console/settings")
def settings_patch(body: dict = Body(default={})):
    key = str(body.get("key") or "")
    val = body.get("value")
    defs = {d["key"]: d for d in _SETTING_DEFS}
    if key not in defs:
        return JSONResponse({"error": f"unknown setting '{key}'"}, status_code=400)
    if defs[key]["kind"] == "boolean":
        val = bool(val)
    elif str(val) == "none" or str(val) == "0":
        val = 0 if key == "swarm_turn_cap" else ("" if key == "model_2" or key == "model_3" else val)
    if key in {"routing_worker_model", "model_1", "model_2", "model_3"} and str(val).strip():
        # THE 1211 GUARD (operator 2026-11-30: the settings stored a truncated
        # id — "zai:glm-5.3-fl" — and every agent answered Unknown Model): a
        # model setting must be an id some provider actually lists. The
        # qualifier's answer must round-trip to the same wire model, else the
        # value is corrupt and refused with words.
        candidate = str(val).strip()
        with contextlib.suppress(Exception):
            qualified = _qualified_model(candidate)
            wire = qualified.split(":", 1)[1] if ":" in qualified else qualified
            listed = any(
                str(m.get("value") or "") == qualified or str(m.get("value") or "").endswith(":" + wire) or str(m.get("label") or "") == wire
                for m in available_models()["models"]
            )
            if not listed:
                return JSONResponse(
                    {"error": f"'{candidate}' is not a model any provider lists — pick one from the model list"},
                    status_code=400,
                )
    _cfg_save({key: val})
    if key in {"routing_worker_model", "model_1", "model_2", "model_3", "model_1_effort"}:
        # THE HERO READS THIS CACHE (operator 2026-12-05: changed M1 in Settings, the hero did
        # not render it): a saved model invalidates it at once instead of after 30 seconds.
        _runtime_cache.update(value=None, at=0.0)
    return settings_get()


@router.post("/api/console/settings/reset")
def settings_reset(body: dict = Body(default={})):
    keys = body.get("keys") or []
    defs = {d["key"]: d for d in _SETTING_DEFS}
    restore = {k: defs[k]["default"] for k in keys if k in defs}
    _cfg_save(restore)
    return settings_get()


# ── plugins (the REAL module registry — suijin/modules/*) ────────

# Pack/tool id → icon source. Forms:
#   "domain.tld"      → favicon of that site (cached proxy)
#   "github/<user>"   → the GitHub org/user avatar via unavatar
#   "local:sui"       → the Suijin glyph (sui-native packs have no web brand)
# Everything the operator sees gets a real icon; nothing falls back to letters.
_TOOL_DOMAINS: dict[str, str] = {
    # networks / scanners
    "nmap": "nmap.org", "mcp_nmap": "nmap.org", "sqlmap": "sqlmap.org",
    "nikto": "sullo", "gobuster": "OJ", "feroxbuster": "ehsahil",
    "ffuf": "joohoi", "dirsearchp": "maurosoria", "rustscan": "RustScan",
    "masscan": "robertdavidgraham", "naabu": "projectdiscovery.io",
    "portscanx": "github.com", "portmap": "github.com", "whatweb": "urbanadventurer",
    "wafw00f": "EnableSecurity", "webprobe": "github.com", "crawl": "projectdiscovery.io",
    # projectdiscovery family
    "nuclei": "projectdiscovery.io", "mcp_nuclei": "projectdiscovery.io",
    "httpx": "projectdiscovery.io", "subfinder": "projectdiscovery.io",
    "katana": "projectdiscovery.io", "notify": "projectdiscovery.io",
    # exploitation / brute force
    "metasploit": "metasploit.com", "mcp_metasploit": "metasploit.com",
    "hashcat": "hashcat.net", "hashcatp": "hashcat.net", "hashcrack": "hashcat.net",
    "john": "openwall.com", "hydra": "vanhauser-thc", "trufflehog": "trufflesecurity.com",
    "pwdaudit": "github.com", "medusap": "local:sui",
    # web / app layer
    "testssl": "testssl.sh", "testsslp": "testssl.sh",
    "sslscan": "github.com", "sslprobe": "github.com", "ssrfcanary": "local:sui",
    "jwt_tool": "ticarpi", "jwtlab": "jwt.io", "graphqlprobe": "graphql.org",
    "graphql_diff": "graphql.org", "redirecthunter": "local:sui",
    "redirtrace": "local:sui", "hostheaderi": "local:sui", "origin_confuse": "local:sui",
    "headeraudit": "local:sui", "cookieaudit": "local:sui", "cacheinspect": "local:sui",
    "cors": "local:sui", "takeoverfp": "github.com", "techfp": "github.com",
    "uacheck": "github.com",
    # recon / osint
    "shodan": "shodan.io", "crtsh": "crt.sh", "crtshq": "crt.sh",
    "amass": "owasp.org", "asninfo": "ipinfo.io", "iprepq": "github.com",
    "ipmath": "github.com", "macvendor": "github.com", "emailharvest": "github.com",
    "theharvester": "laramies", "google_dork": "google.com", "githubdork": "github.com",
    "dns_zone": "github.com", "dnsbrute": "github.com", "dnsreconp": "darkoperator",
    "dnssec": "github.com", "dnssniff": "github.com", "dohquery": "github.com",
    "whoisraw": "iana.org", "waybacker": "web.archive.org", "sitemapper": "github.com",
    "robotsparse": "github.com", "securitytxt": "github.com", "subzy": "LukaSikich",
    # cloud
    "gcpenumer": "cloud.google.com", "cloudmeta": "cloud.google.com",
    "awsenumer": "aws.amazon.com", "azurenumer": "azure.microsoft.com",
    # creds / secrets / crypto
    "hashid": "psypanda", "hashkit": "local:sui", "cryptomisc": "local:sui",
    "secretscanr": "local:sui", "credential_store": "local:sui",
    "list_credentials": "local:sui",
    # sui-native packs — the Suijin glyph is their brand
    "auto_fix": "local:sui", "bugscope": "local:sui", "cmdsmith": "local:sui",
    "cronkit": "local:sui", "devtoolsk": "local:sui", "encodesk": "local:sui",
    "extractr": "local:sui", "genkit": "local:sui", "querykit": "local:sui",
    "knowledge": "local:sui", "knowledge_graph": "local:sui", "kg_neo4j": "neo4j.com",
    "log_surgeon": "local:sui", "ops": "local:sui", "redteam": "local:sui",
    "skills": "local:sui", "tool_inventory": "local:sui", "write_note": "local:sui",
    "tool_search": "local:sui", "traffic_search": "local:sui", "traffic_get": "local:sui",
    "insert_asset": "local:sui", "record_fact": "local:sui", "rows_snapshot": "local:sui",
    "attack_tree": "local:sui", "attack_paths": "local:sui", "recon_chain": "local:sui",
    "dispatch_testers": "local:sui", "select_lanes": "local:sui", "set_intent": "local:sui",
    "target_dossier": "local:sui", "surface_verdict": "local:sui", "surface_expand": "local:sui",
    "memory_recall": "local:sui", "cheatsheet_note": "local:sui", "chain_lookup": "local:sui",
    "chain_suggest": "local:sui", "chain_track": "local:sui", "state": "local:sui",
    "help": "local:sui", "tools": "", "execute_terminal": "", "http_request": "",
    "http_replay": "", "http_replay_raw": "", "web_fetch": "", "web_search": "",
    "web_session": "", "smart_fetch": "", "dom_recon": "", "js_bundle_analyze": "",
    "source_map_probe": "", "api_discover": "",
    # generic utilities with a home on the web
    "curl": "curl.se", "pyrun": "python.org", "pip_install": "pypi.org",
    "fetch_resource": "github.com", "mcp_terminal": "local:sui",
    "socat": "github.com", "netutils": "github.com", "wifi": "aircrack-ng.org",
    "gvm": "openvas.org", "exploitdbp": "exploit-db.com",
    "search_cve": "cvedetails.com", "cvelookup": "cvedetails.com", "cve_advise_tools": "cvedetails.com",
    "mitmproxy_capture": "mitmproxy.org", "proxy_capture": "mitmproxy.org",
    "playwright": "playwright.dev", "mcp_playwright": "playwright.dev",
    "websocket_client": "github.com", "htmlparse": "github.com",
    "wordlisthub": "github.com", "wordlistio": "github.com", "find_wordlist": "github.com",
    "mutate_wordlist": "github.com", "cewl_words": "github.com",
    "containerbreak": "docker.com", "local_docker_sock": "docker.com",
    "ssh_exec": "github.com", "ssh_inventory": "github.com",
    "ssh_pull": "github.com", "ssh_push": "github.com",
    "shell_start": "local:sui", "shell_send": "local:sui", "shell_stop": "local:sui",
    "shell_list": "local:sui",
    "adenum": "github.com", "apifuzz": "github.com", "apkstatics": "github.com",
    "backuphunter": "github.com", "bucketprobe": "github.com",
    "cloudflare": "cloudflare.com", "cmseek": "Tuhinshubhra",
    "smb_enum": "github.com", "snmpenum": "github.com", "imppack": "github.com",
    "ipastatics": "github.com", "iptables_control": "github.com",
    "kerberos_attacks": "github.com", "kerbtools": "github.com",
    "openapi_parser": "github.com", "openapik": "github.com",
    "payloadescape": "local:sui", "payloadforge": "local:sui", "payloadpk": "local:sui",
    "payload_generate": "local:sui", "payload_mutate": "local:sui",
    "extract_payloads": "local:sui", "code_harness": "local:sui",
    "evidence_capture": "local:sui", "evidence_verify": "local:sui",
    "generate_report": "local:sui", "export_html": "local:sui", "export_burp": "portswigger.net",
    "burp": "portswigger.net", "catalog_exploit": "local:sui",
    "record_finding": "local:sui", "report_finding": "local:sui",
    "retest_finding": "local:sui", "finding_dedup": "local:sui",
    "coverage_check": "local:sui", "completion_status": "local:sui",
    "observation_status": "local:sui", "bypass_403": "local:sui",
    "race_test": "local:sui", "mass_assign": "local:sui", "param_pollute": "local:sui",
    "auth_diff": "local:sui", "auth_forge": "local:sui",
    "mesh_ask": "local:sui", "mesh_broadcast": "local:sui", "mesh_dm": "local:sui",
    "mesh_read": "local:sui", "mesh_reply": "local:sui", "mesh_status": "local:sui",
    "job_cancel": "local:sui", "job_list": "local:sui", "job_output": "local:sui",
    "job_status": "local:sui", "job_wait": "local:sui",
    "read_file": "local:sui", "write_file": "local:sui", "list_own_files": "local:sui",
    "ensure_tools": "local:sui", "skill_load": "local:sui", "skill_search": "local:sui",
    "list_skills": "local:sui", "edit_skill": "local:sui",
    "kb_read": "local:sui", "kb_stats": "local:sui", "kb_freshness": "local:sui",
    "search_kb": "local:sui", "check_knowledge": "neo4j.com",
    "recipe_define": "local:sui", "recipe_list": "local:sui", "recipe_run": "local:sui",
    "adjust_config": "local:sui", "set_live_config": "local:sui",
    "deploy_subagent": "local:sui", "fireteam_status": "local:sui",
    "ssrf_listener": "local:sui", "csrf_extract": "local:sui",
    "url_dedup": "local:sui", "url_rewrite": "local:sui", "url_merge": "local:sui",
    "normalize_output": "local:sui", "mine_failures": "local:sui",
    "suggest_exploit": "local:sui", "claim_flag": "local:sui",
    "register_credential": "local:sui",
    "local_cred_hunt": "local:sui",
    "local_env_secrets": "local:sui", "local_file_find": "local:sui",
    "local_hist_search": "local:sui", "local_lpe_scan": "local:sui",
    "local_mounts": "local:sui", "local_net": "local:sui", "local_path_hijack": "local:sui",
    "local_priv_check": "local:sui", "local_proc": "local:sui", "local_sched": "local:sui",
    "local_service_hijack": "local:sui", "local_services": "local:sui",
    "local_suid_audit": "local:sui", "local_sys_info": "local:sui",
    "local_users": "local:sui", "google_key_probe": "google.com",
    "fetch_authorization_page": "local:sui", "diff_response": "local:sui",
    "response_diff": "local:sui", "attack_surface": "local:sui",
    "providers": "local:sui", "addons": "local:sui", "core_utils": "local:sui",
    "cmepack": "cisco.com",
    "fileio": "local:sui", "filekit": "local:sui",
    "httplive": "local:sui", "httpmethods": "github.com", "protodetect": "github.com",
    "proxycheck": "github.com", "redisenum": "redis.io", "reqdiff": "local:sui",
    "reqtool": "local:sui", "sourcemap": "github.com", "tfsec": "tfsec.dev",
    "urltoolz": "local:sui",
    "sui": "local:sui", "msf_check": "metasploit.com", "msf_command": "metasploit.com",
    "msf_run": "metasploit.com", "msf_sessions": "metasploit.com",
}


def _pack_icon(mid: str) -> str:
    d = _TOOL_DOMAINS.get(mid) or (_TOOL_DOMAINS.get(mid.split(".")[-1]) if "." in mid else "") or ""
    if not d:
        return ""
    if d == "local:sui":
        return "/favicon.png"
    if d.startswith("github/"):
        return f"/api/console/provider-icon/{d}"
    return f"/api/console/provider-icon/{d}"


# tool name → (owning pack dir, description), built from module + addon
# manifests (cached). Pack tools appear on the Tools page with icons.
_pack_tools_cache: dict[str, tuple[str, str]] | None = None


def _pack_tools() -> dict[str, tuple[str, str, str]]:
    global _pack_tools_cache
    if _pack_tools_cache is None:
        import json as _json

        mapping: dict[str, tuple[str, str]] = {}
        roots = (Path(__file__).resolve().parents[2] / "modules",
                 Path(__file__).resolve().parents[2] / "addons")
        for root in roots:
            with contextlib.suppress(OSError):
                for mf in root.glob("*/manifest.json"):
                    with contextlib.suppress(Exception):
                        data = _json.loads(mf.read_text(errors="replace"))
                        pack = mf.parent.name
                        for t, spec in (data.get("tools") or {}).items():
                            desc = ""
                            if isinstance(spec, dict):
                                desc = str(spec.get("description") or "")
                            elif isinstance(spec, str):
                                desc = spec
                            mapping.setdefault(str(t), (pack, desc, str(data.get("name") or pack)))
        _pack_tools_cache = mapping
    return _pack_tools_cache


def _pack_of_tool(name: str) -> str:
    """Owning pack for a route tool: exact manifest match, else the longest
    pack id contained in the tool name (gobuster_dir → gobuster)."""
    mapping = _pack_tools()
    if name in mapping:
        return mapping[name][0]
    nl = name.lower()
    best = ""
    for pid in {v[0] for v in mapping.values()}:
        if len(pid) > len(best) and pid in nl:
            best = pid
    return best


def _tool_icon(name: str) -> str:
    if not name:
        return ""
    d = _TOOL_DOMAINS.get(name)
    if d is None:
        d = _TOOL_DOMAINS.get(_pack_of_tool(name), "")
    if not d:
        return ""
    if d == "local:sui":
        return "/favicon.png"
    return f"/api/console/provider-icon/{d}"


# Display-name conventions — read pack-by-pack from the manifests and
# corrected manually: compound words in proper CamelCase, official product
# styling kept (nmap, sqlmap, nuclei, httpx, subfinder, katana, shodan,
# trufflehog, whatweb stay lowercase because that IS how they style
# themselves). This map wins over whatever the manifest says.
_NAME_OVERRIDES: dict[str, str] = {
    "adenum": "AdEnum", "amass": "Amass", "apifuzz": "ApiFuzz",
    "apkstatics": "ApkStatics", "asninfo": "AsnInfo",
    "auto_fix": "Auto-Fix Pipeline", "awsenumer": "AwsEnumer",
    "azurenumer": "AzureEnumer", "backuphunter": "BackupHunter",
    "bucketprobe": "BucketProbe", "bugscope": "BugScope",
    "cacheinspect": "CacheInspect", "cloudmeta": "CloudMeta",
    "cmdsmith": "CmdSmith", "cmepack": "CmePack",
    "containerbreak": "ContainerBreak", "cookieaudit": "CookieAudit",
    "cronkit": "CronKit", "crtsh": "CRT.sh", "crtshq": "CRT.sh Query",
    "cryptomisc": "CryptoMisc", "curl": "cURL HTTP",
    "cvelookup": "CveLookup", "devtoolsk": "DevToolsK",
    "dirsearchp": "DirSearch", "dns_zone": "DNS Zone Transfer",
    "dnsbrute": "DNSBrute", "dnsreconp": "DNSRecon", "dnssec": "DNSSEC",
    "dnssniff": "DnsSniff", "dohquery": "DoHQuery",
    "emailharvest": "EmailHarvest", "encodesk": "EncodeSk",
    "exploitdbp": "ExploitDB", "extractr": "Extractr",
    "feroxbuster": "Feroxbuster", "ffuf": "FFUF", "fileio": "File I/O",
    "filekit": "FileKit", "gcpenumer": "GcpEnumer", "genkit": "GenKit",
    "githubdork": "GitHubDork", "gobuster": "Gobuster",
    "google_dork": "Google Dork", "graphql_diff": "GraphQL Schema Diff",
    "graphqlprobe": "GraphQLProbe", "gvm": "GVM/OpenVAS",
    "hashcatp": "Hashcat", "hashcrack": "Hashcat Crack", "hashid": "HashID",
    "hashkit": "HashKit", "headeraudit": "HeaderAudit",
    "hostheaderi": "HostHeader Injection", "htmlparse": "HTML Parse",
    "httplive": "HttpLive", "httpmethods": "HTTP Methods", "httpx": "httpx",
    "imppack": "ImpPack", "ipastatics": "IpaStatics", "ipmath": "IpMath",
    "iprepq": "IpRepQ", "iptables_control": "IPTables Control",
    "jwt_tool": "JWT Toolkit", "jwtlab": "JWTLab", "kerbtools": "KerbTools",
    "log_surgeon": "Log Surgeon", "macvendor": "MacVendor",
    "medusap": "MedusaPack", "mitmproxy_capture": "mitmproxy Capture",
    "netutils": "NetUtils", "openapik": "OpenAPI Kit",
    "payloadescape": "PayloadEscape", "payloadforge": "PayloadForge",
    "payloadpk": "PayloadPK", "portmap": "PortMap", "portscanx": "PortScanX",
    "protodetect": "ProtoDetect", "proxycheck": "ProxyCheck",
    "pwdaudit": "PwdAudit", "pyrun": "PyRun", "querykit": "QueryKit",
    "redirecthunter": "RedirectHunter", "redirtrace": "RedirTrace",
    "redisenum": "RedisEnum", "reqdiff": "ReqDiff", "reqtool": "ReqTool",
    "robotsparse": "RobotsParse", "secretscanr": "SecretScanr",
    "securitytxt": "security.txt", "sitemapper": "SiteMapper",
    "snmpenum": "SnmpEnum", "sourcemap": "SourceMap", "sslprobe": "SslProbe",
    "ssrfcanary": "SsrfCanary", "takeoverfp": "TakeoverFP", "techfp": "TechFP",
    "testssl": "testssl.sh", "tfsec": "tfsec", "uacheck": "UaCheck",
    "urltoolz": "UrlToolz", "wafw00f": "WAFW00F", "webprobe": "WebProbe",
    "whoisraw": "WhoisRaw", "wordlisthub": "WordlistHub",
    "wordlistio": "WordlistIO", "services": "Services",
    "addons": "Addons", "core_utils": "Core Utils",
    "credential_store": "Credential Store", "providers": "Providers",
    "knowledge": "Knowledge", "ops": "Ops", "redteam": "RedTeam",
    "skills": "Skills", "execute_terminal": "Shell Execution",
    "http_request": "HTTP Request", "http_replay": "HTTP Replay",
    "http_replay_raw": "HTTP Replay Raw", "web_fetch": "Web Fetch",
    "web_search": "Web Search", "web_session": "Web Session",
}


def _module_items() -> list[dict]:
    """Every installed suijin module as a PluginItem. Real enable state
    from the module manager, name/description enriched from each pack's
    manifest.json (the manager's own description field is empty)."""
    with contextlib.suppress(Exception):
        from suijin.modules.manager import list_modules, module_info

        items = []
        for m in list_modules():
            enabled = bool(m.get("enabled"))
            mid = str(m.get("id"))
            desc = str(m.get("description") or "")
            with contextlib.suppress(Exception):
                source = module_info(mid).get("source")
                manifest = Path(str(source)) / "manifest.json"
                if manifest.is_file():
                    data = json.loads(manifest.read_text(errors="replace"))
                    desc = str(data.get("description") or desc)
            # The manual conventions map wins LAST — the manifest's sloppy
            # casing ("Jwtlab", "Bugscope") must never leak back onto the panel.
            name = _NAME_OVERRIDES.get(mid, mid)
            items.append({
                "id": mid, "kind": "plugin",
                "name": name, "version": str(m.get("version") or "1.0"),
                "description": desc,
                "capabilities": [str(x) for x in (m.get("permissions") or [])],
                "signature": "verified", "error": None,
                "tier": str(m.get("tier") or ""),
                "state": "enabled" if enabled else "installed",
                "loaded": enabled, "icon": _pack_icon(mid),
            })
        return items
    return []


@router.get("/api/console/plugins")
def plugins():
    # Core-tier modules (platform/tools/agent/console) are boot-required and
    # cannot be disabled — they never appear on the operator's panel at all.
    items = [p for p in _module_items() if p.get("tier") != "core"]
    enabled = [p["id"] for p in items if p["loaded"]]
    tools: list[dict] = []
    with contextlib.suppress(Exception):
        from suijin.modules.tools.lib.dispatch import list_route_tools

        tools = [{"name": n, "description": f"Suijin tool: {n}"} for n in list(list_route_tools())[:12]]
    return {"executionProfile": "local",
            "registry": {"url": "vendored modules", "available": True, "error": None},
            "items": items, "deferred": [],
            "host": {"loadedPluginIds": enabled, "tools": tools}}


def _module_action(kind: str, module_id: str):
    """Real enable/disable through the module manager. Core tier refuses to
    disable (boot requires it); install/run answer honestly for bundled packs."""
    if not module_id:
        return JSONResponse({"ok": False, "message": "id required"}, status_code=400)
    with contextlib.suppress(Exception):
        from suijin.modules.manager import list_modules, set_enabled

        mods = {str(m.get("id")): m for m in list_modules()}
        m = mods.get(module_id)
        if not m:
            return JSONResponse({"ok": False, "message": f"unknown module '{module_id}'"}, status_code=404)
        if kind == "disable" and str(m.get("tier")) == "core":
            return JSONResponse({"ok": False, "message": f"'{module_id}' is core tier — boot requires it, it cannot be disabled."}, status_code=400)
        if kind in ("enable", "disable"):
            if not set_enabled(module_id, kind == "enable"):
                return JSONResponse({"ok": False, "message": f"could not set state for '{module_id}'"}, status_code=500)
            return {"ok": True, "deferred": False,
                    "message": f"{module_id} {'enabled' if kind == 'enable' else 'disabled'} — applies on next boot."}
        if kind == "install":
            return {"ok": True, "deferred": False, "message": f"{module_id} is already installed (bundled pack)."}
        if kind == "run":
            live = bool(m.get("enabled"))
            return {"ok": live, "deferred": False,
                    "message": f"{module_id} loads at boot" + ("." if live else " — enable it first.")}
    return JSONResponse({"ok": False, "message": "module manager unavailable"}, status_code=500)


@router.post("/api/console/plugins/enable")
def plugins_enable(body: dict = Body(default={})):
    return _module_action("enable", str(body.get("id") or ""))


@router.post("/api/console/plugins/disable")
def plugins_disable(body: dict = Body(default={})):
    return _module_action("disable", str(body.get("id") or ""))


@router.post("/api/console/plugins/install")
def plugins_install(body: dict = Body(default={})):
    return _module_action("install", str(body.get("id") or ""))


@router.post("/api/console/plugins/run")
def plugins_run(body: dict = Body(default={})):
    return _module_action("run", str(body.get("id") or ""))


# ── skills (the REAL workspace skill library) ────────────────────

_SKILL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")


def _skills_root() -> Path:
    with contextlib.suppress(Exception):
        from suijin.server.platform.lib.workspace import WORKSPACE_DIR

        return Path(WORKSPACE_DIR) / "skills"
    return Path.home() / ".suijin" / "config" / "skills"


def _skills_mounts() -> list[dict]:
    """Mounted skill folders (read-only sources) persisted beside the library."""
    p = _skills_root().parent / "skills-mounts.json"
    with contextlib.suppress(Exception):
        data = json.loads(p.read_text(errors="replace"))
        if isinstance(data, list):
            return [{"id": m.get("id") or "", "path": m.get("path") or ""} for m in data if isinstance(m, dict) and m.get("path")]
    return []


def _skills_mounts_save(mounts: list[dict]) -> None:
    p = _skills_root().parent / "skills-mounts.json"
    with contextlib.suppress(OSError):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(mounts, indent=1))


def _skill_frontmatter(content: str) -> dict:
    """Parse the frontmatter head of a SKILL.md (name/description/version/
    category/tags). Tolerant: some imported skills carry license comment
    lines BEFORE the --- block, so search for the first block in the head."""
    out: dict = {}
    m = re.search(r"(?:^|\r?\n)---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)", content[:4000])
    if not m:
        return out
    lines = m.group(1).splitlines()
    collecting_tags = False
    tags: list[str] = []
    for line in lines:
        if collecting_tags:
            tm = re.match(r"^\s*-\s*(.+)$", line)
            if tm:
                tags.append(tm.group(1).strip().strip('"').strip("'"))
                continue
            collecting_tags = False
        lm = re.match(r"^(name|description|version|category|author|tags):\s*(.*)$", line.strip())
        if lm:
            if lm.group(1) == "tags":
                collecting_tags = True
                if lm.group(2).strip():
                    tags = [t.strip() for t in lm.group(2).split(",") if t.strip()]
            else:
                out[lm.group(1)] = lm.group(2).strip().strip('"').strip("'")
    if tags:
        out["tags"] = tags
    return out


def _skill_files(folder: Path) -> list[dict]:
    files: list[dict] = []
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            with contextlib.suppress(OSError):
                files.append({"path": str(p.relative_to(folder)), "size": p.stat().st_size})
    return files[:256]


def _skill_record(folder: Path, scope: str = "workspace") -> dict | None:
    md = folder / "SKILL.md"
    if not md.is_file():
        return None
    content = ""
    with contextlib.suppress(OSError):
        content = md.read_text(errors="replace")
    fm = _skill_frontmatter(content)
    return {
        "id": folder.name, "name": fm.get("name") or folder.name,
        "description": fm.get("description") or "",
        "category": fm.get("category") or "",
        "tags": fm.get("tags") or [],
        "scope": scope, "revision": fm.get("version") or "r1",
        "writable": scope == "workspace", "fileCount": len(_skill_files(folder)),
        "source": str(md),
    }


def _skill_folder(skill_id: str) -> Path | None:
    """Locate a skill folder by id across the library and mounted roots."""
    if not _SKILL_ID_RE.fullmatch(skill_id):
        return None
    folder = _skills_root() / skill_id
    if (folder / "SKILL.md").is_file():
        return folder
    for mount in _skills_mounts():
        candidate = Path(mount["path"]) / skill_id
        if (candidate / "SKILL.md").is_file():
            return candidate
    return None


@router.get("/api/skills")
def skills_list():
    root = _skills_root()
    out: list[dict] = []
    if root.is_dir():
        for folder in sorted(root.iterdir()):
            if folder.is_dir():
                rec = _skill_record(folder)
                if rec:
                    out.append(rec)
    for mount in _skills_mounts():
        mroot = Path(mount["path"])
        if mroot.is_dir():
            for folder in sorted(mroot.iterdir()):
                if folder.is_dir():
                    rec = _skill_record(folder, scope="mounted")
                    if rec and not any(x["id"] == rec["id"] for x in out):
                        out.append(rec)
    out.sort(key=lambda r: r["name"].lower())
    return {"skills": out, "mounts": _skills_mounts(), "diagnostics": [], "workspacePath": str(root)}


@router.get("/api/skills/{skill_id}")
def skill_detail(skill_id: str):
    folder = _skill_folder(skill_id)
    if not folder:
        return JSONResponse({"error": "skill not found"}, status_code=404)
    rec = _skill_record(folder, scope="workspace" if folder.parent == _skills_root() else "mounted") or {}
    content = ""
    with contextlib.suppress(OSError):
        content = (folder / "SKILL.md").read_text(errors="replace")
    return {"skill": {**rec, "id": skill_id, "content": content,
                      "files": _skill_files(folder), "source": str(folder / "SKILL.md")}}


@router.post("/api/skills")
def skill_create(body: dict = Body(default={})):
    content = str(body.get("content") or "").strip()
    if not content:
        return JSONResponse({"error": "content required"}, status_code=400)
    fm = _skill_frontmatter(content)
    base = re.sub(r"[^a-z0-9]+", "-", str(fm.get("name") or "skill").lower()).strip("-")[:48] or "skill"
    root = _skills_root()
    with contextlib.suppress(OSError):
        root.mkdir(parents=True, exist_ok=True)
    slug, n = base, 2
    while (_skills_root() / slug).exists():
        slug = f"{base}-{n}"
        n += 1
    folder = root / slug
    with contextlib.suppress(OSError):
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(content)
    rec = _skill_record(folder)
    if not rec:
        return JSONResponse({"error": "could not write skill"}, status_code=500)
    return {"skill": rec}


@router.post("/api/skills/import")
def skill_import(body: dict = Body(default={})):
    import base64

    bundle = body.get("bundle") if isinstance(body.get("bundle"), dict) else body
    files = bundle.get("files") or []
    name = str(bundle.get("name") or "imported")
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48] or "imported"
    root = _skills_root()
    with contextlib.suppress(OSError):
        root.mkdir(parents=True, exist_ok=True)
    s, n = slug, 2
    while (root / s).exists():
        s = f"{slug}-{n}"
        n += 1
    folder = root / s
    with contextlib.suppress(OSError):
        folder.mkdir(parents=True)
    for f in files[:256]:
        if not isinstance(f, dict):
            continue
        rel = str(f.get("path") or "")
        if not rel or ".." in rel:
            continue
        with contextlib.suppress(Exception):
            dest = folder / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(base64.b64decode(str(f.get("content") or "")))
    if not (folder / "SKILL.md").is_file():
        with contextlib.suppress(OSError):
            (folder / "SKILL.md").write_text(f"---\nname: \"{s}\"\ndescription: \"Imported skill\"\n---\n\nImported skill.\n")
    rec = _skill_record(folder)
    if not rec:
        return JSONResponse({"error": "could not write skill"}, status_code=500)
    return {"skill": rec}


@router.put("/api/skills/{skill_id}")
def skill_save(skill_id: str, body: dict = Body(default={})):
    folder = _skill_folder(skill_id)
    if not folder or folder.parent != _skills_root():
        return JSONResponse({"error": "skill not found or read-only"}, status_code=404)
    content = str(body.get("content") or "")
    if not content.strip():
        return JSONResponse({"error": "content required"}, status_code=400)
    with contextlib.suppress(OSError):
        (folder / "SKILL.md").write_text(content)
    rec = _skill_record(folder) or {}
    return {"skill": {**rec, "id": skill_id}}


@router.post("/api/skills/{skill_id}/copy")
def skill_copy(skill_id: str, body: dict = Body(default={})):
    folder = _skill_folder(skill_id)
    if not folder:
        return JSONResponse({"error": "skill not found"}, status_code=404)
    content = str(body.get("content") or "")
    if not content.strip():
        with contextlib.suppress(OSError):
            content = (folder / "SKILL.md").read_text(errors="replace")
    root = _skills_root()
    slug, n = f"{skill_id}-custom", 2
    while (root / slug).exists():
        slug = f"{skill_id}-custom-{n}"
        n += 1
    new_folder = root / slug
    with contextlib.suppress(OSError):
        new_folder.mkdir(parents=True)
        (new_folder / "SKILL.md").write_text(content)
    rec = _skill_record(new_folder)
    if not rec:
        return JSONResponse({"error": "could not write skill"}, status_code=500)
    return {"skill": rec}


@router.get("/api/skills/{skill_id}/export")
def skill_export(skill_id: str):
    import base64

    from fastapi import Response

    folder = _skill_folder(skill_id)
    if not folder:
        return Response(status_code=404)
    files = []
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            with contextlib.suppress(OSError):
                files.append({"path": str(p.relative_to(folder)), "encoding": "base64",
                              "content": base64.b64encode(p.read_bytes()).decode()})
    bundle = {"format": "agent-skill", "version": 1, "name": skill_id, "files": files}
    return Response(json.dumps(bundle), media_type="application/json",
                    headers={"Content-Disposition": f"attachment; filename=\"{skill_id}.skill.json\""})


@router.post("/api/skills/mounts")
def skills_mount_add(body: dict = Body(default={})):
    path = str(body.get("path") or "").strip()
    folder = Path(path).expanduser()
    if not path or not folder.is_dir():
        return JSONResponse({"error": "folder does not exist"}, status_code=400)
    mounts = _skills_mounts()
    entry = {"id": re.sub(r"[^a-z0-9]+", "-", folder.name.lower()).strip("-")[:48] or "mount", "path": str(folder)}
    if any(m["path"] == entry["path"] for m in mounts):
        return {"mount": entry}
    mounts.append(entry)
    _skills_mounts_save(mounts)
    return {"mount": entry}


@router.delete("/api/skills/mounts/{mount_id}")
def skills_mount_remove(mount_id: str):
    mounts = [m for m in _skills_mounts() if m["id"] != mount_id]
    _skills_mounts_save(mounts)
    return {"ok": True}


# ── project metadata (home suggestions) ──────────────────────────


@router.get("/api/console/project")
def project(path: str = ""):
    return {"path": path or "suijin", "name": "Suijin",
            "git": {"branch": None, "dirty": False, "root": None, "error": None}}


# ── live page feed ───────────────────────────────────────────────


@router.get("/api/v1/presentation/events")
def presentation_events():
    return {"events": []}


# ── doctor / tools / misc surfaces ───────────────────────────────


@router.get("/api/console/doctor")
def doctor():
    provs = providers()
    zai = _zai_configured()
    doc_provs = []
    for p in provs["providers"]:
        doc_provs.append({**p, "diagnostics": _cached_diagnostics(str(p["id"]), bool(p["configured"]))})
    import platform as _platform

    import suijin
    from suijin.server.web import box_status

    runtime = _runtime() or {}
    leader = str(runtime.get("model") or "")
    owner = next((p for p in provs["providers"] if str(p.get("id")) == str(runtime.get("providerId"))), {}) or {}
    provider_label = " · ".join(part for part in (str(owner.get("label") or ""), leader) if part)
    version = str(getattr(suijin, "__version__", "") or "unknown")
    return {
        "version": version,
        "runtime": {
            "node": "24",
            "nodeSupported": True,
            "platform": "host",
            "arch": _platform.machine() or "unknown",
            "engine": "suijin",
            "engineVersion": version,
            "releaseChannel": "stable",
        },
        "availability": {
            "hasApiKey": zai,
            "availableRuntimes": ["z-ai"],
            "apiRuntime": {"configured": bool(leader), "valid": bool(leader), "providerLabel": provider_label},
        },
        "providers": doc_provs,
        "prerequisites": [
            {"id": "coordinator", "available": bool(_bus()), "required": False},
            {"id": "sandbox-engine", "available": box_status.snapshot().get("engine") == "running", "required": False},
        ],
        "settings": {"onboardingCompleted": True, "analyticsLevel": "off",
                     "diagnosticReporting": "off", "executionProfile": "local"},
    }


def _tool_label(name: str) -> str:
    """The curated casing map keyed by pack/module ids; tool names carry suffixes
    (gobuster_dir, crtsh_search) — the longest contained id wins, like _tool_icon.
    No curated entry: the owning pack's manifest display name (Gobuster, Nikto…)."""
    low = str(name).lower()
    best = ""
    for key in _NAME_OVERRIDES:
        if (low == key or low.startswith(key + "_") or key + "_" in low or low == key.replace("_", "")) and len(key) > len(best):
            best = key
    if best:
        return _NAME_OVERRIDES.get(best, "")
    owned = _pack_tools().get(str(name))
    if owned and owned[2]:
        return owned[2]
    owner = _pack_of_tool(str(name))
    if owner:
        for v in _pack_tools().values():
            if v[0] == owner and v[2]:
                return v[2]
    return ""


@router.get("/api/console/tools")
def console_tools():
    tools = []
    with contextlib.suppress(Exception):
        from suijin.modules.tools.lib.dispatch import list_route_tools

        tools = [{"name": n, "description": f"Suijin tool: {n}",
                  "roles": ["worker", "planner"], "icon": _tool_icon(n),
                  "label": _tool_label(n)} for n in list_route_tools()]
    # Pack tools (gobuster, nikto, sqlmap, …) the AI dispatches through packs —
    # every one lands on the menu with its owning pack's icon.
    seen = {t["name"] for t in tools}
    for name, (pack, desc, _pname) in sorted(_pack_tools().items()):
        if name in seen:
            continue
        seen.add(name)
        tools.append({"name": name, "description": desc or f"{pack} pack tool",
                      "roles": ["worker", "planner"], "icon": _tool_icon(name),
                      "label": _tool_label(name), "pack": pack})
    return {"roles": ["worker", "planner"], "tools": tools, "plugins": []}


@router.get("/api/console/checks")
def console_checks():
    return {"project": "suijin", "checks": []}


@router.get("/api/console/learning")
def console_learning():
    return {"events": [], "knowledge": [], "improvements": []}


# ── memory graph (the librarian's knowledge map) ─────────────────

_PRIVATE_IP = re.compile(r"^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|0\.0\.0\.0|::1)", re.I)
_INTERNAL_NAMES = ("localhost", "local", "host.docker", ".local", ".corp", ".internal", ".lan")


def _kg_path() -> Path:
    with contextlib.suppress(Exception):
        from suijin.server.platform.lib.workspace import WORKSPACE_DIR

        base = Path(WORKSPACE_DIR)
        root = base.parent if base.name == "config" else base
        return root / "intel" / "knowledge_graph.json"
    return Path.home() / ".suijin" / "intel" / "knowledge_graph.json"


def _url_host(node_id: str) -> str:
    m = re.match(r"^[a-z]+://([^/?#]+)", node_id, re.I)
    return m.group(1).lower() if m else ""


def _registrable(host: str) -> str:
    """Crude registrable domain: last two labels, three for co.uk style."""
    labels = [x for x in host.split(".") if x]
    if len(labels) >= 3 and labels[-2] in ("co", "com", "org", "net", "gov", "edu", "ac") and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:]) if len(labels) > 2 else host


def _node_kind(node_id: str, host: str = "") -> str:
    nid = node_id.strip().lower()
    h = (host or nid).lower()
    if nid == "methodology" or nid.endswith("methodology") or "architecture" in nid or " ordering" in nid:
        return "methodology"
    if nid.startswith("auto-agent") or re.search(r"agent-[0-9a-f]{4}", nid):
        return "agent"
    if _PRIVATE_IP.match(h) or any(h == n or h.endswith(n) for n in _INTERNAL_NAMES):
        return "internal"
    if re.match(r"^[a-z]+://", node_id, re.I):
        return "url"
    if ":" in nid and re.match(r"^[\d.:]+$", nid):
        return "internal"
    return "external"


def _kg_graph_data() -> dict:
    """The live knowledge graph from whichever backend is configured.

    Every backend implements get_all_targets/get_constraints, so the
    mindmap works on JSON, LadybugDB and Neo4j without knowing which one
    answered. `methodology` is operator-owned and stays in the JSON file;
    merge it in so the map keeps its playbook branch.
    """
    data: dict = {}
    with contextlib.suppress(Exception):
        from suijin.modules.redteam.lib.intel.kg_backend import get_backend

        backend = get_backend(lambda: _kg_path())
        for target in backend.get_all_targets():
            constraints = backend.get_constraints(target)
            if isinstance(constraints, dict):
                data[str(target)] = constraints
    with contextlib.suppress(Exception):
        path = _kg_path()
        if path.is_file():
            raw = json.loads(path.read_text(errors="replace"))
            if isinstance(raw, dict) and isinstance(raw.get("methodology"), dict) and "methodology" not in data:
                data["methodology"] = raw["methodology"]
    return data


@router.get("/api/console/memory-graph")
def memory_graph():
    """The fullscreen mindmap: MEMORY → External/Internal TARGETS → each
    target carries Info / Endpoints / Vulnerabilities branches populated with
    its real intel entries, plus cross-links where evidence mentions other
    targets. Per-target housekeeping — the AI cleans up per target during an
    engagement. Local-only: reads the operator workspace, never leaves it."""
    data = _kg_graph_data()
    if not isinstance(data, dict) or not data:
        return {"nodes": [], "edges": [], "stats": {"nodes": 0, "edges": 0, "entries": 0}, "missing": True}

    ENDPOINT_HINT = re.compile(r"/|:\d|\.", re.I)
    _NEGATIVE_VERDICT_RX = re.compile(
        r"not exploitable|validated and (filtered|rejected|dropped)|properly (validated|escaped|filtered)"
        r"|correct(ly)? (xml )?escap|signature is cryptographically bound|no dangling"
        r"|allowlist is host-parsed|context-bound|half-decommissioned|resolves? cleanly"
        r"|(is|are) (not|never) ( exploitable|vulnerable|abusable)", re.I)

    # Categories are the agent's own free text (write_note category=…) — "csrf"
    # never made the vuln set, so confirmed findings filed under Info/Endpoints
    # while Vulnerabilities read 0 (operator screenshot 2026-11-29). A finding is
    # a finding by shape too: severity, an EXP id, a POC verdict, or vuln wording.
    _VULN_RULE_RX = re.compile(
        r"\b(csrf|xss|ssrf|idor|sqli|sql injection|rce|lfi|rfi|xxe|open redirect|"
        r"privilege escalation|auth bypass|access control|takeover|exposed|"
        r"unauthenticated|missing authorization|decorative|presence-only|"
        r"completely absent|poc verified|exploit)\b",
        re.I,
    )

    # HONEST SORT v3 (operator screenshot 2026-11-29: "loads of things that aren't
    # even vulnerabilities and things that say not exploitable"). The agent ALREADY
    # sorts at ingest — record_finding's finding_type IS the AI's judgement:
    #   demonstrated → verified_cve / bypass / verified (claim-time verified, POC ran)
    #   observed     → behavior / blocks / rate_limit / waf / false_positive
    # The graph now TRUSTS that sort. Text-pattern guessing is gone: a rule that
    # says "open redirect … NOT exploitable" was swept into vulns by the old regex
    # because the words matched — that was the bug.
    def _entry_is_vuln(entry: dict) -> bool:
        cat = str(entry.get("category") or "").lower()
        if cat in {"verified_cve", "bypass", "verified", "exploit"}:
            return True
        if cat in {"behavior", "blocks", "rate_limit", "waf", "false_positive", "info"}:
            return False
        # unknown category — judge by markers only, and NEVER by vulnerable WORDS:
        # a negative verdict ("validated", "not exploitable") settles it as info.
        if str(entry.get("severity") or "").lower() in {"critical", "high", "medium", "low"}:
            return True
        text = f"{entry.get('rule', '')} {entry.get('evidence', '')}"
        if re.search(r"\bEXP-\d+", text) or "catalog_exploit" in text:
            return True
        if _NEGATIVE_VERDICT_RX.search(text):
            return False
        return bool(_VULN_RULE_RX.search(text))

    def _norm(s: str) -> str:
        return re.sub(r"[^a-z0-9.:/_\-* ]+", "", s.lower()).strip()

    def _host_of(key: str) -> str:
        if re.match(r"^[a-z]+://", key, re.I):
            m = re.match(r"^[a-z]+://([^/?#]+)", key, re.I)
            return (m.group(1) if m else "").lower()
        if "://" not in key and "/" not in key and ENDPOINT_HINT.search(key):
            return key.lower()
        return ""

    nodes: dict[str, dict] = {}
    total_entries = 0
    for raw_id, payload in data.items():
        key = str(raw_id).strip()
        if not key:
            continue
        kind = _node_kind(key)
        host = _host_of(key) if kind == "url" else ""
        cats: dict[str, int] = {}
        entries_flat: list[dict] = []
        entry_count = 0
        if isinstance(payload, dict):
            for cat, entries in payload.items():
                if isinstance(entries, list):
                    cats[str(cat)] = len(entries)
                    entry_count += len(entries)
                    for e in entries[:60]:
                        if isinstance(e, dict):
                            entries_flat.append({
                                "category": str(cat),
                                "rule": str(e.get("rule") or "")[:400],
                                "evidence": str(e.get("evidence") or "")[:500],
                                "confidence": e.get("confidence"),
                                "severity": str(e.get("severity") or ""),
                                "verified": bool(e.get("verified")),
                            })
        total_entries += entry_count
        label = key
        if kind == "url":
            label = re.sub(r"^[a-z]+://", "", key, flags=re.I).rstrip("/")
            if len(label) > 64:
                label = label[:61] + "…"
        nodes[key] = {
            "id": key, "label": label, "kind": kind, "host": host,
            "internal": kind == "internal" or (host != "" and bool(_PRIVATE_IP.match(host))),
            "entryCount": entry_count, "categories": cats, "entries": entries_flat,
        }

    # ── pass A: the TARGET set — registrable domains + internal bases ──
    targets: set[str] = set()
    internal_targets: set[str] = set()
    for key, meta in nodes.items():
        k = _norm(key)
        if meta["kind"] == "external":
            reg = _registrable(k)
            if reg:
                targets.add(reg)
        elif meta["kind"] == "url":
            h = meta["host"]
            if h:
                if _PRIVATE_IP.match(h) or any(h == n or h.endswith(n) for n in _INTERNAL_NAMES):
                    internal_targets.add(h)
                else:
                    reg = _registrable(h)
                    if reg:
                        targets.add(reg)
        elif meta["kind"] == "internal":
            internal_targets.add(k)
    targets.discard("")

    # ── pass B: resolve every node to ONE target (layered, first hit wins) ──
    def resolve_target(key: str, meta: dict) -> str | None:
        kind = meta["kind"]
        k = _norm(key)
        if kind == "internal":
            # an internal node always resolves to its own host/base
            return meta["host"] or k
        if kind == "url":
            h = meta["host"]
            if h:
                if h in internal_targets:
                    return h
                reg = _registrable(h)
                if reg in targets:
                    return reg
                return reg or None
            return None
        if kind == "external":
            reg = _registrable(k)
            if reg in targets:
                return reg
            m = re.match(r"github\.com/([^/]+)", k)
            if m:
                org = m.group(1).lower()
                if len(org) >= 4:
                    for t in sorted(targets, key=len, reverse=True):
                        if org == t.split(".")[0] or org in k:
                            return t
            if "npm:" in k:
                stem = re.sub(r"npm:|@.*|\(.*\)", "", k).lower()
                for t in sorted(targets, key=len, reverse=True):
                    base = t.split(".")[0]
                    if len(base) >= 5 and base in stem:
                        return t
            for t in sorted(targets, key=len, reverse=True):
                base = t.split(".")[0]
                if len(base) >= 5 and base in k:
                    return t
            return "__unsorted__"
        return None  # methodology / agents live on their own branches

    assignment: dict[str, str | None] = {}
    for key, meta in nodes.items():
        assignment[key] = resolve_target(key, meta)

    # ── pass C: classify entries into the three branches per target ──
    # target → branch → synthesized leaves (deduped by rule text)
    branch_leaves: dict[str, dict[str, list[dict]]] = {}
    def add_leaf(target: str, branch: str, entry: dict, ref: str = "") -> None:
        slot = branch_leaves.setdefault(target, {}).setdefault(branch, [])
        # GROUP by rule prefix — 98 identical "GET /admin returns 20…" entries
        # are ONE node ("GET /admin · ×98"), never a wall of repeated text.
        toks = entry["rule"][:60].split()
        group_key = " ".join(toks[:2]) if toks else entry["rule"][:40]
        for leaf in slot:
            if leaf["group"] == group_key:
                leaf["count"] += 1
                if not leaf["severity"] and entry.get("severity"):
                    leaf["severity"] = entry["severity"]
                if entry.get("verified"):
                    leaf["verified"] = True
                return
        cap = 24 if branch == "vulns" else 12
        if len(slot) >= cap:
            # over cap: merge into the nearest existing group instead
            if slot:
                slot[-1]["count"] += 1
            return
        slot.append({**entry, "ref": ref, "group": group_key, "count": 1,
                     "rule": " ".join(toks[:4])[:60] or entry["rule"][:60],
                     "full": entry})

    for key, meta in nodes.items():
        t = assignment.get(key)
        if not t:
            continue
        is_endpoint = meta["kind"] in ("url",) or (meta["kind"] == "external" and key.lower() != t)
        for entry in meta["entries"]:
            branch = "vulns" if _entry_is_vuln(entry) else "info"
            add_leaf(t, branch, entry, ref=key)
        _ = is_endpoint  # endpoints render as real nodes below

    # ── assemble the tree ──
    nodes_out: dict[str, dict] = {}
    edge_set: set[tuple[str, str]] = set()

    def add_node(nid: str, label: str, kind: str, color: str, size: int, entries: list[dict] | None = None, raw: dict | None = None) -> None:
        if nid in nodes_out:
            return
        nodes_out[nid] = {"id": nid, "label": label[:64], "kind": kind, "color": color,
                          "size": size, "entryCount": len(entries or []), "entries": entries or []}

    directed_children: dict[str, set[str]] = {}

    def add_edge(s: str, t: str, ekind: str = "tree") -> None:
        if s != t and s in nodes_out and t in nodes_out:
            edge_set.add((s, t, ekind) if s < t else (t, s, ekind))
            # tree edges keep their direction: the honest branch counts read this
            if ekind == "tree":
                directed_children.setdefault(s, set()).add(t)

    add_node("__root__", "MEMORY", "hub", "#64748b", 46)
    add_node("__ext__", "External targets", "branch", "#14b8a6", 34)
    add_node("__int__", "Internal targets", "branch", "#fb923c", 34)
    add_node("__unsorted__", "Unsorted", "branch", "#94a3b8", 22)
    add_edge("__root__", "__ext__")
    add_edge("__root__", "__int__")
    add_edge("__root__", "__unsorted__")

    BRANCH_COLOR = {"info": "#60a5fa", "endpoints": "#2dd4bf", "vulns": "#ef4444"}
    SEVERITY_COLOR = {"critical": "#ef4444", "high": "#f97316", "medium": "#eab308",
                      "low": "#84cc16", "info": "#94a3b8"}

    def add_target(target: str, internal: bool) -> str:
        nid = f"target:{target}"
        if nid in nodes_out:
            return nid
        hub = "__int__" if internal else "__ext__"
        tot = sum(len(v) for v in branch_leaves.get(target, {}).values())
        label = f"{target} · {tot}" if tot > 0 else target
        add_node(nid, label, "target" + (":internal" if internal else ":external"),
                 "#fb923c" if internal else "#14b8a6", min(64, 22 + tot * 1.4))
        add_edge(hub, nid)
        for bname, blabel in (("info", "Info"), ("endpoints", "Endpoints"), ("vulns", "Vulnerabilities")):
            bid = f"{nid}/{bname}"
            leaves = branch_leaves.get(target, {}).get(bname, [])
            add_node(bid, blabel, f"branch:{bname}", BRANCH_COLOR[bname], 22)
            add_edge(nid, bid)
            for i, leaf in enumerate(leaves[:40]):
                lid = f"{bid}/leaf:{i}"
                count = leaf.get("count", 1)
                count_tag = f" · ×{count}" if count > 1 else ""
                if bname == "vulns":
                    color = SEVERITY_COLOR.get((leaf.get("severity") or "info").lower(), "#94a3b8")
                    lbl = ((leaf["rule"][:46] + "…") if len(leaf["rule"]) > 47 else leaf["rule"]) + count_tag
                else:
                    color = "#38bdf8" if bname == "info" else "#5eead4"
                    lbl = ((leaf["rule"][:46] + "…") if len(leaf["rule"]) > 47 else leaf["rule"]) + count_tag
                add_node(lid, lbl, bname + ":leaf", color, 10 + (3 if leaf.get("verified") else 0) + (2 if count > 1 else 0),
                         [{**leaf.get("full", leaf), "count": count}])
                add_edge(bid, lid)
        return nid

    # endpoints: real url / subdomain nodes under their target's Endpoints branch
    endpoint_parent: dict[str, str] = {}
    for key, meta in nodes.items():
        t = assignment.get(key)
        if not t:
            continue
        internal = meta["kind"] == "internal" or (meta["kind"] == "url" and meta["host"] in internal_targets)
        tid = add_target(t, internal)
        if meta["kind"] == "url" or (meta["kind"] == "external" and key.lower() != t):
            bid = f"{tid}/endpoints"
            color = "#fb923c" if meta["internal"] else "#5eead4"
            add_node(key, meta["label"], "endpoint", color,
                     min(30, 10 + meta["entryCount"] * 2), meta["entries"], meta)
            add_edge(bid, key)
            endpoint_parent[key] = tid

    # non-endpoint nodes (repos, packages, architecture notes) → Info children
    for key, meta in nodes.items():
        t = assignment.get(key)
        if not t or meta["kind"] in ("url", "internal"):
            continue
        is_target_self = key.lower() == t
        if meta["kind"] == "external" and is_target_self:
            continue
        tid = add_target(t, internal=False)
        bid = f"{tid}/info"
        add_node(key, meta["label"], "info", "#60a5fa",
                 min(24, 10 + meta["entryCount"] * 2), meta["entries"], meta)
        add_edge(bid, key)

    # internal targets' own urls already route via endpoint pass ✓
    # ── HONEST COUNTS v2 (operator screenshot 2026-11-29: "it says 9 but there's
    # actually 20 or 30 in there"): ONE meaning for every number on the map —
    # how much content sits underneath, counted deep. Branches no longer count
    # direct children (a branch holding 9 targets reads 9 while carrying 52
    # entries); hubs, targets and branches all show the deep content weight.
    # Leaves weigh 1; endpoint nodes weigh their own entry count.
    DEEP: dict[str, int] = {}

    def deep_weight(nid: str) -> int:
        if nid in DEEP:
            return DEEP[nid]
        kids = directed_children.get(nid, set())
        if not kids:
            node = nodes_out.get(nid)
            # a leaf that carries entries counts as its entries; a bare leaf is 1
            weight = int(node.get("entryCount") or 1) if node else 1
            DEEP[nid] = weight
            return weight
        total = 0
        for kid in kids:
            total += deep_weight(kid)
        DEEP[nid] = total
        return total

    for nid, node in nodes_out.items():
        kind = node["kind"]
        if (
            kind.startswith("branch:") or kind == "branch"
            or kind in ("external_targets", "internal_targets", "unsorted")
            or nid in ("__ext__", "__int__", "__unsorted__")
        ):
            n = deep_weight(nid)
            base_label = node["label"].split(" · ")[0]
            node["label"] = (f"{base_label} · {n}" if n > 0 else base_label)[:64]
            node["entryCount"] = n
    # targets too: their label was pass-order totals; trust the same deep count
    for nid, node in nodes_out.items():
        if node["kind"].startswith("target"):
            n = deep_weight(nid)
            base_label = node["label"].split(" · ")[0]
            node["label"] = (f"{base_label} · {n}" if n > 0 else base_label)[:64]
            node["entryCount"] = n

    # ── cross-links: evidence mentioning another known node or target ──
    id_list = sorted(nodes.keys())
    cross = 0
    for key, meta in nodes.items():
        if cross >= 300:
            break
        mentioned: set[str] = set()
        text = " ".join(e["rule"] + " " + e["evidence"] for e in meta["entries"]).lower()
        if not text:
            continue
        for other in id_list:
            if other == key or len(other) < 6:
                continue
            o = _norm(other)
            if len(o) >= 6 and o in text:
                mentioned.add(other)
        for other in list(mentioned)[:4]:
            if (other in nodes_out and key in nodes_out) or other.startswith("target:"):
                add_edge(key, other, "cross")
                cross += 1

    edges = [{"source": s, "target": t, "ekind": k} for (s, t, k) in edge_set]
    return {"nodes": list(nodes_out.values()), "edges": edges,
            "stats": {"nodes": len(nodes_out), "edges": len(edges), "entries": total_entries},
            "targets": sorted({nid for nid in nodes_out if nid.startswith("target:")})}


@router.get("/api/console/service-plugins")
def service_plugins():
    items = [{
        "id": p["id"], "name": p["name"], "description": p["description"],
        "category": "suijin", "configured": True, "enabled": p["loaded"],
        "icon": p.get("icon") or "",
        "tools": [], "values": {}, "testedAt": None,
    } for p in _module_items()]
    return {"items": items, "executionProfile": "local"}


@router.patch("/api/console/service-plugins/{module_id}")
def service_plugin_toggle(module_id: str, body: dict = Body(default={})):
    """The integrations-tab switch is REAL: enable/disable via the module
    manager (core tier refuses, same as the Plugins tab)."""
    enabled = body.get("enabled")
    return _module_action("enable" if enabled else "disable", module_id)


@router.get("/api/console/workflow-definitions")
def workflow_definitions():
    return {"definitions": []}


@router.get("/api/console/workflow-tool-catalog")
def workflow_tool_catalog():
    tools = []
    with contextlib.suppress(Exception):
        from suijin.modules.tools.lib.dispatch import list_route_tools

        tools = [{"name": n, "description": f"Suijin tool: {n}", "icon": _tool_icon(n)} for n in list_route_tools()]
    return {"tools": tools}


@router.get("/api/console/execution")
def console_execution():
    return {"configured": True, "runtimeReady": True, "imageApproved": True,
            "platformSupported": True}


# ── models page: provider catalog + live fetch + runtime ─────────

# Per-provider setup schemas — the form renders exactly these fields;
# everything not listed is grayed out; empty = provider default.
# kinds: string | password | select(options) | toggle(options)
def _env_key_value(env_name: str) -> bool:
    """Is this provider's key set in the environment/.env?"""
    with contextlib.suppress(Exception):
        import os as _os

        if _os.environ.get(env_name):
            return True
        env_path = _env_write_path()
        for ln in env_path.read_text(errors="replace").splitlines():
            if ln.startswith(f"{env_name}=") and ln.split("=", 1)[1].strip():
                return True
    return False


PROVIDER_SETUP_SCHEMAS: dict[str, list[dict]] = {
    "volcengine": [
        {"key": "access_key", "label": "Access Key ID", "kind": "string"},
        {"key": "secret_key", "label": "Secret Key", "kind": "password"},
        {"key": "region", "label": "Region", "kind": "string", "placeholder": "e.g. cn-north-1"},
        {"key": "endpoint_id", "label": "Model endpoint ID", "kind": "string", "placeholder": "ep-…"},
    ],
    "cloudflare": [
        {"key": "account_id", "label": "Account ID", "kind": "string"},
    ],
    "azure": [
        {"key": "deployment", "label": "Deployment name", "kind": "string"},
        {"key": "api_version", "label": "API version", "kind": "string", "placeholder": "e.g. 2024-10-21"},
    ],
    "zai": [
        {"key": "endpoint_style", "label": "Endpoint", "kind": "select",
         "options": ["coding plan", "paas"], "default": "coding plan"},
    ],
    "qwen": [{"key": "endpoint_style", "label": "Endpoint", "kind": "select", "options": ["international", "china"], "default": "international"}],
    "moonshot": [{"key": "endpoint_style", "label": "Endpoint", "kind": "select", "options": ["international", "china"], "default": "international"}],
    "ollama": [], "lmstudio": [], "vllm": [], "llamacpp": [], "jan": [],
}

# which providers speak more than one API style
API_STYLE_PROVIDERS: dict[str, list[str]] = {
    "openai": ["chat", "responses"],
    "azure": ["chat", "responses"],
    "openrouter": ["chat"],
    "custom": ["chat", "responses"],
}

_LOCAL_PROVIDERS = {"ollama", "lmstudio", "vllm", "llamacpp", "jan"}


@router.get("/api/console/provider-catalog")
def provider_catalog():
    """Every provider + setup schema for the Models page. One entry per
    key — native branches (anthropic/google/cloudflare) merge with any
    registry plumbing; domains feed the live logo fetch."""
    from suijin.server.platform.lib.constants import DEFAULT_MODEL  # deepseek's default model — ONE home (constants)
    from suijin.server.providers.lib.registry import PROVIDER_REGISTRY, dynamic_provider_env_name

    domains = {
        "openai": "openai.com", "xai": "x.ai", "mistral": "mistral.ai",
        "groq": "groq.com", "together": "together.ai", "fireworks": "fireworks.ai",
        "deepinfra": "deepinfra.com", "cerebras": "cerebras.ai",
        "sambanova": "sambanova.ai", "perplexity": "perplexity.ai",
        "cohere": "cohere.com", "lambda": "lambda.ai",
        "openrouter": "openrouter.ai", "opencode": "opencode.ai",
        "zai": "z.ai", "zhipu": "bigmodel.cn", "moonshot": "moonshot.ai",
        "moonshot_cn": "moonshot.cn", "qwen": "alibabacloud.com",
        "qwen_cn": "aliyun.com", "volcengine": "volcengine.com",
        "stepfun": "stepfun.ai", "modelscope": "modelscope.cn",
        "siliconflow": "siliconflow.cn", "iflytek": "iflytek.com",
        "sensenova": "sensenova.cn", "xiaomi": "xiaomi.com",
        "longcat": "meituan.com", "nvidia": "nvidia.com", "novita": "novita.ai",
        "nebius": "nebius.com", "baseten": "baseten.co", "chutes": "chutes.ai",
        "poe": "poe.com", "kilo": "kilo.ai", "edenai": "edenai.co",
        "digitalocean": "digitalocean.com", "vultr": "vultr.com",
        "scaleway": "scaleway.com", "ovhcloud": "ovh.cloud",
        "friendli": "friendli.ai", "upstage": "upstage.ai",
        "inference_net": "inference.net", "crusoe": "crusoecloud.com",
        "ollama": "ollama.com", "lmstudio": "lmstudio.ai",
        "vllm": "vllm.ai", "llamacpp": "github.com", "jan": "jan.ai",
        "anthropic": "anthropic.com", "google": "gemini.google.com",
        "cloudflare": "cloudflare.com", "deepseek": "deepseek.com",
        "numes": "numes.ai", "ollama_cloud": "ollama.com", "custom": "",
    }
    merged: dict[str, dict] = {}

    def _add(key: str, entry: dict) -> None:
        entry["domain"] = domains.get(key, "")
        entry["icon"] = f"/api/console/provider-icon/{entry['domain']}" if entry["domain"] else ""
        if key in merged:
            merged[key].update({k: v for k, v in entry.items() if v})
        else:
            merged[key] = entry
            entry["_order"] = len(order_list)
            order_list.append(key)

    order_list: list[str] = []

    _add("zai", {
        "key": "zai", "label": "Z.ai", "baseUrl": "https://api.z.ai/api/coding/paas/v4",
        "keyEnv": "ZAI_API_KEY", "defaultModel": _registry_default_model("zai"),
        "configured": _env_key_value("ZAI_API_KEY"), "local": False,
        "schema": [{"key": "endpoint_style", "label": "Endpoint", "kind": "select",
                    "options": ["coding plan", "paas"], "default": "coding plan"}],
        "apiStyles": ["chat"],
    })
    _add("deepseek", {
        "key": "deepseek", "label": "DeepSeek", "baseUrl": "https://api.deepseek.com/v1",
        "keyEnv": "DEEPSEEK_API_KEY", "defaultModel": DEFAULT_MODEL,
        "configured": _env_key_value("DEEPSEEK_API_KEY"), "local": False,
        "schema": [], "apiStyles": ["chat"],
    })
    _add("anthropic", {
        "key": "anthropic", "label": "Anthropic", "baseUrl": "https://api.anthropic.com",
        "keyEnv": "ANTHROPIC_API_KEY", "defaultModel": "claude-sonnet-4-5",
        "configured": _env_key_value("ANTHROPIC_API_KEY"), "local": False,
        "schema": [], "apiStyles": ["messages"],
        "note": "native Messages API — key only",
    })
    _add("google", {
        "key": "google", "label": "Google Gemini",
        "baseUrl": "https://generativelanguage.googleapis.com/v1beta/openai",
        "keyEnv": "GEMINI_API_KEY", "defaultModel": "gemini-2.5-flash",
        "configured": _env_key_value("GEMINI_API_KEY"), "local": False,
        "schema": [], "apiStyles": ["chat"], "note": "OpenAI-compatible shim",
    })
    _add("cloudflare", {
        "key": "cloudflare", "label": "Cloudflare Workers AI",
        "baseUrl": "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1",
        "keyEnv": "CLOUDFLARE_API_TOKEN", "defaultModel": "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        "configured": _env_key_value("CLOUDFLARE_API_TOKEN"), "local": False,
        "schema": [{"key": "account_id", "label": "Account ID", "kind": "string",
                    "placeholder": "built into the base URL"}],
        "apiStyles": ["chat"], "note": "account ID is built into the base URL",
    })
    _add("custom", {
        "key": "custom", "label": "Custom (OpenAI-compatible)",
        "baseUrl": "", "keyEnv": "", "defaultModel": "",
        "configured": False, "local": False, "schema": [],
        "apiStyles": ["chat", "responses"],
    })

    # CONNECTED DYNAMIC PROVIDERS (operator 2026-12-15): every saved
    # custom_providers entry is a real provider row, so the Connect page's
    # status line and the model picker know it by name.
    for entry in load_config_safe().get("custom_providers") or []:
        name = _custom_provider_name(str(entry.get("name") or ""))
        if not name or name in merged:
            continue
        _add(name, {
            "key": name, "label": str(entry.get("label") or name),
            "baseUrl": str(entry.get("base_url") or ""), "keyEnv": dynamic_provider_env_name(name),
            "defaultModel": str(entry.get("model") or ""),
            "configured": _env_key_value(dynamic_provider_env_name(name)), "local": False,
            "schema": [], "apiStyles": [str(entry.get("api_style") or "chat")],
        })

    for key, spec in PROVIDER_REGISTRY.items():
        if key in merged:
            continue
        _add(key, {
            "key": key, "label": spec.label, "baseUrl": spec.base_url,
            "keyEnv": spec.key_envs[0] if spec.key_envs else "",
            "defaultModel": spec.default_model,
            "configured": bool(spec.inline_key) if not spec.key_envs else bool(
                _env_key_value(spec.key_envs[0])),
            "local": key in _LOCAL_PROVIDERS,
            "schema": PROVIDER_SETUP_SCHEMAS.get(key, []),
            "apiStyles": API_STYLE_PROVIDERS.get(key, ["chat"]),
        })

    out = [merged[k] for k in order_list]
    for entry in out:
        entry.pop("_order", None)
    # configured first, then zai, then the rest alphabetically by label
    out.sort(key=lambda p: (not p["configured"], p["key"] not in ("zai", "z-ai"), p["label"].lower()))
    return {"providers": out}


# models.dev catalog cache — provider/model metadata (context windows,
# pricing, and the per-model reasoning_options the effort picker reads).
_models_dev_cache: dict = {"data": None, "at": 0.0}


@router.get("/api/console/models-dev")
def models_dev():
    """models.dev's live catalog — provider/model metadata (context
    windows, pricing, modes). Cached 10 minutes in-process."""
    import time as _t

    if _models_dev_cache["data"] and _t.time() - _models_dev_cache["at"] < 600:
        return _models_dev_cache["data"]
    import urllib.request

    with contextlib.suppress(Exception):
        req = urllib.request.Request("https://models.dev/api.json",
                                     headers={"User-Agent": "suijin"})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode())
        _models_dev_cache.update(data=data, at=_t.time())
        return data
    return {"error": "models.dev unreachable"}


def _key_value_for(key: str, spec_key_env: str | None, override: dict | None = None) -> str:
    """The operator's actual key for a provider: .env / os.environ —
    the VALUE, not a bool (the models fetch must authenticate)."""
    import os as _os

    candidates = []
    if spec_key_env:
        candidates.append(spec_key_env)
    base_env = key.upper().replace("-", "_") + "_API_KEY"
    candidates.append(base_env)
    if (override or {}).get("auth", {}).get("keyEnv"):
        candidates.append(str(override["auth"]["keyEnv"]))
    wanted = set(candidates)
    with contextlib.suppress(OSError):
        env_path = _env_write_path()
        for ln in env_path.read_text(errors="replace").splitlines():
            if "=" in ln:
                name, _, value = ln.partition("=")
                if name.strip() in wanted and value.strip():
                    return value.strip()
    for name in wanted:
        v = _os.environ.get(name)
        if v:
            return v
    return ""


@router.get("/api/console/providers/{key}/models")
def provider_live_models(key: str):
    """Live model list FROM THE PROVIDER with the operator's key — what
    the key can actually serve. Auth built exactly like the wire call
    (field 2026-11-17: the old path read os.environ only → 401 because
    the web server never loads .env into the process)."""
    import urllib.request

    from suijin.server.providers.lib import provider_override as _get_override
    from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

    catalog = provider_catalog()
    entry = next((p for p in catalog["providers"] if p["key"] == key), None)
    override = _get_override(key)
    spec = PROVIDER_REGISTRY.get(key)
    if spec is None:
        # A DYNAMIC PROVIDER: the connect saved its entry (base URL, model)
        # in custom_providers and its key in <NAME>_API_KEY. The stored
        # entry is the source here, exactly like the wire call reads it.
        from suijin.server.providers.lib.registry import resolve_dynamic_provider

        spec = resolve_dynamic_provider(key, load_config_safe())
    key_env = (entry or {}).get("keyEnv") or (spec.key_envs[0] if spec and spec.key_envs else "")
    api_key = _key_value_for(key, key_env, override)
    base = str(override.get("baseUrl") or (entry or {}).get("baseUrl") or (spec.base_url if spec else "") or "")
    if "{account_id}" in base:
        account = str((override.get("extras") or {}).get("account_id")
                      or (load_config_safe().get("provider_extras") or {}).get(key, {}).get("account_id") or "")
        base = base.replace("{account_id}", account) if account else ""
    if not base:
        return {"models": [], "note": "no base URL configured for this provider", "source": "none"}
    is_local = key in _LOCAL_PROVIDERS
    headers = {"Content-Type": "application/json"}
    if api_key and not is_local:
        headers["Authorization"] = f"Bearer {api_key}"
    models_path = "/api/tags" if key == "ollama" else "/models"
    try:
        req = urllib.request.Request(f"{base.rstrip('/')}{models_path}", headers=headers)
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode())
        if isinstance(data, dict) and "models" in data and key == "ollama":
            ids = [m.get("name") for m in data["models"] if m.get("name")]
        else:
            ids = [m.get("id") for m in (data.get("data") or data.get("models") or []) if m.get("id")]
        return {"models": sorted(set(ids)), "count": len(ids), "source": "provider"}
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:160]
        note = f"provider list failed ({e.code}) — showing the models.dev catalog"
        fallback = _models_dev_models_for(key)
        return {"models": fallback, "source": "models.dev", "note": note, "detail": detail}
    except Exception as e:  # noqa: BLE001
        fallback = _models_dev_models_for(key)
        return {"models": fallback, "source": "models.dev",
                "note": f"{type(e).__name__}: {str(e)[:120]} — showing the models.dev catalog"}


def _models_dev_models_for(key: str) -> list[str]:
    """models.dev's model ids for a provider (the accurate catalog when
    the provider's own list endpoint fails)."""
    data = models_dev()
    if not isinstance(data, dict) or "error" in data:
        return []
    alias = {"z-ai": "zai", "zhipu": "zai"}
    entry = data.get(key) or data.get(alias.get(key, "")) or {}
    return sorted((entry.get("models") or {}).keys())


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


# 1x1 transparent PNG — the honest "no artwork found" answer for the icon endpoints
# (open item 9): a missing icon is a normal state, and a 404 logged a browser console
# error on every full-list load. The frontend's letter avatars are keyed by provider
# id client-side and are unaffected.
_TRANSPARENT_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108"
    "060000001f15c4890000000a49444154789c63000100000500"
    "010d0a2db40000000049454e44ae426082"
)
_PLACEHOLDER_HEADERS = {"Cache-Control": "public, max-age=300"}  # short: a logo that appears upstream shows on the next reload


def _cached_avatar(cache_key: str, sources: list[str]):
    """Serve an avatar from the workspace cache, fetching the first source that
    answers with an image. No artwork found serves a transparent placeholder —
    never a 404 (a missing icon is a normal state, not an error; open item 9)."""
    import urllib.request

    from fastapi import Response

    cache_dir = _ws() / "cache" / "provider-icons"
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
            kind = _image_type(data) if len(data) > 50 else None
            if kind:
                (cache_dir / f"{cache_key}{kind[0]}").write_bytes(data)
                return Response(data, media_type=kind[1], headers=headers)
        except Exception:  # noqa: BLE001
            continue
    return Response(_TRANSPARENT_PNG, media_type="image/png", headers=_PLACEHOLDER_HEADERS)


def _avatar_sources_github(user: str) -> list[str]:
    """unavatar answers a bare avatar; the GitHub API answers its URL and covers
    the hours unavatar throttles."""
    import urllib.request

    sources = [f"https://unavatar.io/github/{user}?fallback=false"]
    with contextlib.suppress(Exception):
        req = urllib.request.Request(
            f"https://api.github.com/users/{user}",
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            avatar = json.loads(r.read().decode()).get("avatar_url")
        if avatar:
            sources.append(str(avatar))
    return sources


def _avatar_sources_huggingface(user: str) -> list[str]:
    """Community fine-tuners (Sao10K, TheDrummer, Undi95, …) only exist on
    Hugging Face; the user overview names the avatar."""
    import urllib.request

    sources: list[str] = []
    with contextlib.suppress(Exception):
        req = urllib.request.Request(
            f"https://huggingface.co/api/users/{user}/overview", headers={"User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            avatar = json.loads(r.read().decode()).get("avatarUrl")
        if avatar:
            sources.append(avatar if str(avatar).startswith("https://") else f"https://huggingface.co{avatar}")
    return sources


@router.get("/api/console/provider-icon/github/{user}")
def provider_icon_github(user: str):
    """GitHub org/user avatar — for tools that only live on GitHub
    (gobuster/OJ, ffuf/joohoi, …). Same cache, same rules."""
    import re as _re

    usr = str(user or "").strip()
    if not _re.fullmatch(r"[A-Za-z0-9._-]{1,60}", usr):
        from fastapi import Response

        return Response(status_code=404)
    return _cached_avatar(f"github_{usr}", _avatar_sources_github(usr))


@router.get("/api/console/provider-icon/huggingface/{user}")
def provider_icon_huggingface(user: str):
    """Hugging Face user avatar — for model makers that only exist there."""
    import re as _re

    usr = str(user or "").strip()
    if not _re.fullmatch(r"[A-Za-z0-9._-]{1,60}", usr):
        from fastapi import Response

        return Response(status_code=404)
    return _cached_avatar(f"huggingface_{usr}", _avatar_sources_huggingface(usr))


@router.get("/api/console/provider-icon/{domain}")
def provider_icon(domain: str):
    """Provider logo from a cached local copy.

    Field 2026-11-17: logo.clearbit.com is unreachable on this network
    (000) and browser-side favicon fetches were flaky — so the server
    fetches once, caches to the workspace, and serves the bytes. No
    artwork found serves a transparent placeholder, never a 404: a 404
    logged a browser console error on every full-list load (open item 9).
    """
    import re as _re
    import urllib.request

    from fastapi import Response

    dom = str(domain or "").strip().lower()
    if not _re.fullmatch(r"[a-z0-9.-]{2,80}", dom):
        return Response(status_code=404)
    cache_dir = _ws() / "cache" / "provider-icons"
    cache_dir.mkdir(parents=True, exist_ok=True)
    headers = {"Cache-Control": "public, max-age=604800"}
    for ext, media in ((".png", "image/png"), (".svg", "image/svg+xml"), (".ico", "image/vnd.microsoft.icon")):
        cached = cache_dir / f"{dom}{ext}"
        if cached.exists() and cached.stat().st_size > 50:
            return Response(cached.read_bytes(), media_type=media, headers=headers)
    sources = (
        f"https://unavatar.io/{dom}",
        f"https://www.google.com/s2/favicons?domain={dom}&sz=64",
        f"https://icons.duckduckgo.com/ip3/{dom}.ico",
    )
    for src in sources:
        try:
            req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = r.read()
                ctype = r.headers.get_content_type() or "image/png"
            if len(data) > 50:
                head = data[:400].lstrip().lower()
                if data[:8] == b"\x89PNG\r\n\x1a\n":
                    ext, ctype = ".png", "image/png"
                elif data[:4] == b"\x00\x00\x01\x00":
                    ext, ctype = ".ico", "image/vnd.microsoft.icon"
                elif b"<svg" in head or head.startswith(b"<?xml"):
                    ext, ctype = ".svg", "image/svg+xml"
                else:
                    continue  # not an image — try the next source
                (cache_dir / f"{dom}{ext}").write_bytes(data)
                return Response(data, media_type=ctype, headers=headers)
        except Exception:  # noqa: BLE001
            continue
    return Response(_TRANSPARENT_PNG, media_type="image/png", headers=_PLACEHOLDER_HEADERS)


@router.get("/api/console/runtime")
def runtime_get():
    cfg = load_config_safe()
    return {"runtime": _runtime(), "effort": str(cfg.get("model_1_effort") or cfg.get("reasoning_effort") or "medium")}


@router.get("/api/console/model-efforts")
def model_efforts(provider: str = "", model: str = ""):
    """THE EFFORT VALUES THIS MODEL REALLY ACCEPTS (operator 2026-12-02: "some models have
    xhigh, some have max... if you try a call with xhigh to glm it will crash").

    models.dev indexes the WIRE model, not our qualified id (operator 2026-12-03: "it is not
    numes/deepseek/deepseek-v4.1-flash:free, it is the model itself"). The provider comes from
    the request or the config, and a leading `<provider>:` is stripped before the lookup.
    An empty list is honest — models.dev had nothing or could not be reached — and the UI then
    offers the manual levels instead of pretending the model has no switch."""
    cfg = load_config_safe()
    prov = str(provider or cfg.get("provider") or "").strip()
    wire = _wire_model(str(model or cfg.get("model_1") or ""), prov)
    levels: list[str] = []
    with contextlib.suppress(Exception):
        from suijin.server.providers.lib.model_meta import supported_effort_levels
        from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

        # the config provider is a guess; models.dev is organised by VENDOR. Sweep the registry
        # so "glm-5.3-flash" finds zai even when the active provider is something else.
        seen = [prov, *[k for k in PROVIDER_REGISTRY if k != prov]]
        for candidate in seen:
            levels = supported_effort_levels(candidate, wire, cfg)
            if levels:
                prov = candidate
                break
    if levels:
        return {"efforts": levels, "default": levels[len(levels) // 2], "source": "models.dev", "model": wire}
    return {"efforts": [], "default": "", "source": "unavailable", "model": wire,
            "note": "models.dev has no effort list for this model (or was unreachable) — pick a level manually."}


def _effort_for_model(provider: str, model: str, effort: str, cfg: dict) -> str:
    """The effort this model actually accepts (tester bug 2026-12-13): a pick that lands on
    a model whose list refuses the carried effort resets to "" — the model's default —
    instead of persisting an invalid pair. ONE opinion: the session picker and the global
    runtime PATCH both revalidate through here."""
    effort = str(effort or "").strip().lower()
    if not effort:
        return ""
    with contextlib.suppress(Exception):
        from suijin.server.providers.lib.model_meta import supported_effort_levels

        allowed = supported_effort_levels(provider, model, cfg)
        if allowed and effort not in allowed:
            return ""
    return effort


@router.patch("/api/console/runtime")
def runtime_patch(body: dict = Body(default={})):
    """Persist the selected provider/model/effort to config.json — the ONE
    source the snapshot's runtime reads, so the choice reflects everywhere.

    EFFORT IS CHECKED AGAINST THE MODEL (operator 2026-12-02): an effort the model does not
    accept is refused here with the list it does accept, instead of crashing the first call."""
    cfg = load_config_safe()
    provider = str(body.get("providerId") or "").strip()
    model = str(body.get("model") or "").strip()
    effort = str(body.get("effort") or "").strip().lower()
    if effort:
        target_provider = provider or str(cfg.get("provider") or "")
        target_model = model or str(cfg.get("model_1") or _active_model_id(cfg))
        with contextlib.suppress(Exception):
            from suijin.server.providers.lib.model_meta import supported_effort_levels

            allowed = supported_effort_levels(target_provider, target_model, cfg)
            if allowed and effort not in allowed:
                return JSONResponse(
                    {"error": f"{target_model} accepts {', '.join(allowed)} — not {effort}."},
                    status_code=400,
                )
    if provider:
        cfg["provider"] = "zai" if provider == "z-ai" else provider
    if model:
        key = "zai_model" if provider in ("z-ai", "zai") else f"{provider}_model"
        cfg[key] = model
        cfg["model_1"] = model  # the leader/primary — reflects everywhere
        # THE MODEL CHANGED → the carried effort must be the NEW model's (the same tester
        # bug the session picker fixed): a level it refuses resets to the default instead
        # of persisting an invalid pair.
        target_provider = str(cfg.get("provider") or "")
        cfg["model_1_effort"] = _effort_for_model(target_provider, model, str(cfg.get("model_1_effort") or ""), cfg)
    if effort:
        cfg["model_1_effort"] = effort  # what m1 runs at; the hero writes here
    routing = dict(cfg.get("model_routing") or {})
    if effort and model:
        routing["planner"] = model
        cfg["model_routing"] = routing
    with contextlib.suppress(OSError):
        import json as _json

        from suijin.modules.platform.lib.config_loader import CONFIG_PATH

        CONFIG_PATH.write_text(_json.dumps(cfg, indent=2))
    # The reader caches for 30s: answer with what was just written, never with what was cached before.
    _runtime_cache.update(value=None, at=0.0)
    return {"ok": True, "runtime": _runtime(), "effort": str(cfg.get("model_1_effort") or cfg.get("reasoning_effort") or "medium")}


@router.get("/api/console/provider-override/{key}")
def provider_override_get(key: str):
    from suijin.server.providers.lib import provider_override as _get

    return {"key": key, "override": _get(key)}


@router.put("/api/console/provider-override/{key}")
def provider_override_put(key: str, body: dict = Body(default={})):
    """Save the REAL request-config JSON for a provider — the engine
    merges it verbatim into every call (validated before storing)."""
    from suijin.server.providers.lib import save_provider_override

    ov = body.get("override")
    if not isinstance(ov, dict):
        return JSONResponse({"error": "override must be an object"}, status_code=400)
    base = str(ov.get("baseUrl") or "").strip()
    if base and not base.startswith(("http://", "https://")):
        return JSONResponse({"error": "baseUrl must be http(s)"}, status_code=400)
    auth = ov.get("auth")
    if auth is not None and not isinstance(auth, dict):
        return JSONResponse({"error": "auth must be an object"}, status_code=400)
    for field in ("query", "body", "paths", "modelMapping"):
        v = ov.get(field)
        if v is not None and not isinstance(v, dict):
            return JSONResponse({"error": f"{field} must be an object"}, status_code=400)
    save_provider_override(key, ov)
    return {"ok": True, "key": key, "override": ov}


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
    cfg = load_config_safe()
    api_key = _key_value_for(key, spec.key_envs[0] if spec.key_envs else "", ov)
    if not api_key and key not in _LOCAL_PROVIDERS:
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
            spec = replace(spec, base_url=spec.base_url.replace("{account_id}", account))
        url, headers, payload, wire_model = _merged_request(
            spec, cfg, model, [{"role": "user", "content": "ping"}], max_tokens, 0.2, api_key)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "status": None, "error": f"{type(e).__name__}: {str(e)[:160]}"}
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode())
        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        return {"ok": True, "status": 200, "url": url,
                "reply": str(msg.get("content") or msg.get("reasoning_content") or msg.get("reasoning") or "(empty)")[:200],
                "model": wire_model}
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")[:300]
        return {"ok": False, "status": e.code, "url": url, "error": raw}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "status": None, "url": url, "error": f"{type(e).__name__}: {str(e)[:200]}"}


@router.post("/api/console/provider-override/{key}/test")
def provider_override_test(key: str, body: dict = Body(default={})):
    """Fire a REAL 1-token call through the stored (or inline) override —
    the operator sees the raw response or the raw error."""
    ov = body.get("override")
    if isinstance(ov, dict) and ov:
        from suijin.server.providers.lib import save_provider_override as _save

        _save(key, ov)
    return _ping_provider(key, ov if isinstance(ov, dict) else None,
                          str(body.get("model") or ""))


@router.post("/api/console/providers/{key}/verify")
def provider_verify(key: str):
    """Diagnostics honesty: what a provider ACTUALLY does right now. The
    result is persisted (5 min TTL) so doctor/providers reflect it."""
    result = _ping_provider(key)
    # store under BOTH the display id the UI sends ("z-ai") and the registry
    # key the ping normalized to ("zai") — lookups use the display id.
    _store_verify_result(key, result)
    normalized = {"z-ai": "zai", "zhipu": "zai"}.get(key)
    if normalized and normalized != key:
        _store_verify_result(normalized, result)
    return result


_available_models_cache: dict = {"at": 0.0, "models": [], "providers": []}


# Model makers with no vector logo in the picker's artwork table get their site
# icon or avatar instead. Keys are the vendor half of a "vendor/model" id, or a
# connection provider key. Values are public websites — extend as new makers
# appear in the model list; nothing here is engagement data.
_MAKER_SITES: dict[str, str] = {
    "numes": "numes.ai",
    "sakana": "sakana.ai",
    "nousresearch": "nousresearch.com",
    "reflection": "reflection.ai",
    "thinkingmachines": "thinkingmachines.ai",
    "inclusionai": "inclusion.ai",
    "moondream": "moondream.ai",
    "inference-net": "inference.net",
    "kt": "tokenfactory.kt.com",
    "mancer": "mancer.tech",
    "morph": "morphllm.com",
    "particle-ai": "particle.ai",
    "perceptron": "perceptron.inc",
    "relace": "relace.ai",
    "scaledown": "scaledown.ai",
    "nex-agi": "nex-agi.cn",
    "prism-ml": "prism.ml",
    "aion-labs": "www.aionlabs.ai",
}
_MAKER_AVATARS: dict[str, tuple[str, str]] = {
    "sao10k": ("huggingface", "sao10k"),
    "thedrummer": ("huggingface", "thedrummer"),
    "undi95": ("huggingface", "undi95"),
    "dealignai": ("huggingface", "dealignai"),
    "gryphe": ("huggingface", "gryphe"),
    "anthracite-org": ("github", "anthracite-org"),
    "cognitivecomputations": ("github", "cognitivecomputations"),
    "motif-technologies": ("github", "motif-technologies"),
    "uniboshi": ("github", "uniboshi"),
    "elorian": ("github", "elorian"),
    "rekaai": ("github", "reka-ai"),  # its site has no favicon any source can find
}


def _maker_icon_urls() -> dict[str, str]:
    """maker → icon URL for every maker in the tables above (no network here;
    the icon route fetches once and caches)."""
    urls = {maker: f"/api/console/provider-icon/{domain}" for maker, domain in _MAKER_SITES.items()}
    for maker, (site, user) in _MAKER_AVATARS.items():
        urls[maker] = f"/api/console/provider-icon/{site}/{user}"
    return urls


@router.get("/api/console/available-models")
def available_models():
    """Every model from every CONFIGURED provider — values are
    'provider:model' so a pick routes there; cached 5 minutes. `icons` maps a
    model maker to its site icon when the picker has no vector logo for it."""
    import time as _t

    if _available_models_cache["models"] and _t.time() - _available_models_cache["at"] < 300:
        return {
            "models": _available_models_cache["models"],
            "providers": _available_models_cache["providers"],
            "cached": True,
            "icons": _maker_icon_urls(),
        }
    catalog = provider_catalog()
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
        ids = _provider_model_ids(key)
        complete = complete and bool(ids)
        listings[key] = ids
        for mid in ids:
            models.append(
                {"value": f"{key}:{mid}", "label": mid, "provider": key, "providerLabel": label, "supported": True}
            )
    if complete:
        _available_models_cache.update(at=_t.time(), models=models, providers=providers)
    with contextlib.suppress(Exception):
        from suijin.server.tools.lib.model_routing import remember_model_owners

        known = {key: ids for key, ids in listings.items() if ids}
        if known:
            # even from an incomplete listing: what IS known is worth recording (a bare model id
            # is routed to the provider that lists it)
            remember_model_owners(known)
    return {"models": models, "providers": providers, "cached": False, "icons": _maker_icon_urls()}


def _provider_model_ids(key: str) -> list[str]:
    """Cached live list for one provider; falls back to models.dev."""
    import time as _t

    cache = getattr(_provider_model_ids, "_cache", None)
    if cache is None:
        cache = {}
        _provider_model_ids._cache = cache
    entry = cache.setdefault(key, {"at": 0.0, "ids": []})
    if entry["ids"] and _t.time() - entry["at"] < 300:
        return entry["ids"]
    ids: list[str] = []
    with contextlib.suppress(Exception):
        from suijin.server.providers.lib import provider_override

        ov = provider_override(key) or {}
        import urllib.request

        catalog = provider_catalog()
        spec_entry = next((p for p in catalog["providers"] if p["key"] == key), None)
        base = str(ov.get("baseUrl") or (spec_entry or {}).get("baseUrl") or "")
        if "{account_id}" in base:
            account = str((ov.get("extras") or {}).get("account_id") or
                          (load_config_safe().get("provider_extras") or {}).get(key, {}).get("account_id") or "")
            base = base.replace("{account_id}", account) if account else ""
        if base.startswith(("http://", "https://")):
            key_env = (spec_entry or {}).get("keyEnv") or ""
            api_key = _key_value_for(key, key_env, ov)
            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            path = "/api/tags" if key == "ollama" else "/models"
            req = urllib.request.Request(f"{base.rstrip('/')}{path}", headers=headers)
            with urllib.request.urlopen(req, timeout=6) as r:
                data = json.loads(r.read().decode())
            if key == "ollama":
                ids = [m.get("name") for m in data.get("models", []) if m.get("name")]
            else:
                ids = [m.get("id") for m in (data.get("data") or data.get("models") or []) if m.get("id")]
    if not ids:
        ids = _models_dev_models_for(key)
    entry.update(at=_t.time(), ids=sorted(set(str(i) for i in ids if i))[:300])
    return entry["ids"]


