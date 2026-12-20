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

import contextlib
import json
import logging
import re
import sys
import threading
import time
from collections import deque
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from suijin.server.web import ops_common

logger = logging.getLogger(__name__)

#: the facade's own router. Domain modules call ``_facade`` for the shared core
#: and STATE; ``_facade`` is this very module object once it finishes loading,
#: so a test that patches ``console_api._ws`` is seen by every domain.
_facade = None  # type: ignore[assignment]

_own_router = APIRouter()

#: The star-import surface the domain modules read (console/<domain>.py). A
#: star import skips underscore names without __all__, and the domains use the
#: shared helpers and constants (_ws, _eng_dir, _SEARCH_SNIPPET_CHARS …) by
#: their real names. Computed at the END of the module (see __all__ there).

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




def _swarm_db() -> Path:
    return _ws() / "swarm" / "swarm.db"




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










#: A display name's mechanical cap (was TITLE_CAP; the semantic trimming is gone).
TITLE_CAP = 200




from suijin.server.platform.lib.swallow import now_iso as _now_iso_ms  # ONE stamp format (rule 4)


def _now_iso() -> str:
    return _now_iso_ms(ms=True)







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




DESKTOP_DIR = Path.home() / "Desktop"






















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




_TARGET_RE = re.compile(
    r"(?i)\b((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24})(?::(\d{2,5}))?\b"
)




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




_MODE_TAGS = {"vdp": "VDP", "bbp": "BBP", "pentest": "PT", "ctf": "CTF"}
_STOP_WORDS = {"hunt", "recon", "reconnaissance", "scan", "engagement", "bug", "bounty", "pentest",
               "start", "run", "the", "a", "an", "for", "of", "and", "on", "in", "with", "target", "look", "check"}
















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
    # STARTING IS THE BACKEND'S FACT, NOT A TIMER (operator 2026-12-18): a spawn in flight
    # (naming call, box start, agent boot) is known here - the UI no longer guesses from the
    # session's age and drops to "idle" mid-start when it runs past an arbitrary window.
    starting = session in _inflight_hunts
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
    title = name or session.replace("-", " ")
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
        "starting": starting,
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












_runtime_cache: dict = {"value": None, "at": 0.0}


def _runtime() -> dict | None:
    """The model that runs this engagement: {providerId, model} from the
    operator config (z-ai + glm-5.3 on this box). Cached 30s."""
    import time as _t

    if _runtime_cache["value"] and _t.time() - _runtime_cache["at"] < 30:
        return _runtime_cache["value"]
    with contextlib.suppress(Exception):
        from suijin.server.platform.lib.config_loader import load_config

        cfg = load_config() or {}
        # NO INVENTED PROVIDER (operator 2026-12-20: the old `or "z-ai"` default made an
        # uncoherent config report Z.ai for a SubQ model - the chip's wrong icon was the
        # backend lying). An unknown provider is "" and the model routes at call time.
        provider = str(cfg.get("provider") or "").lower()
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








def load_config_safe() -> dict:
    with contextlib.suppress(Exception):
        from suijin.server.platform.lib.config_loader import load_config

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








_messages_cache: dict[str, tuple[tuple[int, int], list[dict]]] = {}
_messages_lock = threading.Lock()






# ── host/backend handshake ───────────────────────────────────────

_CAPS = ["sessions", "workflows", "workflow-engine", "schedules", "approvals", "events",
         "workspaces", "artifacts", "model-connections", "provider-relay",
         "process-controls", "operator-services", "learning"]












# ── dashboard / scans / findings ─────────────────────────────────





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






































# ── engagements ──────────────────────────────────────────────────










# ── console sessions (= swarms) ──────────────────────────────────








# ── chat search (operator 2026-12-13): find a chat by title or by words INSIDE it ──────────

_SEARCH_SNIPPET_CHARS = 180
_SEARCH_JOURNAL_BYTES = 1_000_000
_SEARCH_LIMIT_CAP = 50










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












# ── chat mode: the operator's conversation with Suijin ─────────────────────────────────────
# A chat session runs conversation turns (suijin/server/web/chat_operator.py) and never spawns a
# hunt. One turn per session at a time; a message that arrives meanwhile is read before the next
# step of the running turn, or starts the next one.

_chat_catalog_cache: dict = {"at": 0.0, "text": ""}
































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




_REPO_ROOT = Path(__file__).resolve().parents[3]  # …/suijin/server/web/console_api.py → repo root








_VENDOR_ALIASES = {"zhipu": "zai"}  # vendor names normalization alone can't derive (memory: zhipu IS Z.ai)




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
        from suijin.server.platform.lib.config_loader import load_config

        cfg = load_config() or {}
        provider = str(cfg.get("provider") or "").strip()
        # never prefix what already carries its provider (the double "numes:numes:" call)
        if provider and not raw.startswith(f"{provider}:"):
            return f"{provider}:{raw}"
    return wire






























































# ── providers / models ───────────────────────────────────────────






# Last real verify result per provider (Check again / Verify all). WITHOUT this
# the ping result was thrown away and every doctor/providers call recomputed
# "untested" — clicking Check again could never change anything. TTL 5 min.
_verify_results: dict[str, dict] = {}
_VERIFY_TTL_S = 300.0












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
    # COMPACTION, OPERATOR-TUNABLE (2026-12-16): read by compact.resolve_settings at call time.
    {"key": "compaction_trigger_chars", "label": "Compaction threshold (chars)", "description": "History size that triggers compaction.", "kind": "number", "default": 128000, "group": "models"},
    {"key": "compaction_summary_max_tokens", "label": "Max summary length (tokens)", "description": "The cap told to the summariser.", "kind": "number", "default": 1024, "group": "models"},
    {"key": "compaction_keep_recent", "label": "Messages kept after compaction", "description": "The tail kept verbatim.", "kind": "number", "default": 5, "group": "models"},
    {"key": "box_idle_seconds", "label": "Box idle sleep (seconds)", "description": "A box sleeps after this long unused; the next action wakes it.", "kind": "number", "default": 3600, "group": "swarm"},
]
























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




# tool name → (owning pack dir, description), built from module + addon
# manifests (cached). Pack tools appear on the Tools page with icons.
_pack_tools_cache: dict[str, tuple[str, str]] | None = None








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










# ── skills (the REAL workspace skill library) ────────────────────

_SKILL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")


def _skills_root() -> Path:
    with contextlib.suppress(Exception):
        from suijin.server.platform.lib.workspace import WORKSPACE_DIR

        return Path(WORKSPACE_DIR) / "skills"
    return Path.home() / ".suijin" / "config" / "skills"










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






















# ── project metadata (home suggestions) ──────────────────────────




# ── live page feed ───────────────────────────────────────────────




# ── doctor / tools / misc surfaces ───────────────────────────────












# ── memory graph (the librarian's knowledge map) ─────────────────

_PRIVATE_IP = re.compile(r"^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|0\.0\.0\.0|::1)", re.I)
_INTERNAL_NAMES = ("localhost", "local", "host.docker", ".local", ".corp", ".internal", ".lan")
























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


@_own_router.get("/api/console/provider-catalog")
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









# ── domain modules: re-exported so every name keeps ONE home for callers ──


# ── router assembly: this module's routes + every domain's (console/__init__) ──
_facade = sys.modules[__name__]
from suijin.server.web.console import build_router as _build_router  # noqa: E402

router = _build_router(_own_router)

# ── domain re-exports: every moved name keeps ONE home for callers ──
# (after assembly: the domains import this facade at load, so they must
# load only once it is complete)
def _reexport_domains() -> None:
    """Every moved name, taken from its new home (a name a domain names but
    does not define is skipped here and re-exported by the domain that does:
    two passes settle any cross-domain mention)."""
    import importlib

    from suijin.server.web.console import DOMAINS

    modules = [importlib.import_module(f"suijin.server.web.console.{d}") for d in DOMAINS]
    for _pass in range(2):
        for _module in modules:
            for _name in getattr(_module, "__all__", ()):
                if hasattr(_module, _name):
                    globals()[_name] = getattr(_module, _name)


_reexport_domains()

__all__ = sorted(
    name for name in dir()
    if not name.startswith("__") and name not in ("_facade", "router", "_own_router", "_build_router")
)
