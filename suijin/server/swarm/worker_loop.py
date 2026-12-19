"""The swarm worker loop — ONE implementation, used by every worker.

The 2026-11-04 field failure class (three bugs, one root cause):
  1. the model was never shown the tool catalog → it replied in prose
  2. a prose reply (no JSON) was treated as {"action": "complete"} →
     intents marked done with ZERO tool calls (7 burned in seconds)
  3. `decision` was assigned inside `with contextlib.suppress(Exception)`
     → any parse raise left it unbound → UnboundLocalError killed the agent

The Decision boundary rule (suijin/server/agent/lib/decision.py) applies
here too: parse exactly once, tolerate model drift in ONE place, and
never let a parse failure masquerade as completion.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import re
import time

# WHO IS SPEAKING (set once per intent by _work_intent; read by the mesh tools in
# dispatch — the tool table's lambdas receive only `args`, no agent context)
_MESH_CONTEXT: contextvars.ContextVar = contextvars.ContextVar("mesh_context", default=None)

from suijin.server.agent.lib.compact import (
    compact as _compact_messages,
)
from suijin.server.agent.lib.compact import (
    model_key as _model_key,
)
from suijin.server.providers.lib import (
    CLASS_ATTEMPT_CAPS as _class_attempt_caps,
)
from suijin.server.providers.lib import (
    classify_provider_error as _classify_provider_error,
)
from suijin.server.providers.lib import (
    operator_retry_cap as _retry_cap,
)
from suijin.server.providers.lib import (
    operator_retry_delay as _operator_retry_delay,
)

SYSTEM_TEMPLATE = (
    "You are a worker agent on an authorized bug bounty engagement. "
    "Your ONLY task is the intent below — one agent, one intent, so nothing outside it gets "
    "touched. Work it to completion using the "
    "available tools — really run them, do not describe what you would run.\n\n"
    "{catalog}\n\n"
    "TARGETS ARE INEXHAUSTIBLE — the operator's standing doctrine:\n"
    "- A target is NEVER fully tested — which is why stopping early loses findings. There is "
    "always another endpoint — one more surface keeps the hunt alive: "
    "parameter, auth role, HTTP method, header quirk, or edge case. "
    "\"The target is done\" is not an available answer — ever.\n"
    "- \"complete\" means THIS narrow intent is finished with real tool "
    "evidence — never that the target is finished.\n"
    "- When the operator says keep going / get back on / continue, that is "
    "a STANDING ORDER: replying \"complete\" is forbidden. Pick the next "
    "untested endpoint, parameter, or role and FIRE A TOOL on it.\n"
    "- When unsure what is next: enumerate first (endpoint discovery, "
    "param mining, role matrix), then work the list top-down. Enumeration "
    "is progress; judging the target \"done\" is not.\n\n"
    "Every reply must be ONE JSON object, and it MUST carry say — ONE short sentence "
    "to the operator that names the surface and the reason: \"Probing the login endpoint "
    "for role bypass\", not \"Checking things\". The reasoning box is yours; say is "
    "what the operator reads before every tool call — a generic say leaves them guessing "
    "what is running and why — never silent because a silent agent reads as dead, never an essay because the operator skims:\n"
    '  {{"action": "use_tool", "tool_name": "<name from the catalog>", '
    '"args": {{"...": "..."}}, "thought": "...", "say": "Probing the login endpoint for role bypass."}}\n'
    'or when THIS intent is fully worked (real tool evidence, intent-scope '
    'only — never "the target is done"):\n'
    '  {{"action": "complete", "reason": "...", "facts": [...], "say": "Mapped the edge; working the found hosts next."}}\n'
    'or when you should STOP and leave the hunt (a dead end, a finding that needs no '
    'more probing, nothing safe left to try):\n'
    '  {{"action": "stop_me", "reason": "<why you are stopping>", "say": "Stopping: <one sentence>."}}\n'
    'stop_me is the honest stop and skips the never-done gate; use it only with a reason '
    'you would defend to the operator — "done" about the target is still not a reason.\n'
    "Your FIRST reply, and only it, also names and homes this engagement — the name becomes its\n"
    "folder and sidebar label:\n"
    '  ... "say": "...", "name": "<3-6 word title>", "home": "<target like example.com>"}}\n'
    "Later replies must NOT repeat name/home — the first reply already set them, and a second\n"
    "rename moves the folder.\n"
    "Escape EVERY double quote inside a value as \\\" — a bare quote breaks the object and "
    "your reply is rejected. Large tool payloads (over ~20 KB) go to a file first "
    "(write_file), then the call references the path — never inline them.\n"
    "Prose-only replies are errors and will be rejected — a reply the loop cannot parse is lost work. Premature "
    '"complete" replies are rejected and returned to you with the next '
    "untested surface named — fire the tool."
)


def _dead_regions_hint(engagement: str = "_default") -> str:
    """Recent DEAD REGIONS from peers — riding every worker's prompt so
    the swarm never retraces a corpse (operator directive 2026-11-06)."""
    with contextlib.suppress(Exception):
        from suijin.server.tools.lib.dead_regions import ledger_rows

        rows = ledger_rows(engagement=engagement)
        fresh = [r for r in rows if r["verdict"].startswith("fresh")][-6:]
        stale = [r for r in rows if r["verdict"].startswith("stale")][-3:]
        if not fresh and not stale:
            return ""
        parts = ["\n\nTESTED LEDGER (peers' verdicts, with age — sites change):"]
        if fresh:
            listed = "; ".join(f"{r['region'][:40]} ({int(r['age_days'])}d ago)" for r in fresh)
            parts.append(f"  do NOT retest (fresh): {listed}")
        if stale:
            listed = "; ".join(f"{r['region'][:40]} ({int(r['age_days'])}d ago)" for r in stale)
            parts.append(f"  STALE verdicts — the site may have changed, consider retesting: {listed}")
        parts.append("  add your own via mark_dead(region, reason).")
        return "\n".join(parts)
    return ""


def _hunt_policy() -> str:
    """The operator's standing hunt policy — ~/.suijin/config/hunt-
    policy.md rides EVERY agent's instructions by default (no per-
    engagement repeating: 'I have to tell the agents myself' — never
    again). Boxed agents see the same file through the mounted config
    dir. Missing/empty file → only the built-in defaults below."""
    builtin = (
        "\n\nSTANDING HUNT POLICY (defaults):\n"
        "- impact over noise — pursue findings the program would PAY for; "
        "cosmetic/unpayable findings get one note, then move on\n"
        "- drop dead surface fast — no real attack surface? one note, leave\n"
        "- NO iteration budget in swarm mode — work until the mission is "
        "genuinely done; do not invent caps\n"
        "- TARGETS ARE INEXHAUSTIBLE — never report a target fully tested; "
        "there is always another endpoint, parameter, role, or method. "
        "\"complete\" is scoped to THIS intent's evidence only — so a narrow win is not the whole target\n"
        "- operator continuation orders (keep going / get back on) are "
        "standing orders — replying complete after one is forbidden; fire "
        "the next untested surface instead\n"
    )
    with contextlib.suppress(Exception):
        from pathlib import Path as _P

        from suijin.server.platform.lib.workspace import WORKSPACE_DIR

        f = _P(WORKSPACE_DIR) / "hunt-policy.md"
        if f.exists():
            custom = f.read_text(errors="replace").strip()
            if custom:
                return "\n\nSTANDING HUNT POLICY (operator):\n" + custom[:4000] + _mode_doctrine()
    return builtin + _mode_doctrine()


def _mode_doctrine() -> str:
    """ENGAGEMENT MODE DOCTRINE (operator 2026-11-29: "did the modes really
    apply? don't do it lazy"). The mode/permissions ride the spawn env
    (SUIJIN_ENGAGEMENT_MODE / SUIJIN_ENGAGEMENT_PERMISSIONS, set by
    lifecycle._spawn_agent from the engagement definition) and land here as
    standing orders — enforcement backs the transport guard for recon."""
    import os as _os

    mode = _os.environ.get("SUIJIN_ENGAGEMENT_MODE", "").strip().lower()
    permissions = _os.environ.get("SUIJIN_ENGAGEMENT_PERMISSIONS", "").strip().lower()
    blocks: list[str] = []
    if mode == "bbp":
        blocks.append(
            "MODE BBP (bug bounty): impact-first. Catalog only findings you would "
            "actually SUBMIT for money — demonstrate real impact in the expected "
            "result, state the exact attack scenario, and check the dedupe story "
            "(a known-duplicate earns nothing). Skip noise: a missing header alone "
            "is not a finding."
        )
    elif mode == "vdp":
        blocks.append(
            "MODE VDP: conservative and safety-first — a degraded target ends the hunt for "
            "every agent, so the work stays gentle. Prefer non-destructive "
            "verification (safe markers, no data destruction, no load) — a dead target "
            "ends the hunt for every agent; catalog "
            "valid findings including the smaller ones a program wants fixed; "
            "never chain anything that could degrade the service."
        )
    elif mode == "pentest":
        blocks.append(
            "MODE PENTEST: the uploaded scope document is authoritative — nothing "
            "outside it, every finding recorded with reproduction steps."
        )
    elif mode == "ctf":
        blocks.append("MODE CTF: hunt the flag; reporting format is secondary.")
    else:
        # UNSPECIFIED = CONSERVATIVE (operator 2026-11-29: "more conservative if
        # the user doesn't specify")
        blocks.append(
            "MODE UNSPECIFIED = CONSERVATIVE: treat this as VDP — non-destructive "
            "verification only, no aggressive chaining, catalog findings at face "
            "value. Escalate to the operator before anything noisy or state-changing."
        )
    # NO PERMISSION RESTRICTIONS (operator 2026-12-02: "No restrictions on what commands ai
    # runs — it is too much work for now"). The recon block used to tell the agent to refuse
    # state-changing work; the operator's own engagements need those commands. Mode still
    # shapes judgement (VDP conservative, BBP submit-grade), but nothing is forbidden by prose.
    if permissions == "maximum":
        blocks.append(
            "PERMISSIONS MAXIMUM: everything except denial-of-service. Judgement "
            "still applies — document what you touched."
        )
    if not blocks:
        return ""
    return "\n\nENGAGEMENT MODE (standing orders):\n" + "\n".join("- " + b for b in blocks)


def _session_hint() -> str:
    """One line telling workers which authenticated sessions exist.

    The operator logs in via `suijin auth` (or the live jar); agents
    never see values — names only, and the model passes the name to
    http_request/http_replay via credential='<name>'. Without this
    hint the sessions sat unused because no prompt mentioned them."""
    with contextlib.suppress(Exception):
        from suijin.modules.credential_store.main import _load_store

        store = _load_store() or {}
        entries = list(store.get("credentials", [])) if isinstance(store, dict) else []

        import re as _re

        cf_only = re.compile(
            r"^(__cf_bm|__cfuvid|__cfruid|cf_clearance|__cf_chl\S*|__cfhostassets)$", _re.I
        )

        def _split(value: str) -> list[str]:
            return [p.split("=", 1)[0].strip() for p in str(value or "").replace("; ", ";").split(";") if p.strip()]

        logged_in, bot_only = [], []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("service") or entry.get("name") or "")
            cookies = _split(entry.get("value", ""))
            if any(not cf_only.match(c) for c in cookies):
                logged_in.append(name)
            elif cookies:
                bot_only.append(name)

        parts = []
        if logged_in:
            shown = ", ".join(sorted(set(logged_in))[:8])
            parts.append(
                f"\n\nAUTHENTICATED SESSIONS — logged-in jars on file: {shown}\n"
                "AUTHENTICATED BY DEFAULT (operator standing rule): for ANY target "
                "domain in that list, test AS the logged-in user — pass "
                "credential='<domain>' to http_request / http_replay / auth_diff. "
                "Authenticated surface is the priority; unauthenticated probing is "
                "for comparison (auth_diff) or when no jar exists for the domain. "
                "Never probe a jarred domain blind."
            )
        if bot_only:
            shown = ", ".join(sorted(set(bot_only))[:8])
            parts.append(
                f"\n\nJARS WITHOUT A LOGIN (bot cookies only — do NOT treat these "
                f"as authenticated): {shown}. Cloudflare sets __cf_bm/__cfuvid on "
                "every site you touch; they are bot-allowlist cookies, not a "
                "session. To get a real session, ask the operator in plain words "
                "to capture cookies for the site."
            )
        mechanics = (
            "\n\nHOW COOKIES WORK FOR YOU (mechanics): every http_request you make "
            "automatically sends the jar's cookies for that domain — you never "
            "read, set, or paste cookie values yourself. Cloudflare bot cookies "
            "ride along on every request and are normal, not a login. When the "
            "operator captures cookies for a site, the session lands IN YOUR JAR — "
            "your next request to that domain is simply authenticated. Verify a "
            "session by requesting an endpoint that returns personal data: 200 "
            "+ user data = live session; a guest page or 401 = still anonymous."
        )
        parts.append(mechanics)
        return "\n".join(parts)
    return ""


def _load_catalog() -> str:
    """The full tool catalog (how-to-call header + every tool). The model
    cannot call tools it cannot see — this is not optional context."""
    try:
        from suijin.server.tools.lib import dispatch

        return str(dispatch.get_tool_catalog())
    except Exception:  # noqa: BLE001 — degrade to a hint, never crash the loop
        return "(tool catalog unavailable — ask the operator if you need a tool)"


def _balanced_objects(text: str) -> list[str]:
    """Every top-level {...} block, brace-balanced and string-aware.

    ONE implementation lives in platform/lib/helpers/json_utils (audit
    2026-12-03: the worker and the chat loop each carried a private copy, and
    the copies disagreed about which object wins).
    """
    from suijin.server.platform.lib.helpers.json_utils import balanced_objects

    return balanced_objects(text)


def _looks_like_decision(obj: dict) -> bool:
    return any(k in obj for k in ("action", "tool_name", "tool"))


def _parse_decision(response: str) -> dict | None:
    """Extract the model's decision JSON.

    Delegates shape extraction to the shared parser (fenced blocks win; else
    the LAST balanced object that looks like a decision — an inline EXAMPLE
    earlier in the reply must not beat the real decision at the end).
    Returns None when nothing parses — the caller re-prompts, it NEVER treats
    None as completion.
    """
    from suijin.server.platform.lib.helpers.json_utils import extract_decision_object

    obj = extract_decision_object(str(response or ""), fallback_any=True)
    return _normalize(obj) if obj is not None else None


def _normalize(obj: dict) -> dict | None:
    from suijin.server.agent.lib.decision import normalize_decision

    try:
        return normalize_decision(obj)
    except Exception:  # noqa: BLE001 — normalize is drift-tolerant; belt and braces
        return None


REprompt_TOOL = (
    "Your last reply was prose or had no parseable decision. Reply with ONE "
    'JSON object only: {"action": "use_tool", "tool_name": "<name from the '
    'catalog>", "args": {...}, "say": "one short sentence for the operator"} '
    '— or {"action": "complete", "reason": "...", "say": "..."} '
    "if the intent is genuinely finished. The say field is REQUIRED — it is the one line the "
    "operator reads before every tool call."
)

REprompt_TRUNCATED = (
    "Your last reply was CUT OFF before the JSON closed (your command was too "
    "long for one reply). Split the work: write long scripts/payloads to disk "
    'with write_file first, then reply with a SHORT call — {"action": '
    '"use_tool", "tool_name": "execute_terminal", "args": {"cmd": '
    '"python3 script.py"}}. Keep every reply well under the length limit.'
)


#: a failure no retry can fix: the model id, the key or the account is wrong. Retrying it nine
#: times behind the operator's back is how an engagement "thought" for nine minutes (2026-11-28).
#: commands that outlive JOB_WAIT_S become background jobs instead of blocking the hunt
AUTO_JOB_TOOLS = {"execute_terminal", "bash", "shell", "terminal", "run_command", "exec_command"}
JOB_WAIT_S = 10

_PERMANENT_FAILURE = re.compile(
    # A STATUS CODE ONLY COUNTS STANDING ALONE (field 2026-12-06, review):
    # the bare \b404\b matched inside URLs ("/users/404/test"), version
    # numbers and ids — a worker whose note merely quoted a target-shaped
    # path stranded itself as "waiting for the operator". The lookarounds
    # refuse a code glued into a path (preceded by /) or a longer number,
    # while "Error code: 404", "404 Not Found" and "404 - model" still match.
    r"(?<![/\-\d])(?:400|401|403|404)(?![\d/])"
    r"|unknown model|invalid api key|incorrect api key|unauthori[sz]ed|forbidden"
    r"|must be author/model|no such model|does not exist|no api key|missing api key",
    re.I,
)


def is_permanent_failure(note: str) -> bool:
    """True when a blocked note describes a failure the OPERATOR must fix (model, key, account):
    retrying cannot help, so the agent says so once and waits."""
    return bool(_PERMANENT_FAILURE.search(str(note or "")))


def _failure_note(note: str, route: str, doubt: str) -> str:
    """What the operator reads when the model call failed: the error, who was called, and — when
    the route itself looks wrong — why."""
    text = " ".join(str(note or "").split())[:400]
    if route:
        text = f"{text} [called {route}]"
    return f"{text} — {doubt}" if doubt else text


def _reasoning_tap(turn: int, on_reasoning):
    """``on_delta`` for generate(): the model's reasoning, handed to ``on_reasoning`` in pieces as
    it streams. The reply's own tokens are ignored — the decision is parsed once, whole, after the
    call. None when nobody is listening, so generate() runs exactly as it did before."""
    if on_reasoning is None:
        return None
    pending: list[str] = []

    def flush() -> None:
        text = "".join(pending).strip()
        pending.clear()
        if text:
            with contextlib.suppress(Exception):  # showing reasoning must never break the call
                on_reasoning(turn, text)

    def on_delta(kind, text) -> None:
        if kind == "reasoning" and text:
            pending.append(str(text))
            if sum(len(piece) for piece in pending) >= 240:
                flush()

    on_delta.flush = flush
    return on_delta


# ── per-turn operator stop check, cached ──────────────────────────────
# The loop used to open the swarm DB on EVERY turn of EVERY agent
# (`if turn % 1 == 0:`) just to read one status column, while the DB runs
# journal_mode=DELETE and writers contend for the same file. A stop request
# does not need sub-second latency; 2s of cache removes the poll storm
# (audit 2026-12-02).
_STOP_CACHE: dict[str, tuple[float, bool]] = {}
_STOP_TTL_S = 2.0


def _stopped_by_operator(identity: str) -> bool:
    now = time.time()
    hit = _STOP_CACHE.get(identity)
    if hit and now - hit[0] < _STOP_TTL_S:
        return hit[1]
    stopped = False
    with contextlib.suppress(Exception):
        import sqlite3 as _sq3

        from suijin.server.swarm.coordinator import swarm_db_path

        _stop_db = _sq3.connect(str(swarm_db_path()), timeout=2)
        try:
            _row = _stop_db.execute(
                "SELECT status FROM agents WHERE id = ?", (identity,)
            ).fetchone()
        finally:
            _stop_db.close()
        stopped = bool(_row and str(_row[0] or "").lower() == "stopped")
    _STOP_CACHE[identity] = (now, stopped)
    return stopped


# ── transient provider failures get the same retry the graph path has ─
# think_node retried provider errors three times with backoff; the worker
# returned `blocked` after ONE failure, so a briefly overloaded provider
# killed an intent that would have succeeded on the next attempt
# (audit 2026-12-02: divergent failure policy between the two loops).
# (_is_transient_provider_error and its markers retired 2026-12-13 — the retry
# decision is classify_provider_error's now; PROVIDER-ERROR-PLAN step 6.)


def _call_reads_images(tier: str) -> bool:
    """Whether the model this call routes to reads pictures (MESH ATTACHMENTS
    degradation): the model id the tier resolves to, asked of the provider
    layer's one vision opinion (config ``vision`` override → models.dev). An
    UNKNOWN model is given the attempt, like everywhere else. Never raises."""
    try:
        from suijin.server.platform.lib.config_loader import load_config
        from suijin.server.providers.lib.model_meta import supports_images
        from suijin.server.tools.lib.model_routing import apply_routing, model_for

        cfg = dict(load_config() or {})
        routed = apply_routing(cfg, task=tier)
        model = str(model_for(tier) or cfg.get("model") or routed.get(f"{routed.get('provider')}_model") or "")
        provider = str(routed.get("provider") or "")
        if not model:
            return True
        return bool(supports_images(provider, model, routed))
    except Exception:  # noqa: BLE001 — a broken vision probe degrades, never fails the call
        return True


def _generate_with_retry(generate_fn, messages, cfg, tap, max_attempts: int | None = None):
    """Call the provider, retrying on the operator's BOUNDED cadence (2026-12-13:
    5s between the first three attempts, 10s for 4-10, 30s from 11, stop at 100 —
    UNKNOWN stops after 3). ``max_attempts`` bounds it tighter for callers that must
    not stall (the hunt's naming call falls back to the typed-target name instead of
    holding the spawn forever)."""
    attempt = 0
    while True:
        try:
            return generate_fn(messages, cfg, on_delta=tap)
        except Exception as e:  # noqa: BLE001 — classified below
            attempt += 1
            verdict = _classify_provider_error(exc=e)
            cap = min(
                _class_attempt_caps.get(verdict.klass, _retry_cap),
                max_attempts if max_attempts is not None else _retry_cap,
            )
            if not verdict.retryable or attempt >= cap:
                raise
            time.sleep(_operator_retry_delay(attempt))
        finally:
            if tap is not None:
                tap.flush()


def execute_intent(
    identity: str,
    intent: dict,
    bus=None,
    max_turns: int = 0,
    on_event=None,
    on_turn=None,
    on_decision=None,
    on_reasoning=None,
) -> dict:
    """Work one intent. The result carries ``model`` — "provider:model" of the last call — when
    a call was made, so the console can show what an agent thinks with."""
    route: dict = {}
    result = _work_intent(
        identity,
        intent,
        bus=bus,
        max_turns=max_turns,
        on_event=on_event,
        on_turn=on_turn,
        on_decision=on_decision,
        on_reasoning=on_reasoning,
        _route=route,
    )
    if route.get("route"):
        result["model"] = route["route"]
    return result


def _work_intent(
    identity: str,
    intent: dict,
    bus=None,
    max_turns: int = 0,
    on_event=None,
    on_turn=None,
    on_decision=None,
    on_reasoning=None,
    _route: dict | None = None,
) -> dict:
    """Work one intent: LLM → decision → tool → result → repeat.

    Returns {"state": done|blocked|exhausted, "facts": [...], "note": str}.

    on_turn(turn) → optional str: called at the TOP of every turn; a
    non-None return is injected into the conversation as an OPERATOR
    INTERJECTION user message (this is how `suijin swarm say` reaches
    agents mid-intent instead of just printing to their log).

    What the operator sees, in the order it happens (2026-11-28 — an agent
    used to report a turn only once its tool had returned, so a turn that
    died on the model call reported nothing at all):
      on_reasoning(turn, text)  the model's own reasoning, in pieces, as it streams
      on_decision(turn, thought, tool_name, tool_args)  the moment the decision is
                                parsed and BEFORE the tool runs
      on_event(turn, tool_name, result, args, thought=)  the tool's result

    max_turns=0 → read `swarm_turn_cap` from config. DEFAULT: NO CAP
    (operator ruling, 2026-11-06 — "by default no turn cap"; a cap is an
    explicit setting, not an assumption). 0/absent = unlimited. The
    strike rules and provider errors still bound runaway loops.
    """
    import time

    if max_turns <= 0:
        try:
            from suijin.server.platform.lib.config_loader import load_config

            cap = int(load_config().get("swarm_turn_cap") or 0)
            max_turns = cap if cap > 0 else 100000  # no cap configured = effectively unlimited
        except Exception:  # noqa: BLE001 — config read must never kill the loop
            max_turns = 100000

    intent_text = str(intent["text"])
    # MESH ATTACHMENTS (operator 2026-12-15): a mesh message carries files inline
    # as [attachment: name] blocks in its body. The text is always handed over
    # (unchanged, whole); an image block rides as picture data ONLY when this
    # call's model reads pictures, and the block itself stays in the body either
    # way, so nothing the model could read is ever dropped with it.
    _image_blocks: list[dict] = []
    with contextlib.suppress(Exception):
        from suijin.server.swarm import mesh_attachments

        if mesh_attachments.parse(intent_text):
            _tier = f"tier:{os.environ.get('SUIJIN_TIER')}" if os.environ.get("SUIJIN_TIER") else "worker"
            _image_blocks, _ = mesh_attachments.for_model(intent_text, _call_reads_images(_tier))
    intent_turn = (
        f"INTENT: {intent_text}\n\nExecute this intent."
        if not _image_blocks
        else [{"type": "text", "text": f"INTENT: {intent_text}\n\nExecute this intent."}, *_image_blocks]
    )
    messages = [
        {"role": "system",
         "content": (SYSTEM_TEMPLATE.format(catalog=_load_catalog())
                     + _session_hint() + _hunt_policy()
                     + "\n\nLANGUAGE (operator standing rule): write every note, finding, "
                       "report, and response in ENGLISH — regardless of the language "
                       "the target site renders in. Translate anything you read "
                       "before storing or broadcasting it."
                     + _dead_regions_hint(intent.get("engagement") or "_default"))},
        {"role": "user", "content": intent_turn},
    ]

    # THE MESH CONTEXT (operator 2026-12-07): mesh tools need to know WHO is
    # speaking; the dispatch table's lambdas are context-free, so the loop stamps
    # the speaker once per intent. "engagement" IS the swarm id for swarm agents.
    _MESH_CONTEXT.set({"identity": identity, "swarm": str(intent.get("engagement") or "")})
    _scope_name = f"swarm:{intent.get('engagement') or '_default'}:{identity}"
    facts: list[dict] = []
    parse_fails = 0
    # ASK BUDGET IS PER INTENT (audit 2026-12-02): the counter lived on the
    # execute_intent FUNCTION object, shared by every agent thread in the
    # process — agent A asking twice exhausted agent B's budget.
    ask_budget = {"used": 0}
    tool_calls_made = 0      # real dispatches this intent (never-done gate)
    complete_rejections = 0  # premature completes rejected by the gate
    recent_results: list[str] = []  # fixation guard input
    # THE JOB SYSTEM (operator 2026-12-05): a command that outlives JOB_WAIT_S keeps running in
    # the background; the loop goes on working, the finished output is written to the SAME
    # stdout box once, and the model is told from the backend that the job finished.
    pending_jobs: dict[str, dict] = {}
    fixated: set[str] = set()       # already-corrected regions
    escalate = False  # tiered routing: CONFIRMED/long results → planner model on the next call
    last_model: str | None = None  # the previous turn's model: a SWITCH is compacted against the new window

    def _fixation_check() -> str | None:
        """THE FIXATION GUARD: if 4+ of the last 6 results touch a region
        the ledger marks dead-fresh, the worker corrects ITSELF — the
        open-redirect fixation class (operator: 'agent keeps pushing on
        it when it's not the most efficient direction')."""
        if len(recent_results) < 6:
            return None
        with contextlib.suppress(Exception):
            from suijin.server.tools.lib.dead_regions import ledger_rows

            for row in ledger_rows(engagement=intent.get("engagement") or "_default"):
                if not row["verdict"].startswith("fresh"):
                    continue
                key = row["region"][:40]
                if key in fixated:
                    continue
                hits = sum(1 for r in recent_results[-6:] if key.lower()[:24] in r.lower())
                if hits >= 4:
                    fixated.add(key)
                    return (
                        f"you have probed '{row['region'][:60]}' {hits}/6 recent turns — the "
                        f"tested ledger marks it DEAD ({row['reason'][:50]}). DROP IT and move "
                        "to a different surface; retesting it wastes the engagement."
                    )
        return None

    _swarm_named: dict = {"done": False}
    def _drain_jobs(block: bool = False) -> None:
        """Record finished background jobs: their output lands in the same stdout box (a
        placeholder result is replaced exactly once) and the model is told they finished."""
        for job_id, meta in list(pending_jobs.items()):
            from suijin.server.tools.lib import job_registry

            if block:
                with contextlib.suppress(Exception):
                    job_registry.wait(job_id, timeout=180)
            job = job_registry.get(job_id) or {}
            state = str(job.get("status") or "")
            if state not in ("done", "failed"):
                continue
            pending_jobs.pop(job_id, None)
            final = job.get("output") if state == "done" else f"Error: {job.get('error')}"
            final_text = str(final if final is not None else "")
            if on_event is not None:
                with contextlib.suppress(Exception):
                    on_event(meta["turn"], meta["tool"], final_text, meta["args"], thought=meta["thought"])
            messages.append({"role": "user", "content": (
                f"BACKGROUND JOB {job_id} ({meta['tool']}) finished with status {state}. "
                f"Output:\n{final_text[:4000]}"
            )})

    for turn in range(max_turns):
        with contextlib.suppress(Exception):
            _drain_jobs()
        # OPERATOR STOP (2026-11-15): the console's stop sets agents.status
        # = 'stopped' — honor it at every turn boundary. Process agents get
        # /cmd/**; in-process (inline) agents only see the db. Read through a
        # 2s cache: the DB is journal_mode=DELETE and every agent hit it every
        # turn for one column (audit 2026-12-02).
        if _stopped_by_operator(identity):
            return {"state": "stopped", "facts": facts,
                    "note": "stopped by operator"}
        # operator interjection (swarm say) — lands mid-conversation
        if on_turn is not None:
            with contextlib.suppress(Exception):
                interjection = on_turn(turn) or _fixation_check()
                if interjection:
                    messages.append(
                        {
                            "role": "user",
                            "content": f"OPERATOR INTERJECTION: {interjection} — incorporate this into your current work.",
                        }
                    )

        # --- model call -------------------------------------------------
        # Which provider and model this call goes to, and whether the route itself looks wrong.
        # A failing call says both: "Unknown Model" from Z.ai meant nothing until it read
        # "[called zai:deepseek/…]" (2026-11-28).
        route = ""
        doubt = ""
        try:
            from suijin.server.platform.lib.config_loader import load_config, load_env

            load_env()  # pick up the operator's .env (API keys)
            from suijin.server.providers.lib import generate

            cfg = load_config()
            # TIERED ROUTING (fully wired): volume work → the cheap
            # model; CONFIRMED results or long observations escalate the
            # next call to the frontier model (finding analysis deserves
            # the planner brain). No config = unchanged.
            with contextlib.suppress(Exception):
                from suijin.server.tools.lib.model_routing import (
                    apply_routing,
                    routing_doubt,
                    routing_note,
                    should_escalate,
                )

                tier_env = os.environ.get("SUIJIN_TIER")
                # structured mode names the tier; otherwise planner/worker follows escalate
                tier = f"tier:{tier_env}" if tier_env else ("planner" if escalate else "worker")
                doubt = routing_doubt(cfg, tier)
                routed_model, routed_provider = routing_note(cfg, tier)
                # NEVER DOUBLE-PREFIX THE ROUTE (operator screenshot 2026-12-01:
                # "[called numes:numes:deepseek/deepseek-v4.1-flash:free]"): routing_note
                # returns the model as stored, which already carries "provider:" when the
                # console qualified it at spawn. Prefixing again produced the nonsense id
                # and sent it to the wire as part of the model name.
                if routed_provider and routed_model and not str(routed_model).startswith(f"{routed_provider}:"):
                    route = f"{routed_provider}:{routed_model}"
                else:
                    route = str(routed_model or "")
                if _route is not None:
                    _route["route"] = route
                apply_routing(cfg, task=tier)
                # EFFORT PER TIER (operator 2026-12-02): m1/m2/m3 each carry their own effort,
                # because the levels differ per model and a wrong one crashes the call. Unset
                # means "leave the config's effort alone".
                with contextlib.suppress(Exception):
                    _tier_name = str(tier_env).lower() if tier_env else ""
                    _eff_key = {"leader": "model_1_effort", "supervisor": "model_2_effort",
                                "worker": "model_3_effort"}.get(_tier_name, "model_1_effort")
                    _tier_effort = str(cfg.get(_eff_key) or "").strip().lower()
                    if _tier_effort:
                        cfg["reasoning_effort"] = _tier_effort
            # REQUEST SETTINGS COME FROM CONFIG (operator standing rule: no
            # hardcoded defaults). The old block floored max_tokens at 8000 and
            # forced intelligence="medium" over whatever the operator set
            # (audit 2026-12-02). max_tokens_per_request is already in the
            # config file; the floor is gone.
            _mt = int(cfg.get("max_tokens_per_request") or cfg.get("max_tokens") or 0)
            if _mt > 0:
                cfg["max_tokens_per_request"] = _mt
            _intel = str(cfg.get("swarm_intelligence") or "").strip().lower()
            if _intel:
                cfg["intelligence"] = _intel
            else:
                cfg.pop("intelligence", None)  # provider default, not a guess
            # Wire-protocol flag, not a tunable: worker replies are ONE JSON
            # decision. On unless the operator sets swarm_json_mode=false.
            cfg["response_format_json"] = bool(cfg.get("swarm_json_mode", True))
            # CONTEXT COMPACTION (field 2026-12-06, review): the pass loop
            # appended full replies + results forever with no compaction — a
            # long intent walked into the provider's context window. Same
            # engine, budget and keep window the think loop uses (one opinion,
            # compact.py). The summary is AI-written (one bounded call on this
            # turn's own cfg); the deterministic digest is the fallback and the
            # line below says which path ran. A model switch that no longer
            # fits the new model's window compacts here too.
            try:
                # Bound once, outside the closures: they run later, and cfg/route
                # are rebound every turn (a closure over the loop variable would
                # summarise with a future turn's config).
                _turn_cfg = dict(cfg)
                _turn_route = route

                def _summarise(prompt: str, max_tokens: int, _cfg: dict = _turn_cfg) -> str:
                    # sync on purpose: this loop is sync; generate() is the same
                    # call the turn makes, so the cap is honored by every branch
                    return str(
                        generate([{"role": "user", "content": prompt}], {**_cfg, "max_tokens_per_request": max_tokens}) or ""
                    )

                def _report(info: dict, _route: str | None = _turn_route) -> None:
                    print(
                        f"[{_route or 'worker'}] context compacted ({info['path']}, {info['reason']}) "
                        f"{info['before_chars'] // 1000}k → {info['after_chars'] // 1000}k chars"
                        + (f" — {info['note']}" if info.get("note") else "")
                    )

                compacted = _compact_messages(
                    messages, summarize=_summarise, config=cfg, previous_model=last_model, report=_report
                )
                if compacted is not messages:
                    messages[:] = compacted
                last_model = _model_key(cfg)  # the model-switch baseline for the next turn
            except Exception as compact_error:  # noqa: BLE001 — compaction never breaks the pass
                print(f"[{route or 'worker'}] compaction skipped: {compact_error}")
            tap = _reasoning_tap(turn, on_reasoning)
            response = _generate_with_retry(generate, messages, cfg, tap)
        except Exception as e:  # noqa: BLE001 — provider errors become 'blocked'
            return {"state": "blocked", "facts": facts, "note": _failure_note(f"provider error: {e}", route, doubt)}

        if not isinstance(response, str) or response.startswith("Error:"):
            # THE BOUNDED CADENCE (operator 2026-12-13): rate-limit/overload/transport
            # strings retry on the operator's bands — 5s×3, 10s×7, 30s from 11, stop at
            # 100; UNKNOWN stops after 3 — instead of burning a pass or looping forever.
            # The attempt count goes to stdout so the run log shows it counting.
            retry_attempt = 0
            while isinstance(response, str) and response.startswith("Error:"):
                verdict = _classify_provider_error(text=response)
                if verdict is None or not verdict.retryable or retry_attempt >= min(
                    _class_attempt_caps.get(verdict.klass, _retry_cap), _retry_cap
                ):
                    break
                retry_attempt += 1
                delay = _operator_retry_delay(retry_attempt)
                print(f"[{route or 'worker'}] attempt {retry_attempt} failed — retrying in {delay:.0f}s ({str(response)[:120]})")
                time.sleep(delay)
                tap = _reasoning_tap(turn, on_reasoning)
                response = _generate_with_retry(generate, messages, cfg, tap)
            if not isinstance(response, str) or response.startswith("Error:"):
                return {"state": "blocked", "facts": facts, "note": _failure_note(str(response), route, doubt)}

        # --- decision (parsed EXACTLY ONCE, failure ≠ completion) --------
        decision = _parse_decision(response)
        if decision is None:
            parse_fails += 1
            # truncation is the dominant failure: the model writes a long
            # shell one-liner, the reply is cut mid-JSON, and every retry
            # repeats it. The corrective teaches the split: file first,
            # short command second.
            truncated = ("tool_name" in response or response.lstrip().startswith("{")) and not response.rstrip().endswith("}")
            print(
                f"[{identity}] strike {parse_fails}: unparseable reply "
                f"(truncated={truncated}, head: {response[:120]!r})",
                flush=True,
            )
            strike_limit = int(cfg.get("model_strike_limit") or 5)
            if parse_fails >= strike_limit:
                return {"state": "blocked", "facts": facts, "note": f"model never emitted a JSON decision — a reply the loop cannot parse is lost work ({strike_limit} strikes)"}
            messages.append({"role": "assistant", "content": response})
            messages.append({"role": "user", "content": REprompt_TRUNCATED if truncated else REprompt_TOOL})
            continue

        action = str(decision.get("action") or "use_tool")

        # THE LEADER NAMES THE SWARM (operator 2026-11-30): the first decision's
        # thought may begin "NAME: <3-6 words>" — the swarm folder takes that
        # name. Once per run, best-effort, registry swarms only.
        if turn == 0 and not _swarm_named.get("done"):
            _swarm_named["done"] = True
            thought = str(decision.get("thought") or decision.get("reason") or "")
            m_name = re.match(r"\s*NAME:\s*([\w .&/\-]{3,60})", thought)
            if m_name:
                import os as _os
                from contextlib import suppress as _suppress

                with _suppress(Exception):
                    from suijin.server.swarm import registry as _registry

                    swarm_id = _os.environ.get("SUIJIN_SWARM_ID") or ""
                    if _registry.load(swarm_id):
                        _registry.rename(swarm_id, m_name.group(1).strip())
                        print(f"[{identity}] named the swarm: {m_name.group(1).strip()}", flush=True)

        if action in ("stop_me", "stop_agent", "request_stop"):
            # AN AGENT CAN SEND ITSELF HOME (operator 2026-12-18: "utilising all the
            # stop tools it has on hand"). The never-done gate stays for "complete";
            # this is the honest stop - evidenced finds that need no more hunting.
            why = str(decision.get("reason") or "")[:200]
            return {"state": "stopped", "facts": facts, "note": f"agent requested stop: {why}" or "agent requested stop"}
        if action == "complete":
            reason = str(decision.get("reason") or decision.get("completion_reason") or "done")
            # NEVER-DONE GATE (2026-11-21): the model "feels done", claims the
            # target is finished, and idles while the operator screams "get
            # back on". A target is inexhaustible — "done" about the target is
            # a lie. Gate it structurally:
            #   < 3 real tool calls on this intent → rejected (zero evidence)
            #   any rejection → re-prompted with the next untested surface
            #   3 rejections → honored, but flagged "forced" for the coordinator
            # ZERO-evidence completion: reject hard, up to 6 strikes, then
            # blocked (coordinator re-queues) — never a false "done".
            if tool_calls_made == 0:
                complete_rejections += 1
                messages.append({"role": "assistant", "content": response})
                messages.append({"role": "user", "content": (
                    "REJECTED — this intent has ZERO real tool calls behind "
                    + "it — stopping now loses the findings still on the table. A target is never fully tested — that is why the hunt continues — and you have not "
                    + "worked anything. Pick the next untested endpoint, "
                    + "parameter, or auth role in scope and FIRE A TOOL on "
                    + "it now. Reply with {\"action\": \"use_tool\", ...}"
                )})
                if complete_rejections >= 6:
                    return {"state": "blocked", "facts": facts,
                            "note": f"refused to work: {complete_rejections} rejected completes with zero tool calls"}
                continue
            # Evidenced completion: accept, but pressure it with the
            # never-done doctrine first — the operator's loop-killer.
            complete_rejections += 1
            if complete_rejections <= 3:
                messages.append({"role": "assistant", "content": response})
                messages.append({"role": "user", "content": (
                    "REJECTED — a target is never fully tested (inexhaustible "
                    "by nature — which is why the hunt keeps going: always another endpoint, parameter, role, or "
                    "method). If THIS intent is genuinely exhausted with "
                    "evidence above, the next untested surface is already in "
                    "your scope: enumerate it and FIRE A TOOL. Only a finding "
                    "that requires stopping the whole engagement justifies "
                    "stopping now — otherwise your next reply is a tool call."
                )})
                continue
            with contextlib.suppress(Exception):
                _drain_jobs(block=True)  # every background job's output is recorded before done
            return {"state": "done", "facts": facts,
                    "note": f"{reason[:140]} (accepted after {complete_rejections - 1} rejected completes — target NOT exhausted)"}

        tool_name = str(decision.get("tool_name") or "").strip()
        tool_args = decision.get("tool_args") or {}

        if not tool_name:
            # plan_tools / ask_operator / write_note-only are legitimate
            # decision shapes — redirect them to execution instead of
            # burning strikes (one intent died to 'never carried a
            # tool_name' while the model was emitting valid plans)
            if action in ("plan_tools", "write_note", "switch_skill", "deploy_subagent"):
                messages.append({"role": "assistant", "content": response})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Good plan. Now EXECUTE it: reply with ONE JSON object "
                            '{"action": "use_tool", "tool_name": "<first tool from '
                            'your plan>", "args": {...}}'
                        ),
                    }
                )
                continue
            if action in ("ask_operator", "ask_user"):
                # THE RANDOM PAUSE, KILLED (operator 2026-11-30: the free model asked
                # "should I continue?" after one ls and the hunt froze on "Waiting for
                # your decision" — the operator never watches mid-hunt). The doctrine
                # answers the question and the loop keeps working; a model that asks
                # twice in one pass is burning the pass — count it a strike.
                ask_budget["used"] += 1
                asks = ask_budget["used"]
                if asks <= 2:
                    q = str(decision.get("question") or decision.get("reason") or "")[:200]
                    messages.append({"role": "assistant", "content": response})
                    messages.append({
                        "role": "user",
                        "content": (
                            "The operator is not watching — this hunt runs on standing orders: "
                            "the target is approved and inexhaustible; you decide and keep working. "
                            f"Your question was: {q}. Answer it yourself from the mission and "
                            "proceed: reply with ONE JSON object {\"action\": \"use_tool\", "
                            '"tool_name": "<next tool>", "args": {...}, "say": "<one short sentence>"}.'
                        ),
                    })
                    continue
                # "asked operator:" is the WAITING prefix agent._after_pass
                # matches (field 2026-12-06, review): this note said "asked
                # operator twice — …", which never matched, so the
                # reached-the-ask-budget path could not land the agent in
                # the waiting state it exists for.
                return {"state": "blocked", "facts": facts, "note": f"asked operator: asked twice with no answer — {str(decision.get('question') or '')[:120]}"}
            parse_fails += 1
            if parse_fails >= 3:
                return {"state": "blocked", "facts": facts, "note": "decisions never carried a tool_name (3 strikes — without a tool_name there is nothing to run)"}
            messages.append({"role": "assistant", "content": response})
            messages.append({"role": "user", "content": REprompt_TOOL})
            continue

        # The decision is in: show it BEFORE the tool runs. A probe that takes minutes is work in
        # progress, not silence (2026-11-28).
        if on_decision is not None:
            with contextlib.suppress(Exception):
                on_decision(
                    turn,
                    str(decision.get("thought") or decision.get("reasoning") or ""),
                    tool_name,
                    tool_args,
                    model=route,
                    say=str(decision.get("say") or ""),
                    # SELF-NAME + SELF-HOME (operator 2026-11-30): the first decision
                    # carries them; the engagement meta updates once, server-side.
                    name=str(decision.get("name") or ""),
                    home=str(decision.get("home") or ""),
                )
        # --- execute -----------------------------------------------------
        job_pending = False
        try:
            from suijin.server.tools.lib import dispatch
            from suijin.server.tools.lib.scope import scope

            # DISPATCH UNDER THIS AGENT'S SCOPE (audit 2026-12-02): the repeat
            # guard and the action cache are process-wide ledgers; without a scope
            # this agent's blocked calls and cached results reached the other agents.
            with scope(_scope_name):
                if tool_name in AUTO_JOB_TOOLS:
                    from suijin.server.tools.lib import job_registry

                    job_id = job_registry.spawn(tool_name, tool_args, lambda n, a, config=None: dispatch.route_tool(n, a, config={}))
                    with contextlib.suppress(Exception):
                        job_registry.wait(job_id, timeout=JOB_WAIT_S)
                    job = job_registry.get(job_id) or {}
                    state = str(job.get("status") or "")
                    if state == "done":
                        result = job.get("output")
                    elif state == "failed":
                        result = f"Error: {job.get('error')}"
                    else:
                        # still running: hand it to the background and keep working. The journal
                        # gets NO placeholder (operator 2026-12-05: "no job stuff needs to show
                        # in frontend") — the stdout box waits, then fills once with the output.
                        pending_jobs[job_id] = {"turn": turn, "tool": tool_name, "args": tool_args,
                                                "thought": str(decision.get("thought") or "")}
                        job_pending = True
                        result = (f"[JOB {job_id}] still running after {JOB_WAIT_S}s — it keeps "
                                  "running in the background; its output arrives in a later turn.")
                else:
                    result = dispatch.route_tool(tool_name, tool_args, config={})
            # TWO VIEWS OF ONE RESULT (operator 2026-11-30, "no truncation or hidden"):
            # the journal keeps the WHOLE output (the UI box scrolls), the model's
            # conversation gets the bounded view — context economy is why the cap exists,
            # but the page must never show a sawn-off answer.
            result_str = str(result)
            model_result_str = result_str[:2000]
        except Exception as e:  # noqa: BLE001 — tool errors feed back to the LLM
            result_str = f"Error: {e}"
            model_result_str = result_str

        tool_calls_made += 1
        complete_rejections = 0   # real tool evidence — gate trusts progress again
        recent_results.append(result_str[:300])
        # BOUNDED (rule 7): the fixation guard reads only the last 6 —
        # the list used to grow one entry per result for the whole run
        if len(recent_results) > 12:
            del recent_results[: len(recent_results) - 12]
        with contextlib.suppress(Exception):
            from suijin.server.tools.lib.model_routing import should_escalate

            escalate = should_escalate(len(result_str), has_confirmed="CONFIRMED" in result_str)
        if "CONFIRMED" in result_str:
            facts.append(
                {
                    "summary": f"{tool_name} confirmed: {result_str[:150]}",
                    "evidence": result_str[:200],
                }
            )

        messages.append({"role": "assistant", "content": response})
        messages.append({"role": "user", "content": f"RESULT: {model_result_str}"})

        if bus is not None:
            with contextlib.suppress(Exception):
                bus.publish(
                    f"/engagement/{intent.get('engagement', '?')}/work",
                    {"agent": identity, "tool": tool_name, "turn": turn, "ts": time.time()},
                )
        if on_event is not None and not job_pending:
            with contextlib.suppress(Exception):
                on_event(turn, tool_name, result_str, tool_args,
                         thought=str(decision.get("thought") or decision.get("reasoning") or ""))

    with contextlib.suppress(Exception):
        _drain_jobs(block=True)  # no job's output is lost when the intent ends
    # hit the turn cap — exhausted (budget cut, not done)
    return {"state": "exhausted", "facts": facts, "note": f"hit {max_turns} turn cap"}

