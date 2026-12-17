"""console_api · addressing — moved out of misc_routes, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException  # noqa: F401
from fastapi.responses import JSONResponse  # noqa: F401

import suijin.server.web.console_api as _facade  # the shared core + state

router = APIRouter()  # this domain's routes; assembled into the console router

def _swarm_names() -> list[str]:
    """Live sessions only: a swarm lists while its agents heartbeat.
    Stopped/deleted swarms drop off (their history stays in engagements)."""
    conn = _facade._db()
    if not conn:
        return []
    try:
        now = _facade.time.time()
        rows = conn.execute(
            "SELECT DISTINCT COALESCE(swarm,'default') FROM agents "
            "WHERE last_heartbeat > ?", (now - 90,)
        ).fetchall()
        return sorted({(r[0] or "default") for r in rows})
    finally:
        conn.close()

def _target_from_text(text: str) -> str:
    """The host a session is about — explicit `target` first, else the typed
    mission. Auto target folders key off this; no manual setup."""
    match = _facade._TARGET_RE.search(str(text or ""))
    if not match:
        return ""
    host = match.group(1).lower().rstrip(".")
    port = match.group(2)
    return f"{host}:{port}" if port else host

def _target_for_meta(meta: dict, session: str = "") -> str:
    """AUTO TARGET FOLDERS: explicit target -> mission text -> slug.
    The sidebar groups sessions by this; the operator never creates a folder."""
    # An explicit target is the operator's label — often a PROGRAM name
    # ("Absolute"), not a host. Use it verbatim; only parse hits out of the
    # mission text when no explicit target was stored.
    explicit = str(meta.get("target") or meta.get("scope") or "").strip()
    if explicit:
        return _facade._brand_label(explicit)
    target = (
        _facade._brand_label(_facade._target_from_text(meta.get("description") or ""))
        or _facade._brand_label(_facade._target_from_text(meta.get("name") or ""))
    )
    if not target:
        slug = _facade.re.sub(r"^\d{8}_\d{6}_", "", session)
        target = slug.replace("__", "-").replace("_", "-").strip("-") or session
    return target

def _program_from_text(text: str) -> str:
    """A bare program word directly before a hunt verb names the engagement ("immutable hunt"
    → immutable). A generic word elsewhere does not (operator 2026-12-04)."""
    match = _facade.re.search(r"\b([A-Za-z0-9][A-Za-z0-9.-]{1,40})\s+(?:hunt|recon|reconnaissance|scan|engagement|pentest|bug\s*bounty|bounty)\b",
                      str(text or ""), _facade.re.I)
    return match.group(1).lower().strip(".-") if match else ""

def _next_hunt_number(home: str, mode: str) -> int:
    """The next free number for this program and tag. Counted from the live swarms and the
    engagement archive; a deleted hunt frees its number."""
    taken = 0
    with _facade.contextlib.suppress(Exception):
        from suijin.server.swarm import registry as _reg

        ids = [str(row.get("id") or "") for row in _reg.list_swarms()]
        legacy = [p.name for p in (_facade._ws() / "engagements").glob("*") if p.is_dir()]
        for sid in ids + legacy:
            meta = _facade._session_engagement_meta(sid)
            if str(meta.get("target") or "").strip().lower() == str(home or "").strip().lower() and str(meta.get("mode") or "").strip().lower() == str(mode or "").lower():
                taken += 1
    return taken + 1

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

def _context_window() -> int:
    """The active model's context window, fetched from models.dev (operator 2026-12-03: "make
    sure context window is also remote fetched"). The old call used a function that does not
    exist and fell back to a hardcoded 200k for every model."""
    cfg = _facade.load_config_safe()
    provider = str(cfg.get("provider") or "")
    model = _facade._wire_model(str(cfg.get("model_1") or cfg.get("final_model_id") or ""), provider)
    if model:
        with _facade.contextlib.suppress(Exception):
            from suijin.server.providers.lib.model_meta import resolve_context_window
            from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

            for candidate in [provider, *[k for k in PROVIDER_REGISTRY if k != provider]]:
                window = int(resolve_context_window(candidate, model, cfg) or 0)
                if window:
                    return window
    return 0

def _merged_groups(fs: list[dict]) -> list[dict]:
    """Merge findings by fingerprint — the same flaw reported by several
    agents is ONE finding with N occurrences (the board must not show
    five copies of EXP-001)."""
    merged: dict[str, dict] = {}
    order: list[str] = []
    for f in fs:
        g = _facade._finding_group(f)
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

def _mission_with_settings(session: str, text: str | None = None) -> str:
    """The mission an agent of this session works toward, with the engagement settings appended.
    The whole text from engagement.json (`description`) unless a text is given: the display title
    is short, and must never shorten the mission (2026-11-28)."""
    meta = _facade._session_engagement_meta(session)
    title = str(text or "").strip() or str(meta.get("description") or meta.get("name") or "").strip() or session
    permissions = str(meta.get("permissions") or "exploitation").lower()
    mode = str(meta.get("mode") or "vdp").lower()
    files = [str(f) for f in (meta.get("files") or [])]
    inbox = _facade._eng_dir(session) / "inbox"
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

def _record_mission(session: str, mission: str) -> None:
    """The mission is the engagement's first record: what the operator asked for, in their words —
    on the page, and still there after a restart (the "Engagement started" line lives in memory).
    Once: a hunt that is respawned does not repeat it."""
    mission = str(mission or "").strip()
    if not mission:
        return
    with _facade.contextlib.suppress(Exception):
        from suijin.server.agent.lib.event_log import EventLog

        path = _facade._eng_dir(session) / "events.jsonl"
        if any(record.get("mission") for record in _facade._journal_tail(path)):
            return
        log = EventLog(path)
        try:
            log.append("user.message", content=mission[:8000], author="operator", mission=True)
        finally:
            log.close()

def _registrable(host: str) -> str:
    """Crude registrable domain: last two labels, three for co.uk style."""
    labels = [x for x in host.split(".") if x]
    if len(labels) >= 3 and labels[-2] in ("co", "com", "org", "net", "gov", "edu", "ac") and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:]) if len(labels) > 2 else host

__all__ = ['_brand_label', '_classify_request', '_context_window', '_merged_groups', '_mission_with_settings', '_next_hunt_number', '_program_from_text', '_record_mission', '_registrable', '_swarm_names', '_target_for_meta', '_target_from_text']
