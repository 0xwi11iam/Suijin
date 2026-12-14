"""
Suijin Red Team Agent — LangGraph-powered autonomous red teaming.

Orchestrates the LangGraph state machine: think -> execute_tool -> generate_response.
Support modules extracted for maintainability:
  suijin/core/red/config_loader.py   — config.json / .env management
  suijin/core/red/llm_client.py      — async LLM wrapper with timeout
  suijin/core/red/session_control.py — runtime commands (/report, /state, etc.)

Key features:
- Structured Pydantic output parsing (no regex hacks)
- Productivity scoring (zero-token stall detection)
- Prompt injection defense (unforgeable boundaries)
- Error classification (shell errors vs 4xx vs 5xx vs transport)
- Automatic checkpointing after every turn
- Hard guardrail (gov/mil/edu domain blocking)
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import json
import sys
import time

from rich.console import Console
from rich.panel import Panel
from suijin.modules.redteam.lib.red import session_control as sc

# ENV_PATH / CONFIG_PATH re-exported for callers and tests that still import
# them from redteamer (their real home is config_loader).
from suijin.modules.redteam.lib.red.config_loader import (  # noqa: F401 — deliberate re-exports
    BASE_DIR,
    CONFIG_PATH,
    ENV_PATH,
    active_model,
    load_config,
    load_env,
)
from suijin.modules.redteam.lib.red.llm_client import generate_async

_loader_mod = __import__("suijin.modules.loader", fromlist=["discover_modules", "load_local_module"])
discover_modules = _loader_mod.discover_modules
load_local_module = _loader_mod.load_local_module

# Centralized force-load — shares ONE instance per module
providers = load_local_module("providers")


audit_mod = load_local_module("audit")
# Legacy intel/supervisor removed (2026-10-18): was loaded but never
# invoked — the System One assessor in agent_graph.py IS the supervisor.
# Fallback for non-laya users: assessor → local LLM → deterministic detectors.
oracle = load_local_module("oracle")
oracle.set_providers(providers)


console = Console()

# F4 (2026-10-20): LIVE STATE MIRROR for the tools layer. The
# completion_status tool's `agent_state` service was DEAD (registered on
# the kernel Context with a producer referencing a symbol that no longer
# exists — the tool always errored). This mirror is registered on the
# TOOLS services seam and mutated IN PLACE from the astream loop, so the
# service's once-cached reference stays live for the whole engagement.
_LIVE_AGENT_STATE: dict = {}


def _register_state_mirror(config: dict) -> None:
    """(Re)arm the agent_state service + reset the mirror for a fresh
    run (or restart). Idempotent; never raises into the run."""
    with contextlib.suppress(Exception):
        from suijin.modules.tools.lib import services as _svc

        _LIVE_AGENT_STATE.clear()
        _LIVE_AGENT_STATE.update(
            {
                "max_iterations": int((config or {}).get("max_iterations") or 0),
                "_run_config": dict(config or {}),
            }
        )
        _svc.register("agent_state", lambda: _LIVE_AGENT_STATE)


_SCOPE_CONFIRM_RE = __import__("re").compile(
    r"(?i)(permission|authoriz|authoris|in scope|scope confirmed|i own|owned by me|my (server|domain|site|vm|box)"
    r"|written approval|h1|hacker ?one|bug ?bounty|contract|go ahead|approved|confirmed)"
)

# questions that are RE-LITIGATING authorization (vs. genuinely novel scope asks)
_SCOPE_DOUBT_RE = __import__("re").compile(
    r"(?i)(authoriz|permission|proof|verif|security\.txt|security contact|dns txt"
    r"|in.scope|out.of.scope|evidence|whois owner|prove (that )?you|confirm (that )?you)"
)

_URL_IN_ANSWER_RE = __import__("re").compile(r"https?://[^\s\"')<>]+")
#: an answer naming a host or IP is the operator DESIGNATING the target —
#: the agent asked exactly because the order contained no asset, so this
#: must register as a decision, not as noise
_ANSWER_TARGET_RE = __import__("re").compile(
    r"\b(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:com|net|org|io|ai|dev|cn|co|gov|edu|app|cloud)\b"
    r"|\b(?:\d{1,3}\.){3}\d{1,3}\b",
    __import__("re").IGNORECASE,
)


def _looks_like_scope_confirmation(answer: str) -> bool:
    """Operator language that settles authorization/scope."""
    return bool(_SCOPE_CONFIRM_RE.search(answer or ""))


# ── termination classifier — every ending gets exactly one banner ──────

_DECLINE_WORDS = ("declin", "refuse", "will not proceed", "cannot proceed", "not able to proceed", "i won't")
_FAIL_REASONS = (
    "parse_failure",
    "llm_error",
    "provider_failure",
    "provider_out_of_credits",
    "budget_exhausted",
    "node_crash",
)


def _classify_termination(reason: str, final_state: dict, operator_stopped: bool) -> str:
    r = (reason or "").lower()
    if operator_stopped:
        return "OPERATOR"
    if any(w in r for w in _DECLINE_WORDS):
        return "DECLINED"
    if reason in _FAIL_REASONS or reason.startswith("error:"):
        return "FAILED"
    iters = int(final_state.get("current_iteration", 0) or 0)
    if iters == 0 and not reason:
        return "NO_OUTPUT"
    return "COMPLETE"


def _render_termination(final_state: dict, ui, operator_stopped: bool) -> None:
    reason = str(final_state.get("completion_reason", "") or "")
    kind = _classify_termination(reason, final_state, operator_stopped)
    if kind == "COMPLETE":
        console.print(
            Panel(
                f"{reason or 'objective complete'}",
                title=" ENGAGEMENT COMPLETE ",
                title_align="left",
                border_style="green",
            )
        )
    elif kind == "DECLINED":
        console.print(
            Panel(
                f"{reason}\n\n[dim]The agent halted itself. Put authorization on file first:\n"
                "  suijin authorize <target> --program h1 --id <auth-id>\n"
                "then re-run — the record rides every order; or answer its scope question.[/dim]",
                title=" ENGAGEMENT STOPPED — DECLINED ",
                title_align="left",
                border_style="yellow",
            )
        )
    elif kind == "OPERATOR":
        console.print(
            Panel(
                "operator interrupt — engagement ended by the operator",
                title=" OPERATOR STOP ",
                title_align="left",
                border_style="yellow",
            )
        )
    elif kind == "NO_OUTPUT":
        console.print(
            Panel(
                "the agent produced no iterations — check the provider key (suijin env), "
                "provider config (suijin config show) and logs/engage_crash.log",
                title=" ENGAGEMENT FAILED — NO OUTPUT ",
                title_align="left",
                border_style="red",
            )
        )
    else:  # FAILED
        detail = str(final_state.get("final_summary", "") or "")
        if not detail:
            for msg in reversed(final_state.get("messages", [])):
                if msg.get("role") == "assistant" and msg.get("content"):
                    detail = f"last model output: {str(msg['content'])[:400]}"
                    break
        if reason == "provider_out_of_credits":
            _raw = str(final_state.get("final_summary", "") or "")[:300]
            console.print(
                Panel(
                    f"The LLM provider rejected every call: HTTP 402 / insufficient credits.\n\n"
                    f"[dim]provider said:[/dim] {_raw or '(no detail captured)'}\n\n"
                    "[dim]Fix: top up the provider account or switch provider:\n"
                    "  suijin providers   (list / test / switch)\n"
                    "  suijin env         (check keys)\n"
                    "Logs: logs/engagement.log[/dim]",
                    title=" ENGAGEMENT FAILED — PROVIDER OUT OF CREDITS ",
                    title_align="left",
                    border_style="red",
                )
            )
            if not _unattended():
                console.print("[dim]  press Enter to return to the menu...[/dim]")
                with contextlib.suppress(Exception):
                    input()
            return
        if reason == "parse_failure":
            detail = (detail + "\n\n" if detail else "") + (
                "the model returned non-JSON 3 times (often an overloaded/timeouty "
                "provider returning empty or partial responses) — try again, or "
                "switch provider: suijin providers"
            )
        console.print(
            Panel(
                f"{reason}\n{detail}" if detail else reason,
                title=" ENGAGEMENT FAILED ",
                title_align="left",
                border_style="red",
            )
        )


def _install_sigterm_save():
    """FULL-AUTO: docker stop sends SIGTERM with a 10s grace before KILL.
    The handler converts it into the STOP-WITH-SAVE path (the /quit block):
    set the flags the KI handler already knows, then interrupt in-place.
    Backstop: the crash-saver .sje."""
    import signal as _signal

    def _sigterm(sig, frame):
        _signal._suijin_interrupted = True
        _signal._suijin_sigterm = True
        raise KeyboardInterrupt

    _signal.signal(_signal.SIGTERM, _sigterm)
    # closing the terminal window sends SIGHUP — a closed window must mean
    # FULLY QUIT: same save-and-exit path, mesh node deregistered on the
    # way out (the operator console drops + prunes any leftovers anyway)
    _signal.signal(_signal.SIGHUP, _sigterm)


class _OperatorPauseWatch:
    """Mesh pause-flag watcher — gives `/pause` from `suijin operator` the
    SAME mid-turn interrupt the engagement TUI's RunBox /pause gets: the
    astream event loop raises KeyboardInterrupt and the pause console
    opens right where the agent is, instead of waiting for the turn
    boundary (turns run for minutes; the operator's pause must not).

    Fires ONCE per flag placement — after the console session the loop
    proceeds to the next boundary, where the between-turn hold (the
    top-of-loop flag wait) keeps the agent parked until /resume. If the
    operator re-pauses (new flag), the watcher re-arms: hit() is False
    while the flag persists, True on the first check after each new
    placement, and the flag's absence resets it."""

    def __init__(self) -> None:
        self._fired = False

    def hit(self) -> bool:
        with contextlib.suppress(Exception):
            from suijin.modules.agent.lib.mesh import mesh_dir

            if (mesh_dir() / "pause-operator").exists():
                if not self._fired:
                    self._fired = True
                    return True
                return False
            self._fired = False
        return False


def _unattended() -> bool:
    """True when stdin can never answer a prompt (CI: /dev/null, closed, or
    non-TTY pipes) — press-Enter banners would block forever on an open
    pipe; EOF'd stdin passes but skipping is cleaner."""
    try:
        return not sys.stdin.isatty()
    except Exception:  # noqa: BLE001
        return True


#  Main agent loop


def _suggest_descriptions(run_box) -> list[tuple[str, str]]:
    """(command, one-line description) for the suggestion bar — the RunBox
    handlers plus the engagement verbs, each with a terse description.
    Never raises; the bar degrades to name-only when descriptions miss."""
    descs = {
        "help": "list all commands",
        "state": "agent state (phase, iteration, messages)",
        "audit": "audit trail summary",
        "note": "write an engagement note now",
        "kb": "quick knowledge-base search",
        "report": "force-generate a report now",
        "sessions": "saved session list",
        "cost": "token + spend breakdown",
        "approvals": "pending approval requests",
        "approve": "approve a pending request",
        "deny": "deny a pending request",
        "scope": "scope and target info",
        "pause": "open the pause console",
        "findings": "confirmed findings so far",
        "upload": "send a text file to the agent",
        "quit": "end run + save .sje (full save)",
        "compact": "force-compact the agent's context NOW",
        "h1": "HackerOne program info",
        "out": "force-complete the current iteration",
        "panic": "emergency stop",
    }
    out = []
    with contextlib.suppress(Exception):
        for name in run_box.commands():
            out.append((name, descs.get(name, "")))
    return out


def _merge_profile_overrides(cfg: dict) -> dict:
    """A folder-backed profile's config.json overrides the run config
    (2026-09-16): /profiles/<name>/config.json wins per-key, exactly once,
    at engagement boot. Never raises — the profile is decoration, not a
    dependency."""
    try:
        from suijin.modules.agent.lib.profiles import get_profile

        p = get_profile(cfg)
        if isinstance(p, dict) and p.get("config_overrides"):
            cfg.update({k: v for k, v in p["config_overrides"].items() if k != "adversary_profile"})
    except Exception:  # noqa: BLE001
        pass
    return cfg


def _quiet_teardown_handler(loop, context):
    """Pause/teardown noise: Ctrl-C interrupts land on the main task and
    surface at GC as "Task exception was never retrieved" — printed AFTER
    the PAUSED SAFE panel, reading like a crash on every pause (field
    report 2026-10-23). Interruption at shutdown is expected; swallow it,
    keep the default voice for everything else."""
    exc = context.get("exception")
    msg = str(context.get("message", ""))
    if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)) and (
        msg.startswith(("Task exception was never retrieved", "Task was destroyed")) or not msg
    ):
        return
    if msg.startswith(("Task was destroyed", "unhandled exception during asyncio.run() shutdown")):
        return
    loop.default_exception_handler(context)


def resume_seed_messages(messages, limit=200):
    """Dict messages, last `limit`, with STALE system prompts dropped
    (2026-10-27, field-found): the system prompt is rebuilt fresh EVERY
    run (think_node) — seeded system-role messages replay the OLD tool
    catalog forever. A resumed engagement's agent couldn't see
    request_auth a full day after it shipped, guessed its arguments, and
    opened a browser at a dead localhost URL."""
    return [
        m
        for m in (messages or [])
        if isinstance(m, dict) and isinstance(m.get("content"), (str, list)) and m.get("role") != "system"
    ][-limit:]


async def run_red_team_async(config, objective, api_key=None, resume_state=None, seed_queue=None):
    # PROVIDER KEYS FIRST: the TUI/daemon entries never called load_env,
    # so a box with a perfectly good .env still died at the first call
    # ("API key not set", field report 2026-10-22). Idempotent.
    load_env()
    with contextlib.suppress(Exception):
        asyncio.get_running_loop().set_exception_handler(_quiet_teardown_handler)
    # the pydantic cost-cap warning echoes validator internals as a wall of
    # text — silenced everywhere; ONE red line below instead
    import warnings

    from suijin.modules.platform.lib.config_models import CostCapWarning

    warnings.filterwarnings("ignore", category=CostCapWarning)
    # no cost-cap console notice — the operator's cap is deliberate

    providers.reset_usage()
    # scope ALL per-engagement state (schema/recovery/scratchpad/approvals)
    # to outputs/engagements/<stamp>_<slug>/ — state dies with the run
    from suijin.modules.platform.lib.workspace import set_engagement

    set_engagement(objective)
    # AUTHORIZATION OF RECORD (2026-10-20): the operator's standing
    # authorization is written per-target BEFORE the agent thinks — the
    # model gets an inspectable contract instead of prose to re-litigate
    with contextlib.suppress(Exception):
        from suijin.modules.agent.lib.authorization import ensure_authorization

        ensure_authorization(objective)
    # stderr poisons the Live strip: provider/tool warnings wrote straight
    # to the terminal above the region, leaving frozen artifact rows. The
    # suijin logger goes to a file for the engagement's lifetime instead.
    try:
        import logging as _logging

        from suijin.modules.platform.lib.workspace import logs_dir as _logs_dir

        _logd = _logs_dir()
        _logd.mkdir(parents=True, exist_ok=True)
        _fh = _logging.FileHandler(_logd / "engagement.log")
        _fh.setFormatter(_logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
        _logging.getLogger("suijin").handlers = [_fh]
        _logging.getLogger("suijin").propagate = False
    except Exception:  # noqa: BLE001 — logging setup must never block a run
        pass
    # B11/B16: recall operational memory for the target — silent (the
    # 'no memory of X yet' line was startup noise; the scratchpad carries
    # memory into the prompt where it actually matters)
    try:
        from suijin.modules.agent.lib import memory as _mem

        # H5: recall is RENDERED, not discarded — the agent starts with its
        # prior engagements against this target (memory was pull-only and
        # nothing ever pulled)
        from suijin.modules.agent.lib.attack_memory import target_key as _tk

        _recall = _mem.recall(_tk(objective), limit=3)
        if _recall and _recall.strip():
            console.print("[dim]prior engagements recalled (outputs/memory/)[/dim]")
    except Exception:  # noqa: BLE001 — memory is best-effort
        pass

    from suijin.modules.platform.lib import runtime as _runtime

    _runtime.reset_recon_state()

    # register the LIVE config dict — adjust_config mutates it in place and
    # the governor/budget guard re-read it every think turn (the seam)
    with contextlib.suppress(Exception):
        from suijin.modules.tools.lib.self_config import set_live_config

        set_live_config(config)

    # PROVIDER CHAIN — printed at EVERY engagement start. The operator must
    # never wonder which LLM is about to be spent (field incident: config
    # said zai, a resumed bundle said deepseek, nobody could tell).
    with contextlib.suppress(Exception):
        _p = str(config.get("provider", "deepseek")).lower()
        _m = config.get(f"{_p}_model") or "auto"
        _e = f" ({config.get('zai_endpoint')})" if _p == "zai" else ""
        _fb = config.get("fallback_providers") or []
        _chain = f" · fallback: {', '.join(_fb)}" if _fb else " · no fallback"
        console.print(f"[bold]provider: {_p} / {_m}{_e}{_chain}[/bold]")

    # SYSTEM ONE BOOT (reflex layer): when decisions are enabled, the
    # decision engine (laya-mlx by default — an in-process MLX Agent)
    # loads NOW, before the first think turn, so supervisor/oracle/drift
    # classification is warm from turn 1. A failed load DEGRADES LOUDLY
    # to the deterministic local classifier — never blocks the run.
    with contextlib.suppress(Exception):
        from suijin.modules.agent.lib.reflex.core.client import DEFAULTS as _RD
        from suijin.modules.agent.lib.reflex.core.client import decision_config as _rdcfg

        _d = _rdcfg(config)
        if _d.get("enabled"):
            _eng = str(_d.get("engine") or "laya-mlx")
            if _eng == "laya-mlx":
                from suijin.modules.agent.lib.reflex.core.client import _laya, laya_status

                t0 = time.time()
                _agent = _laya(str(_d.get("model_path") or _RD["model_path"]))
                _ms = (time.time() - t0) * 1000
                if _agent is not None:
                    console.print(
                        f"[bold]system one: laya-mlx loaded in {_ms:.0f}ms · "
                        "supervisor/oracle/drift classify in-pass[/bold]"
                    )
                else:
                    console.print(
                        f"[yellow]system one: {laya_status(_d.get('model_path'))} — "
                        "decisions fall to the deterministic local classifier[/yellow]"
                    )
            elif _eng == "http":
                console.print(f"[bold]system one: http engine · {_d.get('endpoint')}[/bold]")

    # Apply proxy setting from config
    proxy_url = config.get("proxy_url", "")
    if proxy_url:
        _dispatch_mod().set_proxy(proxy_url)
        console.print(f"[dim]Proxy: {proxy_url}[/dim]")

    # Streaming: the graph's generate_fn carries the UI's reasoning sink —
    # deltas flow to the flexing box while the LLM thinks. The cell is
    # filled once the UI exists (the graph boots before it); fireteam
    # subagents inherit the same generate_fn (their deltas interleave in
    # the box — cosmetic, tail-capped).
    _stream_ui = {"sink": None}
    from suijin.modules.redteam.lib.red.console_ui import UI_STATE as _UI_STATE

    with contextlib.suppress(Exception):
        _prov = str(config.get("provider", "?"))
        _model = ""
        with contextlib.suppress(Exception):
            _model = str(active_model(config) or "")
        _UI_STATE["model_label"] = f"{_prov} {_model}".strip()

    async def _generate_with_stream(messages, config=None, on_delta=None, **kw):
        # on_delta=False from subagents SUPPRESSES display streaming (only
        # the primary's thought renders — fireteam deltas never interleave)
        sink = _stream_ui["sink"] if on_delta is None else (None if on_delta is False else on_delta)
        # model intelligence (Ctrl+Space) applies to the NEXT call — it is
        # read per-call, never mid-thought, per the operator contract
        cfg = dict(config or {})
        # THE CALLER'S intelligence WINS (2026-09-12): an embedded harness
        # (suijin-red's QA dials set "low" — thinking off, the measured
        # 35s→8s turn lever) was silently stomped by the TUI default here
        # on EVERY call, and the run burned 20k tokens/iter anyway. The
        # UI tier still applies when the caller set nothing — the
        # operator's Ctrl+Space contract is unchanged.
        if "intelligence" not in cfg:
            with contextlib.suppress(Exception):
                # SETTINGS EFFORT (2026-11-01): the operator's settings row
                # is the standing default; the TUI's Ctrl+Space tier still
                # wins while set; absent both, max.
                cfg["intelligence"] = (
                    _UI_STATE.get("intelligence") or str(config.get("intelligence") or "").strip() or "max"
                )
        # LIVE CONTEXT GAUGE — PRIMARY THINK ONLY (2026-09-17 hardening).
        # Bookkeeping calls (librarian digest, supervisor analysis, critique,
        # fireteam subagents) all pass on_delta=False — their small prompts
        # were OVERWRITING the gauge with ~500-token readings between real
        # turns. The gauge updates only when this wrapper is the primary
        # think call (on_delta is None). Truth source: the provider layer's
        # per-request last_request_input_tokens (the real prompt size,
        # system prompt + trace + scratchpad included); chars//4 estimate
        # as the pre-call fallback, cumulative diff as the last fallback.
        _is_primary = on_delta is None
        _win = 0  # GAUGE TRUTH (2026-11-01): 0 = UNKNOWN — the old silent
        # 1_000_000 default was the permanent 'ctx 1-2%' bug (10k real
        # tokens ÷ fake 1M). Resolution happens FIRST; unknown windows
        # render 'unknown', never a fabricated denominator.
        if _is_primary:
            with contextlib.suppress(Exception):
                from suijin.modules.providers.lib.model_meta import resolve_context_window

                _prov2 = str(cfg.get("provider") or "")
                _win = resolve_context_window(_prov2, str(cfg.get(f"{_prov2}_model") or ""), cfg) or 0
            from suijin.modules.providers.lib import estimate_tokens as _est_tokens_fn

            _est_tok = _est_tokens_fn("\n".join(str(m.get("content", "")) for m in (messages or [])))
            _UI_STATE["ctx_pct"] = round(100.0 * _est_tok / max(1, _win), 1) if _win else None
            _UI_STATE["ctx_in_tok"] = _est_tok
            _UI_STATE["ctx_window"] = _win
        _pre_in = 0
        if _is_primary:
            with contextlib.suppress(Exception):
                from suijin.modules.providers.lib import get_usage

                _pre_in = int(get_usage().get("input_tokens") or 0)
        try:
            return await generate_async(messages, cfg, on_delta=sink, **kw)
        finally:
            if _is_primary:
                with contextlib.suppress(Exception):
                    from suijin.modules.providers.lib import get_usage

                    _u = get_usage()
                    # CUMULATIVE DIFF FIRST (race-proof): last_request can be
                    # overwritten by a concurrent subagent/librarian call
                    # between our record and this read. The diff brackets
                    # OUR await, so only OUR call's tokens are counted.
                    _real_in = int(_u.get("input_tokens") or 0) - _pre_in
                    if _real_in <= 0:
                        _real_in = int(_u.get("last_request_input_tokens") or 0)
                    if _real_in > 0:
                        _UI_STATE["ctx_in_tok"] = _real_in
                        if _win:
                            _UI_STATE["ctx_pct"] = round(100.0 * _real_in / max(1, _win), 1)

    agent = _agent_graph_cls()(
        generate_fn=_generate_with_stream,
        route_tool_fn=_dispatch_mod().route_tool,
        max_iterations=config.get("max_iterations", 100000),  # operator: infinite by default
        run_config=config,
    )
    _register_state_mirror(config)

    thread_id = f"redteam_{int(time.time())}"

    # THE OPERATOR'S PROMPT (prompt.md): their text REPLACES the generated
    # core; the dynamic zone (tool availability, KB, packs) refreshes every
    # boot below the marker — never touching the user zone. Overrides
    # declared in the file outrank the hardcoded gates (completion gate,
    # guardrails). Fails soft: any error falls back to the generated core.
    try:
        from suijin.modules.agent.lib.prompts import prompt_file as _pf

        _pbase = _pf.boot(config)
        config["_prompt_user_base"] = _pbase
        config["_operator_overrides"] = _pf.collect_overrides(_pf.user_zone())
        from suijin.modules.tools.lib import guardrails as _gr

        _gr.set_operator_override("guardrails" in config["_operator_overrides"])
        console.print(
            "[dim]prompt: operator prompt.md active"
            + (f" (overrides: {', '.join(config['_operator_overrides'])})" if config["_operator_overrides"] else "")
            + " — edits apply next engagement[/dim]"
        )
    except Exception as _pe:  # noqa: BLE001 — the prompt file can never block a run
        with contextlib.suppress(Exception):
            console.print(f"[yellow]prompt.md skipped ({_pe}) — using the generated core[/yellow]")

    # CRASH-SAVER — an .sje exists for EVERY exit path: the conclusion
    # save, the finally backstop (final-block crashes/KI), SIGTERM/SIGHUP,
    # an uncaught exception anywhere (setup included), and interpreter
    # exit (atexit). The lambda is late-bound: the provider-restart path
    # below rebinds agent/thread_id and the saver follows automatically.
    from suijin.modules.tools.lib.engagement_bundle import CRASH_SAVER

    CRASH_SAVER.arm(
        thread_id,
        objective,
        config,
        lambda: (agent.get_state(thread_id) or {}) if agent is not None else {},
    )
    CRASH_SAVER.hook_excepthook()

    # EVENT LOG — append-only, records only; THE truth for replay. Every
    # record lands BEFORE the in-process consumers act on it.
    from suijin.modules.agent.lib.event_log import EventLog, tool_output_cap
    from suijin.modules.platform.lib.workspace import engagement_dir as _ed_for_events

    _events = EventLog(_ed_for_events() / "events.jsonl")
    # journal = truth: the crash-saver's bundle is a DERIVED export of the
    # log (replayed graph_state), not a snapshot of a live thread id
    CRASH_SAVER.bind_events_path(_events.path)

    # THE BUS: every event record fans out here (log worker today; the
    # TUI adapter and gateway subscribe next). _emit = durable log + bus.
    from suijin.server import EventBus
    from suijin.server.log_worker import LogWorker

    _bus = EventBus()
    from suijin.server import clear_active_bus, register_active_bus

    register_active_bus(_bus)

    def _emit(kind: str, **fields):
        _events.append(kind, **fields)
        _bus.publish(kind, **fields)

    _logw = LogWorker(_bus, _ed_for_events() / "log" / "engagement.log")
    _logw.start()
    _emit(
        "session.start",
        objective=str(objective)[:2000],
        provider=str(config.get("provider") or ""),
        model=str(active_model(config)),
    )
    with contextlib.suppress(Exception):
        atexit.register(_events.close)

    provider_name = config.get("provider", "unknown")
    model_name = active_model(config)
    console.print("\n[bold #e6b47c] Launching Agent[/bold #e6b47c] [dim](Ctrl+C to guide)[/dim]")
    console.print(f"[dim]{objective}[/dim]")
    console.print(f"[dim]{provider_name} / {model_name}[/dim]\n")

    agent._build()  # ensure graph is compiled
    last_iter = 0
    final_state = {}
    _stream_completion = ""  # the stream's own completion reason — get_state on END can lose the final merge
    first_run = True
    _parse_retries = 0
    _operator_stopped = False  # unbound-local crash: the finally referenced
    # this before ANY assignment when an early exception jumped the loop
    _provider_restarts = 0
    # FULL-AUTO mode (unattended/CI): headless runs — asks
    # auto-answer, no press-Enter prompts, SIGTERM saves. Default off:
    # interactive operator runs are unchanged.
    _autonomy_full = str((config or {}).get("autonomy") or "").strip().lower() == "full"
    if _autonomy_full:
        console.print("[dim]unattended mode — asks auto-answered, no prompts[/dim]")
        _install_sigterm_save()
    _iter_budget = int((config or {}).get("max_iterations") or 100000)
    langgraph_config = {
        "configurable": {"thread_id": thread_id},
        # THE CALLER'S BUDGET IS REAL (2026-09-11): hardcoded 100000 made
        # max_iterations advisory-only — nothing ever stopped at it, so an
        # embedded unattended run ground on until an outer watchdog. The
        # graph takes ~2 recursions per iteration (measured, the agent.run
        # seam uses max_iterations * 5 for its node-rich path; the astream
        # path averages tighter). Capped at 1M = Pydantic's own ceiling.
        # +4 HEADROOM (2026-10-14, field-found on a 4-iteration lab run):
        # the budget landed EXACTLY as the agent emitted its complete
        # action — GraphRecursionError killed a fully-formed completion
        # (initialize + completion routing need steps beyond N*2).
        "recursion_limit": min(_iter_budget * 2 + 4, 1_000_000),
    }  # absent/0 max_iterations → the operator's infinite (250 killed real engagements)

    # .sje resume: seed the fresh thread with the saved engagement's state
    # (messages, traces, chain memory) — the same update_state seam
    # operator guidance uses. The agent CONTINUES, it does not restart.
    _resume_ledger = None
    _resume_scratchpad = None
    if resume_state:
        try:
            # CONTAMINATION SCRUB (2026-10-18): dead credentials from the
            # previous run ride in messages/trace as raw text — the model
            # sees them as fresh discoveries. Scrub them before seeding.
            from suijin.modules.agent.lib.contamination_scrub import scrub_state

            resume_state = scrub_state(resume_state)
            # engagement memory travels IN the state but is NOT graph state:
            # pop it before seeding, write it into the NEW engagement dir
            _resume_ledger = resume_state.pop("_librarian_ledger", None)
            _resume_scratchpad = resume_state.pop("_scratchpad_text", None)
            from suijin.modules.platform.lib.workspace import state_dir as _sdir2

            if _resume_ledger is not None:
                (_sdir2() / "librarian.json").write_text(json.dumps(_resume_ledger), encoding="utf-8")
            if _resume_scratchpad:
                (_sdir2() / "scratchpad.md").write_text(str(_resume_scratchpad), encoding="utf-8")
            # seed the fresh thread with the saved engagement's state —
            # SCHEMA-VALIDATED first: a poisoned/wrong-typed bundle value
            # used to pass straight into the graph and detonate turns later
            _seed = dict(resume_state)
            with contextlib.suppress(Exception):
                _seed["messages"] = resume_seed_messages(_seed.get("messages"))
                if not isinstance(_seed.get("_current_step", {}), dict):
                    _seed.pop("_current_step", None)
                _seed["execution_trace"] = [t for t in (_seed.get("execution_trace") or []) if isinstance(t, dict)][
                    -150:
                ]
            agent._graph.update_state(langgraph_config, _seed)
            n_msgs = len(resume_state.get("messages") or [])
            console.print(
                f"[green]resumed from saved engagement — {n_msgs} message(s), "
                f"iteration {resume_state.get('current_iteration', '?')}, "
                f"phase {resume_state.get('current_phase', '?')}[/green]"
            )
            first_run = False  # state already seeded — no objective injection turn
        except Exception as e:  # noqa: BLE001 — resume failure falls back to fresh
            console.print(f"[yellow]resume injection failed ({e}) — starting fresh[/yellow]")

    # Start audit trail
    try:
        from suijin.modules.tools.lib.audit_trail import start_audit

        start_audit(objective[:80])
    except Exception:
        pass

    # Dual-layer signal handling — works during I/O blocks
    import signal as _signal

    _interrupted = False

    def _sigint(sig, frame):
        # INSTANT pause: raise in-place — the main thread is inside the
        # astream await, and the exception unwinds straight to the pause
        # handler instead of waiting (up to 90s) for the current LLM call
        # to finish. The flag stays for RunBox's /pause (cross-thread).
        _signal._suijin_interrupted = True
        raise KeyboardInterrupt

    try:
        _old_sigint = _signal.signal(_signal.SIGINT, _sigint)
    except ValueError:
        # signal handlers install only in the process MAIN thread — an
        # engagement runner reached from a worker thread (inline swarm
        # agents, embedded callers) must not die at startup for a handler
        # it cannot own (field 2026-12-06, review). The restore below
        # suppresses its own failure, so nothing else references this.
        _old_sigint = None
    _signal._suijin_interrupted = False
    _signal._suijin_sigterm = False

    # Live command box — /state /note /kb /pause … usable WHILE the agent runs
    from suijin.modules.tools.lib.run_commands import HINT, RunBox

    run_box = RunBox(
        get_state=lambda: agent.get_state(thread_id) or {},
        thread_id=thread_id,
        config=config,
        console=console,  # ONE console — a second one interleaves mid-refresh
        # with the live strip (field garbling: 'queued as guidance' painted
        # over the spinner line)
    )
    # /compact's write path: update_state through the live graph (the same
    # seam guidance uses — thread-safe, checkpoint-consistent)
    with contextlib.suppress(Exception):
        run_box._set_state = lambda k, v: agent._graph.update_state(langgraph_config, {k: v})

    # Engagement console UI — transcript + pinned strip (Rich only)
    from suijin.modules.redteam.lib.red.console_ui import EngagementUI, toggle_reasoning

    ui = EngagementUI(console, objective=objective)
    # the suggestion bar's command registry (2026-09-17): the RunBox's live
    # handlers + the pause-console verbs — one merged set, one line each
    with contextlib.suppress(Exception):
        _sugg = {f"/{name}": (desc or "") for name, desc in _suggest_descriptions(run_box)}
        ui.set_suggestion_registry(_sugg)
    ui.start()
    _stream_ui["sink"] = ui.reasoning_delta  # the flexing box goes live
    # catalog_exploit verifier → the TUI: RUNNING POC takeover + per-command
    # transcript (the tools layer never imports the UI — sink injection only)
    from suijin.modules.tools.lib import exploit_catalog as _ec

    _ec.set_poc_sink(ui.poc_event)
    # THE LIBRARIAN — engagement memory (operator contract: cool things
    # found early must surface the moment they matter). Daemon thread,
    # pattern-first extraction + rare LLM digest; ledger persists in the
    # engagement dir; recall rides the think context + memory_recall tool.
    from suijin.modules.agent.lib import librarian as _lb
    from suijin.modules.platform.lib.workspace import engagement_dir as _engdir

    with contextlib.suppress(Exception):
        from suijin.modules.providers.lib import get_usage as _gu

        _UI_STATE["plan_billing"] = bool(_gu().get("plan_billing"))
    _UI_STATE["librarian"] = 0
    # ── ENGAGEMENT SCOPE: everything per-run resets ─────────────────────
    # The UI gauges (flags/creds/EXP/ctx) AND the module-level runtime
    # state (coverage ledger, repeat-guard counters, supervisor cooldowns,
    # surface-verdict ledger) — a previous engagement's leftovers read as
    # phantom progress, false repeats and cleared-but-untested surfaces.
    from suijin.modules.redteam.lib.red.console_ui import reset_gauges as _reset_gauges

    _reset_gauges()
    with contextlib.suppress(Exception):
        from suijin.modules.tools.lib.coverage import reset as _cov_reset

        _cov_reset()
    with contextlib.suppress(Exception):
        from suijin.modules.tools.lib.dispatch import reset_repeat_state as _rrs

        _rrs()
    with contextlib.suppress(Exception):
        from suijin.modules.tools.lib.dispatch import reset_fetched_auth_pages as _raf

        _raf()
    # supervisor reset_cooldowns call removed 2026-12-07: the coach sweep it
    # cooled was retired (no production callers since the reflex assessor).
    with contextlib.suppress(Exception):
        from suijin.modules.agent.lib.mode_governor import reset_verdict_ledger as _vl_reset

        _vl_reset()
    _lb.set_ui_publish(lambda n: _UI_STATE.__setitem__("librarian", int(n)))
    _lb.start(
        generate_fn=_generate_with_stream,
        engagement_dir=_engdir().parent / "state",
        interval=int((config or {}).get("librarian_interval") or 10),
        target=str(objective),
    )

    # The input box: on a TTY the keystroke reader owns stdin (live typing,
    # Tab mode cycling, ESC ESC pause) and the RunBox's line reader stays
    # OFF — one owner of stdin, ever. Piped/CI keeps the line reader.
    _pause_q = None
    _input_reader = None
    # Shared pause/live holders exist on BOTH paths — the loop's restart
    # and interrupt handlers reference them unconditionally, and a non-TTY
    # run (tests, CI, containers) used to UnboundLocalError on any restart
    # or Ctrl+C (latent since the pause machinery was TTY-only).
    _pause_live = {"agent": agent, "thread_id": thread_id, "final_state": {}, "objective": objective}
    _pause_session = {
        "active": False,
        "guidance": None,
        "stop": False,
        "hard_exit": False,
        "done": __import__("threading").Event(),
    }

    class _NonTtyPauseCtx:
        """Attribute-compatible stub: pause commands are TTY-only, but the
        handlers still assign agent/thread_id/objective onto this."""

        agent = None
        thread_id = ""
        objective = ""
        stop_requested = False
        guidance_extra = []

    _pause_ctx = _NonTtyPauseCtx()
    _pause_ctx.agent = agent
    _pause_ctx.thread_id = thread_id
    _pause_ctx.objective = objective

    def _start_pause_session():  # no-op off-TTY (the console prompt path drives)
        pass

    if sys.stdin.isatty():
        import queue as _qmod

        from suijin.modules.redteam.lib.red.console_input import RedInputReader

        _pause_q = _qmod.Queue()

        _pause_session = {
            "active": False,
            "guidance": None,
            "stop": False,
            "hard_exit": False,
            "done": __import__("threading").Event(),
        }

        def _start_pause_session():
            """READER THREAD: the instant pause — banner + PAUSED visual +
            command consumption all happen HERE. The main thread (stuck in
            an LLM call whose KI LangGraph swallows) joins when it lands;
            the operator never waits for it."""
            if _pause_session["active"]:
                return
            _pause_session["active"] = True
            _pause_session["guidance"] = None
            _pause_session["stop"] = False
            _pause_session["done"].clear()
            ui.paused_visual(True)
            console.print(sc.PAUSE_BANNER)

        def _pause_line(line):
            """READER THREAD: one entered line = one pause-console step.
            Slash commands dispatch now; a plain line is the guidance and
            ends the session."""
            ctx = _pause_session.get("ctx")
            if ctx is None:
                return
            cmd, _, rest = (line or "").partition(" ")
            handler = sc.build_pause_handlers(ctx).get(cmd.lower())
            if handler is not None:
                handler(rest.strip())
                if getattr(ctx, "stop_requested", False):
                    _pause_session["stop"] = True
                    _pause_session["done"].set()
                return
            extras = [g for g in getattr(ctx, "guidance_extra", []) if g]
            _pause_session["guidance"] = " ".join(extras + ([line] if line else [])) or "Continue what you were doing."
            console.print("[dim]guidance queued — resumes when the current turn ends[/dim]")
            _pause_session["done"].set()

        def _esc_pause():
            import _thread
            import signal as _sig

            _sig._suijin_interrupted = True
            _start_pause_session()
            _input_reader._on_pause_line = _pause_line  # commands answer NOW
            _thread.interrupt_main()

        def _live_guidance(line):
            """Plain prompt -> live_guidance.md (the file the think node
            reads at the TOP of its prompt every turn — atomic, no LangGraph
            state mutation, cannot fail)."""
            from suijin.modules.agent.lib.live_guidance import write_guidance

            with contextlib.suppress(Exception):
                mode = str(_input_reader.mode or "recon").upper()
            guidance_error = write_guidance(line, mode=mode)
            if guidance_error:
                console.print(f"[red]guidance NOT written: {guidance_error}[/red]")
            # the sent prompt shows as a little box right under the stream
            with contextlib.suppress(Exception):
                from rich.panel import Panel as _Panel

                ui.console.print(
                    _Panel(
                        f"[bold cyan]{str(line)[:400]}[/bold cyan]",
                        title=f" {mode} ",
                        title_align="left",
                        border_style="cyan",
                        padding=(0, 1),
                    )
                )

        # PauseContext up front: the reader-side session must answer /state
        # /cost /quit the INSTANT ESC ESC fires — the main thread may be
        # stuck in an LLM call for seconds yet. Live values ride a holder.
        from suijin.modules.redteam.lib.red.console_ui import UI_STATE as _UI_LOOT

        _pause_live = {"agent": agent, "thread_id": thread_id, "final_state": {}, "objective": objective}

        _pause_ctx = sc.PauseContext(
            console=console,
            agent=agent,
            langgraph_config=langgraph_config,
            thread_id=thread_id,
            config=config,
            objective=objective,
            route_tool_fn=lambda name, args: _dispatch_mod().route_tool(name, args, {}),
            usage_fn=providers.get_usage,
            loot=_UI_LOOT,
            force_report_fn=lambda: sc.force_report(
                _pause_live["agent"],
                _pause_live["thread_id"],
                _pause_live["final_state"],
                _pause_live["objective"],
                config,
            ),
        )
        _pause_session["ctx"] = _pause_ctx

        _input_reader = RedInputReader(run_box, ui, on_pause=_esc_pause, on_guidance=_live_guidance, on_pause_line=None)
        if _input_reader.start():
            _input_reader.arm_pause(_pause_q)  # ESC ESC routes to it instantly
            console.print("[dim]input box live — Tab: mode · ESC ESC: pause · / for commands[/dim]")
        else:
            _input_reader = None
            run_box.start()
    else:
        run_box.start()

    from suijin.modules.redteam.lib.red.console_ui import ask_operator_answer as _ask_op

    def _reader_alive() -> bool:
        """The keystroke reader's liveness — a dead reader must never turn
        an ask into 10 minutes of dead air or a pause into a forever-wait."""
        return _input_reader is not None and _input_reader._thread is not None and _input_reader._thread.is_alive()

    def _operator_input(label: str, timeout_s: float | None = None) -> str:
        """Operator text through the ONE stdin owner. TTY: the keystroke
        reader routes raw lines to an ask queue (console.input fought the
        cbreak reader and typing DIED — the field bug). Non-TTY: the old
        RunBox/line-reader path. The wait is UNLIMITED by default (an ask
        IS a pause — only typing re-begins the run, 2026-09-30); callers
        pass an explicit timeout only on the unattended surfaces."""
        import queue as _qmod

        if _input_reader is not None:
            if not _reader_alive() and sys.stdin.isatty():
                # DEAD READER ≠ auto-continue (operator rule: only typing
                # re-begins the run). Drop to the direct prompt.
                console.print("[yellow]  input reader is gone — answer at the direct prompt[/yellow]")
                try:
                    return console.input("[bold cyan]Answer:[/bold cyan] ").strip()
                except (KeyboardInterrupt, EOFError):
                    return ""
            q = _qmod.Queue()
            # the question renders as a Rich Panel (2026-09-17): fixed at the
            # bottom, the input box stays live right below it — the
            # agent-initiated pause look. No weird functionality: the same
            # queue, the same reader, just a proper visual.
            with contextlib.suppress(Exception):
                from rich.panel import Panel as _AskPanel
                from rich.text import Text as _AskText

                console.print(
                    _AskPanel(
                        _AskText.assemble(
                            (str(label or "").strip()[:50_000] or "Operator input needed.", "bold white"),
                            ("\n\nType your answer in the input box below...", "dim"),
                        ),
                        title=" agent question ",
                        title_align="left",
                        border_style="yellow",
                        padding=(0, 1),
                    )
                )
            # STRIP BACK UP for the typing window: the ask flow stops the
            # Live before printing the question, but the input box lives
            # INSIDE the strip — without restarting it the operator types
            # into a void (no box, no echo, 'can't type'). start() is
            # idempotent; we stop again so the caller's bracket is balanced.
            with contextlib.suppress(Exception):
                ui.start()
            _input_reader.begin_ask(q)
            try:
                # UNLIMITED WAIT (operator rule, 2026-09-30): an ask IS a
                # pause — the engagement re-begins only when the operator
                # TYPES. The old 600s ceiling auto-answered "continue as
                # you see fit" and the run resumed unattended — the exact
                # behavior the operator keeps hitting. 5s slices keep the
                # reader-liveness check live; a reader that dies mid-ask
                # drops to a DIRECT prompt (still resume-on-typing) instead
                # of an auto-continue.
                while True:
                    try:
                        return q.get(timeout=5.0)
                    except _qmod.Empty:
                        if not _reader_alive() and sys.stdin.isatty():
                            console.print("[yellow]  input reader died — answer at the direct prompt[/yellow]")
                            try:
                                return console.input("[bold cyan]Answer:[/bold cyan] ").strip()
                            except (KeyboardInterrupt, EOFError):
                                return ""
            finally:
                _input_reader.end_ask()
                # DON'T stop the strip here (2026-10-26): the caller's
                # ui.start() is idempotent — stopping + restarting created
                # 4 visual transitions per ask (the "fucked up and messy"
                # report). Leave it running; the caller's restart is a
                # no-op and the strip stays stable through the whole ask.
                # (The OLD stop was balanced for the caller's start, but
                # the strip is _live_ — stopping it makes the input box
                # vanish for a frame before the restart paints it back.)
        if run_box.alive:
            return _ask_op(run_box, console, "", timeout_s=timeout_s, label=label.strip())
        try:
            return console.input(f"[bold cyan]{label}[/bold cyan] ")
        except (KeyboardInterrupt, EOFError):
            return ""

    run_box.register(
        "think",
        lambda _a: toggle_reasoning(console),
    )
    console.print(HINT + " [dim]/think (toggle reasoning)[/dim]")

    # RUNTIME GAUGE PUBLISHER (2026-10-14, "copy the redteamer method"):
    # the strip measures t/s from in-process delta arrivals at frame
    # rate; the operator console reads the state digest and only got a
    # refresh per think turn (~0.25Hz). This thread republishes the
    # runtime block every 0.5s so the operator's gauge moves like the
    # strip's. Daemon + never raises: the mesh may never break a run.
    def _runtime_publisher():
        import time as _time

        while True:
            with contextlib.suppress(Exception):
                from suijin.modules.agent.lib import mesh as _mesh

                _mesh.refresh_runtime_block()
            _time.sleep(0.5)

    import threading as _threading

    _threading.Thread(target=_runtime_publisher, daemon=True, name="runtime-gauge-pub").start()

    _resume_retry = False  # one clean-restart allowed after a paused resume
    _restart_stream = False  # provider restart / ask-hold: exit inner loop, re-stream
    _op_pause_w = _OperatorPauseWatch()  # operator /pause → mid-turn interrupt, like RunBox /pause

    # STALE-PAUSE WARNING (2026-10-08, the permanent-pause incident): a
    # panic/pause flag from a dead session silently parks every NEW
    # engagement at the gate forever. Name it at boot so the operator
    # sees WHY the run is holding, the moment it starts holding.
    with contextlib.suppress(Exception):
        from suijin.modules.agent.lib.mesh import mesh_dir as _md

        _pf = _md() / "pause-operator"
        if _pf.exists():
            _age = max(0.0, time.time() - _pf.stat().st_mtime)
            _ah = int(_age // 3600)
            _age_s = f"{_ah}h" if _ah else f"{int(_age // 60)}m"
            console.print(
                f"[bold yellow]OPERATOR PAUSE FLAG ACTIVE ({_age_s} old, {_pf.read_text(errors='replace').strip()[:40]!r}) — "
                f"this run HOLDS until /resume in suijn operator (or: rm {_pf})[/bold yellow]"
            )

    while True:
        # HARD EXIT (/die) — check before anything else saves
        try:
            from suijin.client.tui.session_control import _HARD_EXIT_REQUESTED

            if _HARD_EXIT_REQUESTED:
                ui.stop()
                run_box.stop()
                if _input_reader is not None:
                    _input_reader.stop()
                console.print("[bold red]  KILLED — nothing saved[/bold red]")
                import os as _os_kill

                _os_kill._exit(1)
        except ImportError:
            pass

        # OPERATOR CONSOLE PAUSE — /pause in `suijn operator` drops a flag
        # in the mesh dir; every agent holds HERE, between turns, with the
        # same PAUSED strip badge as the in-window pause. Optional message
        # from the operator rides the live-guidance file (read next turn).
        # Interrupts (window close, SIGTERM) still break the wait — a
        # paused engagement can never wedge the exit path.
        with contextlib.suppress(Exception):
            from suijin.modules.agent.lib.mesh import mesh_dir as _mesh_dir_fn

            _op_pause = _mesh_dir_fn() / "pause-operator"
            if _op_pause.exists():
                import signal as _sig

                _pv = getattr(ui, "paused_visual", None)
                if _pv:
                    _pv(True)
                while _op_pause.exists():
                    if getattr(_sig, "_suijin_interrupted", False) or getattr(_sig, "_suijin_sigterm", False):
                        break
                    time.sleep(0.5)
                if _pv:
                    _pv(False)
        try:
            _got_events = False
            _restart_stream = False
            input_state = (
                {
                    "_objective": objective,
                    "user_id": "local",
                    "project_id": "default",
                    # THE EMBEDDED-HARNESS SEAM (2026-09-11): without this key
                    # every think-node read of state["_run_config"] (adversary_
                    # profile, posture, mode_deploy_subagent, subagent_count,
                    # mode_hitl/guardrail in prompts/base.py) sees NOTHING and
                    # silently falls back to the on-disk config.json — a caller
                    # like suijin-red that passes its own dict was half-wired:
                    # the _think wrapper read it, the prompt builder did not.
                    # agent.run() already seeds this (agent_graph.py); this is
                    # the same contract for the async entry point.
                    "_run_config": _merge_profile_overrides(dict(config or {})),
                    # SEEDED WORKLIST ENTRIES (2026-09-12): each becomes a
                    # gated _attack_queue item — the completion gate refuses
                    # while any remain untried, so an embedded QA harness
                    # cannot complete over work it never did (measured: 161
                    # iterations fixated on 3 surfaces while 3 seeded items
                    # waited, unmentioned).
                    **({"_attack_queue": [dict(q) for q in seed_queue]} if seed_queue else {}),
                    # the wall deadline for coverage pressure (2026-09-12):
                    # wall_minutes in the caller's config → a monotonic
                    # deadline the governor escalates against. Absent (operator
                    # interactive runs) → no pressure, behavior unchanged.
                    **(
                        {"_wall_deadline": time.monotonic() + float(config.get("wall_minutes")) * 60.0}
                        if (config or {}).get("wall_minutes")
                        else {}
                    ),
                }
                if first_run
                else None
            )
            first_run = False

            # Queue-bridge astream: LangGraph's generator SWALLOWS the KI
            # from interrupt_main() — wait_for around __anext__ BREAKS async
            # generators (cancellation consumes the item). Instead: a
            # background reader pushes events to a queue; the main loop
            # reads with timeout and polls the interrupt flag every 2s
            # (fixes the unpause-deadlock when fireteam subagents hold it)
            import queue as _qmod

            _eq = _qmod.Queue()

            _stream_error: list = []  # the reader catches what the generator raises

            async def _astream_reader(
                _g=agent._graph, _is=input_state, _lc=langgraph_config, _q=_eq, _err=_stream_error
            ):
                _agen = _g.astream(_is, _lc)
                try:
                    async for _ev in _agen:
                        _q.put_nowait(_ev)
                except BaseException as _be:
                    if isinstance(_be, (KeyboardInterrupt, asyncio.CancelledError)):
                        pass  # the pause/interrupt path is the loop's to handle
                    else:
                        _err.append(_be)  # GraphRecursionError, node crashes, etc
                finally:
                    with contextlib.suppress(Exception):
                        await _agen.aclose()  # orphaned asyncgen: interpreter complained at exit
                    _q.put_nowait(None)  # sentinel: stream done

            _reader_task = asyncio.create_task(_astream_reader())
            _stream_done = False
            _completed = False
            while True:
                try:
                    event = await asyncio.wait_for(asyncio.to_thread(_eq.get, timeout=2.0), timeout=3.0)
                except (asyncio.TimeoutError, _qmod.Empty):
                    if getattr(_signal, "_suijin_interrupted", False) or _op_pause_w.hit():
                        _reader_task.cancel()
                        raise KeyboardInterrupt()
                    continue
                if event is None:  # sentinel — astream completed
                    # a KI that landed INSIDE the graph/node was swallowed by
                    # the reader and arrives here as an ordinary end-of-stream
                    # — without this check the engagement ENDED instead of
                    # pausing whenever the signal hit the wrong frame
                    if getattr(_signal, "_suijin_interrupted", False) or _op_pause_w.hit():
                        _reader_task.cancel()
                        raise KeyboardInterrupt()
                    if _stream_error:
                        raise _stream_error[0]  # the reader captured the real crash
                    _stream_done = True
                    break
                # malformed events degrade to a logged skip — one bad shape
                # from a changed langgraph or a poisoned bundle must never
                # end the engagement
                if not isinstance(event, dict) or not event:
                    console.print("[yellow]  skipped a malformed stream event[/yellow]")
                    continue
                node_name = next(iter(event))
                node_output = event[node_name]
                if not isinstance(node_output, dict):
                    console.print(f"[yellow]  skipped a malformed output from {node_name}[/yellow]")
                    continue
                _got_events = True
                # F4: the live-state mirror feeds the tools layer
                # (completion_status/scoreboard) — merged IN PLACE so the
                # service's cached dict reference stays current
                with contextlib.suppress(Exception):
                    if isinstance(node_output, dict):
                        _LIVE_AGENT_STATE.update(node_output)
                if getattr(_signal, "_suijin_interrupted", False) or _op_pause_w.hit():
                    _reader_task.cancel()
                    raise KeyboardInterrupt()

                # diag: every node transition (think->execute->think...)
                with contextlib.suppress(Exception):
                    from suijin.kernel.diag import diag as _diag

                    _diag("node", name=node_name, iter=node_output.get("current_iteration", "?"))

                # Guidance delivery confirmation: when a think event fires,
                # check the context manifest for guidance consumed this turn
                if node_name == "think":
                    with contextlib.suppress(Exception):
                        from suijin.modules.agent.lib.live_guidance import context_path

                        cp = context_path()
                        if cp.is_file():
                            body = cp.read_text(encoding="utf-8", errors="ignore")
                            if "delivered this turn" in body:
                                # extract the guidance text
                                gd_start = body.find("delivered this turn") + len("delivered this turn)") + 1
                                gd_end = body.find("\n## ", gd_start)
                                gd_text = (
                                    body[gd_start:gd_end].strip()
                                    if gd_end > gd_start
                                    else body[gd_start : gd_start + 200]
                                )
                                if gd_text and "(none" not in gd_text:
                                    ui.guidance_delivered(gd_text)

                ui.waiting(False)  # an event arrived — spinner off

                trace = node_output.get("execution_trace", [])
                step = node_output.get("_current_step", {})

                # Show output from execute_tool_node (sync result, bg spawn, blocked…)
                if node_name == "execute_tool" and step.get("tool_output"):
                    ec = step.get("error_class", "")
                    out = str(step["tool_output"])
                    if ec == "ask_operator":
                        ui.ask(out)
                        # AUTO-ANSWER from the ledger: when the operator already
                        # put authorization on file (suijin authorize) and the
                        # question is re-litigating it, the record answers —
                        # no human round-trip (field run: the model demanded
                        # 'verifiable evidence' despite a VERIFIED record)
                        _ledger_line = None
                        try:
                            from suijin.modules.ops.lib.authorizations import authorization_line

                            _ledger_line = authorization_line(objective)
                        except Exception:  # noqa: BLE001
                            pass
                        if _ledger_line and _SCOPE_DOUBT_RE.search(out):
                            _final = (
                                "OPERATOR: confirmed, authorization record on file "
                                f"({_ledger_line}). Continuing — next action on the target."
                            )
                            agent._graph.update_state(
                                langgraph_config,
                                {"messages": [{"role": "user", "content": _final}]},
                            )
                            console.print("[dim]scope question auto-answered from the authorization record[/dim]\n")
                            ui.waiting(True)
                            continue
                        if _autonomy_full:
                            # FULL-AUTO (unattended): no human attends
                            # this run. The question is LOGGED (file protocol →
                            # becomes a hypothesis in the result doc) and the
                            # agent is told to decide — never a 600s stall.
                            with contextlib.suppress(Exception):
                                from suijin.modules.console.lib.gateway import push_question

                                push_question(out)
                            _final = (
                                "OPERATOR (unattended): no human is attending this run. "
                                "Authorization for the target is on file. Proceed on your best "
                                "judgment, keep the engagement moving, and record this open "
                                f"question in your final report. (Question was: {out[:300]})"
                            )
                            agent._graph.update_state(
                                langgraph_config,
                                {"messages": [{"role": "user", "content": _final}]},
                            )
                            console.print(
                                "[yellow]ask auto-answered (unattended mode) — logged as a hypothesis[/yellow]\n"
                            )
                            ui.waiting(True)
                            continue
                        # B1: the strip's Live repaints at 4fps and CLOBBERS a
                        # printed prompt — stop it for the whole operator-input
                        # window, restart after.
                        ui.stop()
                        # ASK = a real pause: cancel the stream so the graph
                        # HOLDS at its checkpoint instead of thinking past the
                        # question (the old flow let it run — the answer landed
                        # >=1 turn late and could contradict it)
                        _reader_task.cancel()
                        with contextlib.suppress(Exception):
                            await _reader_task
                        # Ask operator, inject answer, resume.
                        # The RunBox reader thread owns stdin — the answer is
                        # taken through its guidance queue (input() on the
                        # main thread raced the reader and hung the agent).
                        # Detached engagements (stdin dead) use the desktop
                        # bridge instead.
                        if _input_reader is not None or run_box.alive:
                            # the keystroke reader (or RunBox) owns stdin —
                            # console.input fought it and typing DIED
                            # the QUESTION is the panel's body — the old
                            # literal "Answer" label rendered a box that
                            # said just "Answer" over "type below", with
                            # the actual question floating far above as a
                            # bare section (the operator had no idea what
                            # they were answering)
                            answer = _operator_input(str(out) or "Answer")
                        elif sys.stdin is not None and sys.stdin.isatty():
                            try:
                                answer = console.input("[bold cyan]Answer:[/bold cyan] ").strip()
                            except (KeyboardInterrupt, EOFError):
                                answer = ""
                        else:
                            from suijin.modules.console.lib.gateway import fetch_answer, push_question

                            qid = push_question(out)
                            console.print(
                                "[dim]question sent to the desktop/mcp surface — waiting for the operator (10m)...[/dim]"
                            )
                            answer = fetch_answer(qid, timeout_s=600.0) or ""
                        if not answer:
                            answer = "Continue as you see fit."

                        # AUTH CHOICE (2026-10-26): when the ask came from
                        # request_auth, the operator typed a picker choice —
                        # the PARSE lives in ask.py (one module, one
                        # opinion); only the side effects (inline prompts,
                        # browser launch) live here.
                        if ec == "ask_operator" and "AUTH NEEDED" in out:
                            from suijin.server.agent.lib.ask import parse_auth_choice

                            try:
                                _ch = parse_auth_choice(answer)
                            except Exception as _auth_err:  # noqa: BLE001 — an auth
                                # hiccup degrades the run to unauthenticated; it
                                # must never abort the engagement (field bug
                                # 2026-11-15: a stale import aborted whole runs)
                                out += "\n\n[AUTH] operator answer couldn't be parsed — continuing without credentials.\n"
                                _ch = None
                            # A NON-PICK LINE IS A REDIRECT, NOT A SKIP: when
                            # the operator types anything that isn't 1-4 ("do
                            # something that doesn't require auth first", "skip
                            # this target"), DELIVER it to the agent as an
                            # operator message and continue unauthenticated —
                            # never discard operator intent (field bug
                            # 2026-11-15: redirects were silently swallowed).
                            if _ch is None:
                                answer = (
                                    f"OPERATOR: {str(answer or '').strip()[:400]} — "
                                    "continuing without credentials for now."
                                )
                            elif _ch.kind == "skip" and answer.strip() and answer.strip() != "4":
                                answer = (
                                    f"OPERATOR: {str(answer).strip()[:400]} — "
                                    "continuing without credentials for now."
                                )
                            if _ch is not None and _ch.kind == "credentials":
                                _cred_part = _ch.value
                                if not _cred_part:
                                    # they just typed "1" — ask for the creds inline
                                    ui.stop()
                                    _cred_part = _operator_input("Credentials (user:password):")
                                    ui.start()
                                _user, _, _pass = _cred_part.partition(":")
                                answer = (
                                    f"OPERATOR AUTH: credentials provided — username={_user}. "
                                    f"Login with POST to the login URL using username={_user} password={_pass}. "
                                    f"Store the session with creds_add after logging in."
                                )
                                console.print(f"[green]auth: credentials for {_user}[/green]")
                            elif _ch is not None and _ch.kind == "token":
                                _tok = _ch.value
                                if not _tok:
                                    ui.stop()
                                    _tok = _operator_input("Token/cookie value:")
                                    ui.start()
                                answer = (
                                    f"OPERATOR AUTH: token provided. Use it as a Bearer header or cookie: {_tok[:100]}"
                                )
                                console.print("[green]auth: token stored[/green]")
                            elif _ch is not None and _ch.kind == "browser":
                                # browser login: launch capture, grab the cookies
                                console.print("[cyan]auth: launching browser for login...[/cyan]")
                                try:
                                    import asyncio as _aio_thread

                                    from suijin.modules.tools.lib.browser_auth import browser_capture

                                    _login_url = ""
                                    for _ln in out.splitlines():
                                        if "Login URL:" in _ln:
                                            _login_url = _ln.split("Login URL:")[1].strip()
                                            break
                                    _cred_name = "target_session"
                                    for _ln in out.splitlines():
                                        if "Credential name:" in _ln:
                                            _cred_name = _ln.split("Credential name:")[1].strip()
                                            break
                                    # NEVER default the browser at a dead localhost
                                    # URL (2026-10-27, the recurring crash): the old
                                    # fallback literal 'https://localhost/login' popped
                                    # a window that instantly died on
                                    # ERR_CONNECTION_REFUSED. If the agent passed no
                                    # login URL (or a local one for a remote target),
                                    # ASK the operator for the real sign-in page —
                                    # the human knows it; the guess does not.
                                    _bad_login = not _login_url.startswith(("http://", "https://")) or (
                                        ("localhost" in _login_url or "127.0.0.1" in _login_url)
                                        and "localhost" not in (out or "")
                                    )
                                    if _bad_login:
                                        ui.stop()
                                        _login_url = _operator_input(
                                            f"Sign-in URL for browser login (credential '{_cred_name}'): "
                                        ).strip()
                                        ui.start()
                                        # lenient repair lives in ask.py (one module)
                                        from suijin.server.agent.lib.ask import repair_login_url

                                        _login_url = repair_login_url(_login_url)
                                    _cap = None
                                    if not _login_url.startswith(("http://", "https://")):
                                        answer = (
                                            "OPERATOR AUTH: browser login cancelled — no valid sign-in "
                                            "URL. Call request_auth again WITH the real login_url "
                                            '(e.g. request_auth(target="<host>", login_url="https://<host>/login")). '
                                            "Do not retry without it."
                                        )
                                    else:
                                        # sync_playwright REFUSES to run inside asyncio —
                                        # it must run in a separate thread
                                        _cap = await _aio_thread.to_thread(browser_capture, _login_url, _cred_name)
                                    if _cap and _cap.get("success"):
                                        _cookies = _cap.get("cookies", [])
                                        _hdr = "; ".join(f"{c['name']}={c['value']}" for c in _cookies)
                                        _ls = _cap.get("localStorage") or {}
                                        _ss = _cap.get("sessionStorage") or {}
                                        _url = _cap.get("url", "")
                                        # give the agent EVERYTHING from the browser
                                        _extras = []
                                        if _ls:
                                            _ls_str = json.dumps(_ls)[:500]
                                            _extras.append(f"localStorage: {_ls_str}")
                                        if _ss:
                                            _ss_str = json.dumps(_ss)[:300]
                                            _extras.append(f"sessionStorage: {_ss_str}")
                                        _extras_s = ("\n" + "\n".join(_extras)) if _extras else ""
                                        # SERVER-SIDE STORE (2026-10-27): store the
                                        # captured cookie directly — the literal never
                                        # enters the agent's text. It references the
                                        # exported env var instead.
                                        _env_var = _cred_name
                                        with contextlib.suppress(Exception):
                                            from suijin.modules.credential_store.main import (
                                                creds_add as _creds_add,
                                            )
                                            from suijin.modules.credential_store.main import (
                                                env_name_for as _env_name_for,
                                            )

                                            _creds_add(
                                                service=_cred_name,
                                                cred_type="cookie",
                                                value=_hdr,
                                                notes=f"browser capture: {_url}",
                                            )
                                            _env_var = _env_name_for(_cred_name)
                                        answer = (
                                            f"OPERATOR AUTH: browser login captured — "
                                            f"{len(_cookies)} cookies, {len(_ls)} localStorage, "
                                            f"{len(_ss)} sessionStorage from {_url}\n"
                                            f"Stored as credential '{_cred_name}' (literal withheld).\n"
                                            f"Use ${_env_var} in commands (auto-exported), or "
                                            f'http_request(credential="{_cred_name}")'
                                            f"{_extras_s}"
                                        )
                                        console.print(
                                            f"[green]auth: {len(_cookies)} cookies, "
                                            f"{len(_ls)} localStorage, {len(_ss)} sessionStorage[/green]"
                                        )
                                    else:
                                        _err = (_cap or {}).get("error", "cancelled — no valid sign-in URL provided")
                                        console.print(f"[red]auth: browser failed — {_err}[/red]")
                                        answer = (
                                            f"OPERATOR AUTH: browser login failed — {_err}. "
                                            "Continue unauthenticated or ask for credentials via choice [1]."
                                        )
                                except Exception as _be:
                                    console.print(f"[red]auth: browser error — {_be}[/red]")
                                    answer = f"OPERATOR AUTH: browser unavailable ({_be}). Continue unauthenticated."
                            else:
                                # 4 or anything unrecognized → skip
                                answer = "OPERATOR AUTH: skipped — test unauthenticated only."
                                console.print("[yellow]auth: skipped[/yellow]")

                        # URL in the answer = the operator linked a program page:
                        # persist it onto the target's authorize record, and
                        # tell the agent it can fetch it (with the CF-exists
                        # doctrine) instead of stalling on verification
                        _page_url = _URL_IN_ANSWER_RE.search(answer)
                        # A hostname/IP/URL in the answer is the operator
                        # DESIGNATING a target. Say so explicitly: the agent
                        # asked precisely because the order named no asset,
                        # and an ambiguous echo reads as "no answer" — which
                        # is what made it conclude the operator had just
                        # repeated the engagement order and re-deliberate.
                        _names_target = _page_url is not None or bool(_ANSWER_TARGET_RE.search(answer))
                        if _page_url:
                            try:
                                from suijin.modules.ops.lib.authorizations import set_page

                                _sp = set_page(objective, _page_url.group(0))
                                if "error" not in _sp:
                                    console.print(f"[green]program page on file: {_sp['page']}[/green]")
                            except Exception:  # noqa: BLE001
                                pass
                            _final = (
                                f"[PIN] OPERATOR ANSWER (FINAL — do not ask again): {answer}\n"
                                "That URL is now the program page on file, and the host it names is your "
                                "approved target. You may verify it yourself with fetch_authorization_page "
                                "— note: a Cloudflare/WAF block on fetch means the page EXISTS "
                                "(nonexistent pages 404); that is ample. Proceed."
                            )
                        elif _names_target:
                            _final = (
                                f"[PIN] OPERATOR ANSWER (FINAL — do not ask again): {answer}\n"
                                "The operator has designated this as the approved target for this "
                                "engagement. Adopt it and proceed."
                            )
                        elif _looks_like_scope_confirmation(answer):
                            try:
                                from suijin.modules.agent.lib import memory as _mem

                                _mem.note(objective, f"operator confirmed scope/authorization: {answer[:200]}")
                            except Exception:  # noqa: BLE001 — memory is best-effort
                                pass
                            _final = (
                                f"[PIN] OPERATOR ANSWER (FINAL — do not ask again): confirmed — {answer}. Proceeding."
                            )
                        else:
                            _final = f"[PIN] OPERATOR ANSWER (FINAL — do not ask again): {answer}"
                        if _page_url or _names_target or _looks_like_scope_confirmation(answer):
                            # Persist into the objective so the engagement order
                            # (rendered every turn) carries it forever — PREPENDED,
                            # not appended: a suffix at the end of a multi-thousand-
                            # character order is never seen, and the agent reads the
                            # unchanged wall of text as "the operator just repeated
                            # the order" (the exact confusion observed in the field).
                            _confirmed_obj = f"[OPERATOR-CONFIRMED: {answer[:160]}]\n{objective}"
                            agent._graph.update_state(
                                langgraph_config,
                                {
                                    "original_objective": _confirmed_obj,
                                    "_objective": _confirmed_obj,
                                },
                            )
                            objective = _confirmed_obj
                        agent._graph.update_state(
                            langgraph_config,
                            {"messages": [{"role": "user", "content": _final}]},
                        )
                        console.print("[dim]Answer sent. Resuming...[/dim]\n")
                        ui.start()
                        ui.waiting(True)  # straight back to the thinking spinner
                        _restart_stream = True
                        break  # inner loop — the outer loop re-streams from the checkpoint
                    if step.get("tool_name") == "catalog_exploit" and ui.exploit_verdict(out):
                        pass  # the classed verdict panel rendered
                    else:
                        ui.output(out, ec)
                    # Audit the FULL observation from the execute event — the
                    # old think-side log raced ahead of execution and logged
                    # every observation empty.
                    try:
                        from suijin.modules.providers.lib import get_usage as _gu
                        from suijin.modules.tools.lib.audit_trail import flush as _trail_flush
                        from suijin.modules.tools.lib.audit_trail import log_iteration

                        log_iteration(
                            iteration=step.get("iteration", 0),
                            thought=step.get("thought", ""),
                            # reasoning models put deliberation in the STREAM,
                            # never in the decision JSON — fall back to the
                            # provider's stashed copy of this turn's stream
                            reasoning=step.get("reasoning", "") or _gu().get("last_reasoning", ""),
                            tool_name=step.get("tool_name", ""),
                            tool_args=dict(step.get("tool_args") or {}),
                            tool_output=out,
                            success=bool(step.get("success", True)),
                            phase=step.get("phase", ""),
                            completion_reason=node_output.get("completion_reason", ""),
                        )
                        # iteration boundary: keep the trail fresh for
                        # mid-run readers (interval-guarded inside)
                        _trail_flush()
                    except Exception:
                        pass

                if trace:
                    latest = trace[-1]
                    iteration = latest.get("iteration", 0)
                    if iteration > last_iter:
                        last_iter = iteration
                        thought = latest.get("thought", "")
                        tool_name = latest.get("tool_name", "")
                        tool_args = latest.get("tool_args", {})
                        reasoning = latest.get("reasoning", "")
                        success = latest.get("success", True)
                        phase = latest.get("phase", node_output.get("current_phase", "?"))

                        ui.iteration_header(iteration, phase)
                        ui.stream_done()  # the flexing box collapses — the block takes over
                        # ask turns (BOTH forms): question + Answer prompt only —
                        # no thinking/said sections. The action-form ask carries
                        # tool_name on _current_step, not on the trace step.
                        _is_ask = (
                            tool_name == "ask_operator"
                            or step.get("tool_name") == "ask_operator"
                            or tool_name == "request_auth"
                            or step.get("tool_name") == "request_auth"
                        )
                        if thought and not _is_ask:
                            ui.thinking(thought)
                        if not _is_ask:
                            ui.reasoning(reasoning)
                        if tool_name and not _is_ask:
                            ui.tool(tool_name, tool_args)
                        _plan = latest.get("_plan_remaining") or (tool_args or {}).get("_plan_remaining") or []
                        if _plan and isinstance(_plan, list):
                            ui.planned_steps(_plan)

                        # Audit the decision (think side): bookkeeping turns
                        # (transition/ask_user/switch_skill/complete) never
                        # reach execute_tool, so they log here.
                        if not tool_name:
                            try:
                                from suijin.modules.providers.lib import get_usage as _gu
                                from suijin.modules.tools.lib.audit_trail import log_iteration

                                log_iteration(
                                    iteration=iteration,
                                    thought=thought,
                                    reasoning=reasoning or _gu().get("last_reasoning", ""),
                                    tool_name=tool_name,
                                    tool_args=dict(tool_args),
                                    tool_output="",
                                    success=success,
                                    phase=phase,
                                    completion_reason=node_output.get("completion_reason", ""),
                                )
                            except Exception:
                                pass

                # ── event log: the record lands before consumption ────
                with contextlib.suppress(Exception):
                    if node_name == "think":
                        _emit(
                            "iteration",
                            n=int(node_output.get("current_iteration") or 0),
                            phase=str(node_output.get("current_phase") or "informational"),
                        )
                        from suijin.modules.agent.lib.event_log import RESUME_SNAPSHOT_KEYS as _snap_keys

                        _snap = {k: node_output.get(k) for k in _snap_keys if node_output.get(k) is not None}
                        if _snap:
                            _emit("state.snapshot", **_snap)
                        for _m in node_output.get("messages", []):
                            if _m.get("role") == "assistant" and str(_m.get("content", "")).strip().startswith("{"):
                                _emit("assistant.message", content=str(_m.get("content"))[:16000])
                    elif node_name == "execute_tool":
                        _st = (
                            (node_output.get("execution_trace") or [])[-1] if node_output.get("execution_trace") else {}
                        )
                        if _st.get("tool_name"):
                            _tid = f"t{_events and int(time.time() * 1000) % 10_000_000}"
                            _emit(
                                "tool.call",
                                id=_tid,
                                name=str(_st.get("tool_name")),
                                args={k: str(v)[:400] for k, v in dict(_st.get("tool_args") or {}).items()},
                            )
                            _out, _trunc = tool_output_cap(_st.get("tool_output"))
                            _emit(
                                "tool.result",
                                id=_tid,
                                ok=bool(_st.get("success", True)),
                                error_kind=_st.get("error_class"),
                                duration_ms=int(_st.get("duration_ms") or 0),
                                output=_out,
                                truncated=_trunc,
                            )

                # ── think-side signals (streamed into the open block) ──
                if node_name == "think":
                    # parse failures must be VISIBLE — a run that dies on 3
                    # unparseable responses used to just vanish. The retry
                    # loop is internal to think_node; the message that
                    # reaches this consumer is "JSON parse failed after N".
                    for _m in node_output.get("messages", []):
                        _c = str(_m.get("content", ""))
                        if "could not be parsed" in _c or "JSON parse failed" in _c:
                            _parse_retries += 1
                            ui.parse_note(min(_parse_retries, 3))
                    _jt = node_output.get("_just_transitioned_to", "")
                    if _jt:
                        _last_phase_hint = [str(ui.phase or "")]
                        _emit("phase.transition", **{"from": str(_last_phase_hint[0]), "to": str(_jt)})
                        ui.phase_transition(_jt)
                    _sv = node_output.get("_supervisor_guidance", "")
                    if _sv:
                        ui.supervisor(_sv)
                    _or = node_output.get("_oracle_hypotheses")
                    if _or:
                        ui.oracle(_or)
                    _dw = node_output.get("_drift_warning", "")
                    if _dw:
                        ui.drift(_dw)
                    # fireteam deploy confirmation rides on think steps
                    if step.get("tool_output") and str(step.get("tool_args", {}).get("tasks", "")):
                        ui.fireteam(str(step["tool_output"]))

                # between events the strip spins (thinking / working)
                ui.waiting(True)

                # Check completion
                if node_output.get("completion_reason"):
                    _cr = str(node_output.get("completion_reason", ""))
                    if _cr in ("provider_failure", "llm_error"):
                        # PROGRESSIVE BACKOFF (2026-10-26, the iteration-43
                        # crash): one restart was fiction when the cause was
                        # a ~30s network blip — the restart hit the same
                        # dead provider and died too. Now: up to 3 restarts
                        # with escalating waits (30s, 60s, 120s) that outlast
                        # filter/proxy hiccups. After 3, it ends for real.
                        _MAX_PROVIDER_RESTARTS = 3
                        if _provider_restarts < _MAX_PROVIDER_RESTARTS:
                            _provider_restarts += 1
                            # INJECTABLE BACKOFF (audit 2026-12-03): the
                            # 30/60/120s waits are right for a live provider
                            # blip and wrong for a test — the restart-latch
                            # tests spent 210s asleep and looked hung.
                            _backoff_base = int(config.get("provider_restart_backoff_s", 30) or 0)
                            _wait_s = _backoff_base * (2 ** (_provider_restarts - 1))
                            # THE ACTUAL ERROR (2026-11-03, operator: 'make
                            # it show error message'): the final_summary
                            # carries the provider's real error — show it,
                            # not just 'trouble'. The operator sees WHY.
                            _err = str(node_output.get("final_summary") or "")[:180]
                            console.print(
                                f"[red]provider trouble ({_cr})[/red]"
                                + (f": {_err}" if _err and _err != "None" else "")
                            )
                            console.print(
                                f"[yellow]restart "
                                f"{_provider_restarts}/{_MAX_PROVIDER_RESTARTS} in {_wait_s}s "
                                f"(state carried, waiting out the blip)[/yellow]"
                            )
                            import asyncio as _aio

                            await _aio.sleep(_wait_s)
                            ui.flush_open()
                            _carry = {}
                            with contextlib.suppress(Exception):
                                _carry = agent.get_state(thread_id) or {}
                            agent = _agent_graph_cls()(
                                generate_fn=_generate_with_stream,
                                route_tool_fn=_dispatch_mod().route_tool,
                                max_iterations=config.get("max_iterations", 100000),  # operator: infinite by default
                                run_config=config,
                            )
                            _register_state_mirror(config)
                            thread_id = f"redteam_{int(time.time())}"
                            langgraph_config = {
                                "configurable": {"thread_id": thread_id},
                                "recursion_limit": 100000,
                            }  # operator: infinite (250 killed real engagements)
                            agent._build()
                            if _carry:
                                # restart as a RESUME, not a reboot: the carried
                                # snapshot keeps the conversation, board, chains,
                                # queue and foothold — scrub the failure state
                                for _bad in (
                                    "completion_reason",
                                    "_consecutive_failures",
                                    "_current_step",
                                    "final_summary",
                                ):
                                    _carry.pop(_bad, None)
                                with contextlib.suppress(Exception):
                                    agent._graph.update_state(langgraph_config, _carry)
                                first_run = False  # continue from the checkpoint
                                console.print("[green]  state carried — resuming from the checkpoint[/green]")
                            else:
                                first_run = True  # nothing to carry — fresh objective turn
                            _pause_live.update({"agent": agent, "thread_id": thread_id})
                            _pause_ctx.agent = agent
                            _pause_ctx.thread_id = thread_id
                            # RE-WIRE the run box onto the NEW thread — /compact
                            # and any state write kept the boot-time wiring and
                            # silently wrote into the dead thread's checkpoint
                            # (a forced compact after a provider restart was a
                            # no-op the operator could not see)
                            with contextlib.suppress(Exception):
                                _ag, _lc = agent, langgraph_config  # bind NOW (B023)
                                run_box._set_state = lambda k, v, _a=_ag, _c=_lc: _a._graph.update_state(_c, {k: v})
                            ui.waiting(True)
                            # STOP THE OLD READER BEFORE A NEW QUEUE EXISTS (audit
                            # 2026-12-03): the restart created a fresh queue while
                            # the previous reader was still draining its graph. Its
                            # sentinel could land in the new queue, or its events in
                            # the dead one — with an instant restart the new loop
                            # then waits on a reader that will never speak. The
                            # 30s backoff used to hide this by accident.
                            _reader_task.cancel()
                            with contextlib.suppress(Exception):
                                await _reader_task
                            _restart_stream = True
                            break  # exit the INNER loop — the outer loop re-streams
                    ui.flush_open()
                    final_state = node_output
                    _stream_completion = final_state.get("completion_reason") or ""
                    _completed = True
                    break

            if _restart_stream:
                continue  # outer loop: fresh astream on the rebuilt graph

            if _stream_done and not _completed:
                # the stream ended without a completion event — pull the
                # final state explicitly (the old `while…else` never ran:
                # both exits were `break`, so this path was dead code and a
                # stale resume ended as a FALSE no-output diagnosis)
                final_state = agent.get_state(thread_id) or {}
                if _stream_completion and not final_state.get("completion_reason"):
                    final_state["completion_reason"] = (
                        _stream_completion  # the stream's node_output HAD it; get_state on END can lose the final merge
                    )
                # Resume hardening: zero events from a resumed astream =
                # the graph's internal state was stale after the KI —
                # restart cleanly from the objective (one retry only)
                if not _got_events and _resume_retry:
                    _resume_retry = False
                    first_run = True
                    console.print("[yellow]  graph resumed empty — restarting from objective[/yellow]")
                    continue

            run_box.stop()
            if _input_reader is not None:
                _input_reader.stop()
            break  # Normal completion — exit while loop

        except (KeyboardInterrupt, asyncio.CancelledError):
            _signal._suijin_interrupted = False
            # SIGTERM in FULL-AUTO = docker stop: skip the pause entirely,
            # go straight to the stop-with-full-save path (the /quit block)
            if getattr(_signal, "_suijin_sigterm", False):
                _signal._suijin_sigterm = False
                console.print("[yellow]SIGTERM — stopping with a full save[/yellow]")
                _pause_live.update(
                    {"agent": agent, "thread_id": thread_id, "final_state": final_state, "objective": objective}
                )
                _pause_ctx.agent = agent
                _pause_ctx.thread_id = thread_id
                _pause_ctx.objective = objective
                _pause_session["ctx"] = _pause_ctx
                _pause_session["stop"] = True
                _pause_session["done"].set()
                # fall through to the shared stop handling below (same code
                # path /quit takes: full save + operator-stopped banner)
                with contextlib.suppress(Exception):
                    _input_reader.end_pause() if _input_reader is not None else None
                ui.stop()
                run_box.stop()
                if _input_reader is not None:
                    _input_reader.stop()
                final_state = agent.get_state(thread_id) or {}
                if _stream_completion and not final_state.get("completion_reason"):
                    final_state["completion_reason"] = (
                        _stream_completion  # the stream's node_output HAD it; get_state on END can lose the final merge
                    )
                _operator_stopped = True
                break
            # _sigint STAYS installed through the pause: Ctrl+C raises
            # KeyboardInterrupt instantly anywhere — SIG_DFL here would
            # have KILLED the app with no save.
            _signal.signal(_signal.SIGINT, _sigint)
            ui.flush_open()

            _pause_live.update(
                {"agent": agent, "thread_id": thread_id, "final_state": final_state, "objective": objective}
            )
            _pause_ctx.agent = agent
            _pause_ctx.thread_id = thread_id
            _pause_ctx.objective = objective
            _pause_session["ctx"] = _pause_ctx

            if _input_reader is not None and _pause_session["active"]:
                # ESC ESC fired MID-TURN: the reader already runs the pause
                # session (banner + PAUSED visual + instant commands). The
                # operator may have already typed guidance or /quit — join.
                # A DEAD reader never sets done — bound the wait and stop
                # cleanly instead of hanging forever (the pause deadlock).
                _pause_session["ctx"] = _pause_ctx  # handlers now answer /state etc.
                while not _pause_session["done"].wait(2.0):
                    if not _reader_alive():
                        _pause_session["stop"] = True
                        console.print("[yellow]  input reader died mid-pause — ending with a full save[/yellow]")
                        break
            elif _input_reader is not None:
                # Ctrl+C path (no session yet): start the reader-side
                # session NOW — same instant behavior, same consumer.
                _pause_session["ctx"] = _pause_ctx
                _start_pause_session()
                _input_reader._on_pause_line = _pause_line
                while not _pause_session["done"].wait(2.0):
                    if not _reader_alive():
                        _pause_session["stop"] = True
                        console.print("[yellow]  input reader died mid-pause — ending with a full save[/yellow]")
                        break
            else:
                # non-TTY: no box exists — the legacy prompt path
                ui.stop()
                try:
                    guidance = sc.pause_console(_pause_ctx, lambda label, timeout=None: _operator_input(label, timeout))
                    _pause_session["guidance"] = guidance
                except (KeyboardInterrupt, EOFError):
                    guidance = None
                    _pause_session["stop"] = True
                objective = _pause_ctx.objective
                _pause_session["done"].set()

            objective = _pause_ctx.objective  # /objective may have changed course

            if _pause_session["stop"] or getattr(_pause_ctx, "stop_requested", False):
                # /quit or force-quit — save everything (session + .sje)
                final_state = agent.get_state(thread_id) or {}
                if _stream_completion and not final_state.get("completion_reason"):
                    final_state["completion_reason"] = (
                        _stream_completion  # the stream's node_output HAD it; get_state on END can lose the final merge
                    )
                _operator_stopped = True  # the banner must not fake a completion
                console.print("[dim]  engagement ended — full save follows[/dim]")
                ui.stop()
                run_box.stop()
                if _input_reader is not None:
                    _input_reader.end_pause()
                    _input_reader.stop()
                break

            guidance = _pause_session["guidance"]
            # Pause guidance goes to the SAME file the think node reads —
            # one mechanism, no update_state, no silent failure
            if guidance and guidance != "Continue what you are doing.":
                from suijin.modules.agent.lib.live_guidance import write_guidance

                guidance_error = write_guidance(guidance, mode="PAUSED")
                with contextlib.suppress(Exception):
                    _emit("guidance.delivered", text=str(guidance)[:4000], source="pause")
                if guidance_error:
                    console.print(f"[red]  guidance NOT written: {guidance_error}[/red]\n")
                else:
                    console.print("[dim]  guidance written — the AI reads it next turn[/dim]\n")
            # resume: session closes, the box returns to live routing, the
            # thought stream resumes, the strip un-pauses
            _pause_session["active"] = False
            _pause_session["ctx"] = None
            if _input_reader is not None:
                _input_reader._on_pause_line = None
                _input_reader.end_pause()
                _input_reader.arm_pause(_pause_q)
            # the ask flow (or a crash) may have stopped the Live — start()
            # is idempotent; without it an interrupted ask left the strip
            # dead for the rest of the engagement
            with contextlib.suppress(Exception):
                ui.start()
            ui.paused_visual(False)
            ui.waiting(True)
            # Resume hardening: the KI that paused us may have left the
            # graph's internal execution state stale — if the next astream
            # yields nothing, the retry below restarts from the objective
            _resume_retry = True
            continue  # Resume the while loop

        except Exception as e:
            # Graph crashed (bug, not operator interrupt) — report and end
            # the engagement instead of killing the whole application.
            # The error MUST survive the screen clear: stop the Live first,
            # THEN print a bordered panel (a bare line was cleared with the
            # strip — the operator never saw why the run died).
            ui.stop()
            run_box.stop()
            if _input_reader is not None:
                _input_reader.stop()
            import traceback

            from rich.panel import Panel as _ErrPanel

            _tb = traceback.format_exc()
            console.print()
            console.print(
                _ErrPanel(
                    f"[bold red]{type(e).__name__}[/bold red]: {str(e)[:400]}\n\n[dim]{_tb[-600:]}[/dim]",
                    title=" ENGAGEMENT ERROR ",
                    title_align="left",
                    border_style="red",
                )
            )
            console.print("[dim]  press Enter to return to the menu...[/dim]")
            with contextlib.suppress(Exception):
                from suijin.modules.tools.lib.engagement_bundle import CRASH_SAVER

                if CRASH_SAVER.last_path is not None:
                    console.print(f"[dim]  bundle saved — suijin load {CRASH_SAVER.last_path.name} resumes[/dim]")
            if not _unattended():
                with contextlib.suppress(Exception):
                    input()
            try:  # field crashes must be diagnosable after the fact
                from suijin.modules.platform.lib.workspace import logs_dir

                _d = logs_dir()
                _d.mkdir(parents=True, exist_ok=True)
                with (_d / "engage_crash.log").open("a") as _fh:
                    _fh.write(
                        f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {objective[:80]}\n"
                        + traceback.format_exc()
                        + "\n"
                    )
            except Exception as _log_err:  # noqa: BLE001
                # the crash itself is already on screen; say the log failed too
                # instead of pointing the operator at a file that was never written
                console.print(f"[yellow]engage_crash.log not written: {_log_err}[/yellow]")
            final_state = agent.get_state(thread_id) or {}
            if _stream_completion and not final_state.get("completion_reason"):
                final_state["completion_reason"] = (
                    _stream_completion  # the stream's node_output HAD it; get_state on END can lose the final merge
                )
            break

    #  Final report (after normal completion)
    try:
        messages = final_state.get("messages", [])
        for msg in reversed(messages):
            if msg.get("role") == "assistant" and len(msg.get("content", "")) > 50:
                console.print(Panel(msg["content"][:5000], title=" Report", border_style="green"))
                break

        #  Summary — done() runs unconditionally in the finally block
        spend = float(providers.USAGE.get("est_cost_usd", 0))

        # Save state

        # End audit trail and save session
        try:
            from suijin.modules.tools.lib.audit_trail import end_audit

            end_audit(spend)
        except Exception:
            import logging

            logging.getLogger("suijin").warning("Agent loop error", exc_info=True)
        try:
            from suijin.modules.tools.lib.session_replay import save_session

            save_session(thread_id, objective, config, final_state, spend)
        except Exception as e:
            import logging

            logging.getLogger("suijin").warning(f"Session save failed: {e}")

        # .sje bundle — the concluded engagement, resumable (`suijin load`).
        # Routed through the crash-saver so the once-flag is shared: if a
        # SIGTERM/exception backstop already wrote the bundle, this is a
        # no-op instead of a second file.
        try:
            with contextlib.suppress(Exception):
                _events.flush()  # the bundle derives FROM THE JOURNAL — batched tail must be on disk
            _sje = CRASH_SAVER.save("conclusion")
            if _sje is None and CRASH_SAVER.last_path is None:
                from suijin.modules.tools.lib.engagement_bundle import save_engagement

                _sje = save_engagement(thread_id, objective, config, final_state, spend, _events.path)
                CRASH_SAVER.mark_saved()
            if CRASH_SAVER.last_path is not None:
                console.print(
                    f"[dim]engagement bundle saved — resume anytime: suijin load {CRASH_SAVER.last_path.name}[/dim]"
                )
        except Exception as e:
            import logging

            logging.getLogger("suijin").warning(f"Bundle save failed: {e}")

        # THE CHEATSHEET DISTILLATION (Dynamic Cheatsheet): one guarded LLM
        # call over the trace tail — dead batteries and proven techniques
        # become cross-engagement memory. This is the catch-all for the
        # "22 failed tokens, moved on" case: the run may never have called
        # cheatsheet_note itself; the conclusion always distills.
        with contextlib.suppress(Exception):
            from suijin.modules.agent.lib import cheatsheet as _cs

            _tail = "\n".join(
                str(t.get("tool", "")) + " " + str(t.get("result", ""))[:120]
                for t in (final_state.get("execution_trace") or [])[-60:]
                if isinstance(t, dict)
            )

            def _distill_llm(msgs, cfg):
                from suijin.modules.providers.lib import generate as _gen

                return _gen(msgs, config, max_tokens=800)

            _stored = _cs.distill_from_trace(_tail, _distill_llm)
            if _stored:
                console.print(f"[dim]cheatsheet: {_stored} lesson(s) distilled for future engagements[/dim]")

        # The engagement folder STAYS at engagements/<name> after the run —
        # the operator works out of it (reports, audit trails, memory) and
        # the end-of-run disappearance burned real sessions. Archiving is
        # opt-in via config (archive_on_end: true) or `suijin clean`.
        try:
            if str((config or {}).get("archive_on_end", "")).strip().lower() in ("true", "1", "yes"):
                from suijin.modules.platform.lib.workspace import archive_engagement

                _arch = archive_engagement("ended")
                if _arch is not None:
                    console.print(f"[dim]engagement archived: {_arch}[/dim]")
            else:
                console.print(
                    "[dim]engagement folder kept in place — reports, trails and memory stay where they are[/dim]"
                )
        except Exception:
            pass

        # H5: write the engagement to per-target memory — 361 sessions had
        # produced ZERO memory entries because this was never called
        try:
            from suijin.modules.agent.lib import memory as _mem
            from suijin.modules.agent.lib.attack_memory import target_key as _tk2

            _tk0 = _tk2(str(objective))
            _mem.record_engagement(
                _tk0,
                str(objective)[:200],
                {
                    "iterations": final_state.get("current_iteration", 0),
                    "completion": str(final_state.get("completion_reason", "?"))[:80],
                    "cost_usd": round(float(providers.USAGE.get("est_cost_usd", 0)), 4),
                },
            )
            # fingerprint + delta (B16/B17 — the writers never existed): the
            # final target board becomes the fingerprint; a CHANGE is noted
            # so the next engagement's recall surfaces it
            _board = final_state.get("target_info") or {}
            _fp = {
                "ports": sorted(str(p) for p in (_board.get("open_ports") or []))[:40],
                "tech": sorted(str(t) for t in (_board.get("technologies") or []))[:40],
                "endpoints": len(_board.get("endpoints") or []),
                "subdomains": len(_board.get("subdomains") or []),
            }
            if any(_fp.values()):
                _d = _mem.delta(_tk0, _fp)
                if "TARGET DELTA" in _d:
                    _mem.note(_tk0, _d[:300])
                _mem.record_fingerprint(_tk0, _fp)
        except Exception:  # noqa: BLE001 — memory is best-effort
            pass

        # Finding verification + peer review (A1/A2): findings get an
        # independent second pass and a skeptic/judge LLM review before
        # anyone reads the report. Best-effort; never blocks completion.
        try:
            from suijin.modules.agent.lib.verify import peer_review, verify_findings

            findings = final_state.get("findings") or []
            if findings:
                checked = verify_findings(findings)
                reviewed = peer_review(checked, config)
                final_state["findings"] = reviewed["reviewed"]
                console.print(
                    f"[dim]findings: verified/reviewed {len(reviewed['reviewed'])} (peer source: {reviewed['source']})[/dim]"
                )
        except Exception as e:
            import logging

            logging.getLogger("suijin").warning(f"finding verification skipped: {e}")

        # Self-critique: the agent reviews its own engagement, writes a
        # report + learnings (config-gated: self_critique=true default).
        try:
            from suijin.modules.agent.lib.critique import run_self_critique

            critique = run_self_critique(
                objective=objective, final_state=final_state, config=config, thread_id=thread_id
            )
            if critique:
                console.print("[dim]Self-critique saved (reports/critique.md)[/dim]")
        except Exception as e:
            import logging

            logging.getLogger("suijin").warning(f"Self-critique failed: {e}")

    except Exception as e:
        console.print(f"[bold red]Agent error: {e}[/bold red]")
        import traceback

        traceback.print_exc()
    except KeyboardInterrupt:
        # Ctrl-C must not stay UNRETRIEVED on the main task: asyncio.run's
        # teardown GCs it and Python prints a "Task exception was never
        # retrieved" traceback AFTER the PAUSED SAFE panel — it read like
        # a crash on every pause (field report 2026-10-23). Handle it
        # HERE (the finally below still saves everything) and let the
        # sync wrapper print the panel from the sentinel.
        return {"_interrupted": True}
    finally:
        with contextlib.suppress(Exception):
            from suijin.modules.agent.lib.event_log import RESUME_SNAPSHOT_KEYS as _snap_keys

            _snap = {k: final_state.get(k) for k in _snap_keys if final_state.get(k) is not None}
            if _snap:
                _emit("state.snapshot", **_snap)
            _ev_kind = "session.complete" if final_state.get("completion_reason") else "session.interrupt"
            _emit(
                _ev_kind,
                reason=str(
                    final_state.get("completion_reason") or final_state.get("final_summary") or "operator interrupt"
                )[:400],
            )
            _emit(
                "usage",
                input_tokens=int(providers.USAGE.get("input_tokens") or 0),
                output_tokens=int(providers.USAGE.get("output_tokens") or 0),
                cost_usd=float(providers.USAGE.get("est_cost_usd") or 0.0),
                priced=bool(providers.USAGE.get("priced")),
            )
            _events.close()
            _logw.stop()
        # CRASH-SAVER backstop — runs on EVERY exit from the final block
        # (normal, exception, KeyboardInterrupt). Idempotent: the
        # conclusion save above already claimed the once-flag.
        with contextlib.suppress(Exception):
            with contextlib.suppress(Exception):
                _events.flush()
            CRASH_SAVER.save("end")
        # END_AUDIT ON EVERY EXIT (2026-10-20): field forensics found a
        # declined engagement whose unwind NEVER reached the normal
        # path's end_audit — trail "ended: None", no final report, no
        # session.complete event, while the .sje landed via the quit
        # path. end_audit is idempotent (re-stamps "ended", BBP export
        # overwrites in place) — run it here unconditionally so every
        # ending produces the report of record.
        with contextlib.suppress(Exception):
            from suijin.modules.tools.lib.audit_trail import end_audit as _end_audit

            _end_audit(float(providers.USAGE.get("est_cost_usd", 0) or 0))
        # REPORT ON EVERY ENDING (2026-10-14): end_audit writes
        # final_report.md + BBP submissions only on the CLEAN conclusion
        # path — a crash, Ctrl+C or a closed window saved the .sje but
        # produced ZERO report even though the trail holds everything.
        # Best-effort, idempotent (skips when the report already
        # exists), and never blocks exit.
        with contextlib.suppress(Exception):
            from suijin.modules.platform.lib.workspace import engagement_dir as _edr

            _engd = _edr()
            if _engd.name != "_default" and not (_engd / "reports" / "final_report.md").exists():
                from suijin.modules.tools.lib.audit_trail import current_trail, report_inputs
                from suijin.modules.tools.lib.report_exporter import generate_report

                _trail = current_trail()
                if _trail and (_trail.get("iterations") or []):
                    _trace, _finds, _cost, _compl = report_inputs(_trail)
                    if not _compl:
                        _compl = str(final_state.get("completion_reason") or "interrupted")[:200]
                    generate_report(
                        str(_trail.get("engagement") or "engagement"),
                        _trace,
                        _finds,
                        {},
                        [],
                        _cost,
                        _compl,
                        final=True,
                    )
        # TERMINATION BANNER — one classifier, every ending, unskippable.
        # The field reports: declines and crashes read as silent failures.
        with contextlib.suppress(Exception):
            from suijin.modules.agent.lib import librarian as _lb

            _lb.stop()  # flush the ledger; the digest state persists for resume
            _lb.set_ui_publish(None)  # UI is going down — never call a dead sink
        # BACKGROUND MACHINERY TEARDOWN (2026-10-23): the session ended
        # but its machinery didn't — daemon threads (mesh heartbeat, tool
        # jobs) kept running under the mode selector: job taps interleaved
        # with the menu redraw (the mangled-banner field report) and tool
        # subprocesses kept scanning with nobody watching. The session
        # owns its background work; it dies here.
        with contextlib.suppress(Exception):
            from suijin.modules.tools.lib import job_registry as _jr

            _jr.cancel_all("session ended")
        with contextlib.suppress(Exception):
            from suijin.modules.agent.lib import mesh as _mesh

            _mesh.stop()
        with contextlib.suppress(Exception):
            # restore the PRIOR sigint handler — the custom one used to
            # outlive the engagement (Ctrl+C at the menu still flipped flags).
            # None = we never owned it (non-main thread); leaving it alone.
            if _old_sigint is not None:
                _signal.signal(_signal.SIGINT, _old_sigint)
        with contextlib.suppress(Exception):
            # HUSK PRUNE (v7.2): a launch that died before iteration 1
            # (crash, instant abort, double-launch) leaves an engagement
            # folder holding nothing but empty log/ + state/ dirs — the
            # paired-folder litter. No .sje, no events, no audit trail =
            # no run ever happened there: remove it.
            from suijin.modules.platform.lib.workspace import engagement_dir as _ed

            _eng = _ed()
            if _eng.name != "_default":
                _has_life = (_eng / "events.jsonl").exists() or (_eng / "audit_trails").is_dir()
                _has_save = any((_eng / "state").glob("*.sje"))
                if not _has_life and not _has_save and not any((_eng / "log").glob("*")):
                    import shutil as _sh

                    _sh.rmtree(_eng, ignore_errors=True)
        with contextlib.suppress(Exception):
            from suijin.modules.tools.lib import exploit_catalog as _ec

            _ec.set_poc_sink(None)  # UI is going down — never call a dead sink
        with contextlib.suppress(Exception):
            _render_termination(final_state, ui, _operator_stopped)
        # the Done line ALWAYS renders — if anything above threw, the run
        # used to exit with zero summary (the 'silent crash')
        with contextlib.suppress(Exception):
            ui.done(
                sum(1 for s in final_state.get("execution_trace", []) if s.get("success", True)),
                len(final_state.get("execution_trace", [])),
                str(final_state.get("current_phase", "?")),
                float(providers.USAGE.get("est_cost_usd", 0)),
                str(final_state.get("completion_reason", "error before completion")),
            )
        with contextlib.suppress(Exception):
            ui.stop()
        # the run is no longer live: external surfaces (gateway live stream)
        # stop attaching new subscribers — final records already fanned out
        with contextlib.suppress(Exception):
            clear_active_bus(_bus)
        # disarm LAST: while finally-teardown runs, the backstops stay live
        # (a crash INSIDE teardown still saves). After this, the process
        # holds no engagement — menu-level exits save nothing (correct).
        with contextlib.suppress(Exception):
            CRASH_SAVER.disarm()
    # the caller (tests, fuzz harness, future API surfaces) gets the final
    # state — the function used to return None and the outcome was only
    # observable through UI side effects
    return final_state


#  Helper functions — re-exported from session_control for backwards compat


def _dispatch_mod():
    """Tools dispatch module, lazily (boundary rule)."""
    from suijin.modules.tools.lib import dispatch as _d

    return _d


def _agent_graph_cls():
    """Agent graph class (honours a monkeypatched module attr)."""
    v = globals().get("SuijinAgentGraph")
    if v is not None:
        return v
    from suijin.modules.agent.lib.agent_graph import SuijinAgentGraph

    return SuijinAgentGraph


def __getattr__(name):
    if name == "_dispatch":
        from suijin.modules.tools.lib import dispatch as _d

        return _d
    if name == "SuijinAgentGraph":
        from suijin.modules.agent.lib import agent_graph

        return agent_graph.SuijinAgentGraph
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _force_report(agent, thread_id, final_state, objective, config):
    return sc.force_report(agent, thread_id, final_state, objective, config)


def _print_audit_trail():
    return sc.print_audit_trail()


def _print_state_summary(agent, thread_id):
    return sc.print_state_summary(agent, thread_id)


def _build_attack_chains(trace: list) -> list:
    return sc.build_attack_chains(trace)


def _list_sessions():
    return sc.list_sessions()


def _handle_template(config):
    return sc.handle_template(config)


def _load_objective_from_file(raw_path):
    return sc.load_objective_from_file(raw_path)


def _strip_rtf(path):
    return sc._strip_rtf(path)


def _paused_safe_panel():
    """The PAUSED SAFE panel — printed for every operator interrupt, from
    whichever layer caught it (the async sentinel or the sync wrapper)."""
    from rich.panel import Panel as _Panel

    console.print(
        _Panel(
            "interrupted — the engagement was saved and can resume exactly where it stopped",
            title=" PAUSED SAFE ",
            title_align="left",
            border_style="yellow",
        )
    )
    with contextlib.suppress(Exception):
        from suijin.modules.tools.lib.engagement_bundle import CRASH_SAVER

        if CRASH_SAVER.last_path is not None:
            console.print(f"[dim]resume: suijin load {CRASH_SAVER.last_path.name}[/dim]")


def run_red_team(config, objective, api_key=None, resume_state=None):
    """Sync entry point for TUI. NEVER exits silently — any crash renders
    a visible error panel (the launcher used to swallow it and drop back
    to the menu like nothing happened). `resume_state` seeds the thread
    with a saved engagement's graph state (.sje resume)."""
    from rich.panel import Panel as _Panel

    try:
        if resume_state is not None:
            _res = asyncio.run(run_red_team_async(config, objective, api_key=api_key, resume_state=resume_state))
        else:
            _res = asyncio.run(run_red_team_async(config, objective, api_key=api_key))
        if isinstance(_res, dict) and _res.get("_interrupted"):
            _paused_safe_panel()
    except KeyboardInterrupt:
        # NO interrupt may end a run silently: the async finally already
        # saved (crash-saver .sje + session) — surface the resume pointer
        # instead of a bare OPERATOR STOP (the old message read as a crash)
        _paused_safe_panel()
    except Exception as e:  # noqa: BLE001 — the TUI must show, not swallow
        import traceback

        # A crash is still an engagement: save the bundle so `suijin load`
        # resumes it. Never raises, and once-flagged — if the normal end
        # path already saved, save() is a no-op and last_path still points
        # at that bundle, so the resume line below still appears.
        _resume = ""
        with contextlib.suppress(Exception):
            from suijin.modules.tools.lib.engagement_bundle import CRASH_SAVER

            # No _events.flush() here: the async finally already ran on the
            # way out (exception propagation executes it first) — its
            # _events.close() flushes the batched tail then nulls _fh, so a
            # later flush() is a no-op, and its unconditional backstop
            # save("end") claims the crash-saver once-flag before this
            # handler can. This save survives only for the case where
            # asyncio.run fails before the async body starts; nothing
            # derives from the journal after it.
            CRASH_SAVER.save("crash")
            if CRASH_SAVER.last_path is not None:
                _resume = f"\nsaved — resume: [bold]suijin load {CRASH_SAVER.last_path.name}[/bold]"
        console.print(
            _Panel(
                f"{e}{_resume}\n\n[dim]{traceback.format_exc()[-1500:]}[/dim]\nlogged: outputs/logs/engage_crash.log",
                title=" engagement crashed ",
                title_align="left",
                border_style="red",
            )
        )
        try:
            from suijin.modules.platform.lib.workspace import logs_dir

            _d = logs_dir()
            _d.mkdir(parents=True, exist_ok=True)
            with (_d / "engage_crash.log").open("a") as _fh:
                _fh.write(
                    f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {str(objective)[:80]}\n"
                    + traceback.format_exc()
                    + "\n"
                )
        except Exception as _log_err:  # noqa: BLE001
            console.print(f"[yellow]engage_crash.log not written: {_log_err}[/yellow]")


def run_exploit(target: str = "", config=None):
    """/exploit — instant exploitation with everything already known.

    No menus, no recon phases: the objective orders the agent to mine its
    own intel first (knowledge graph, dossier, failure history) and go
    straight to the highest-probability payload. Authorization gates
    unchanged (the engagement order renders the ledger as always)."""
    if not target or not str(target).strip():
        print("usage: suijin exploit <target>")
        return 1
    target = str(target).strip()
    load_env()
    config = config or load_config()
    discover_modules()

    try:
        from suijin.modules.ops.lib.authorizations import authorization_line

        _al = authorization_line(target)
        if _al:
            console.print(f"[green]authorization on file — {_al}[/green]\n")
        else:
            console.print(
                "[yellow]no authorization on file for this target — suijin authorize <target> first[/yellow]\n"
            )
    except Exception:  # noqa: BLE001 — the gate must never block a launch
        pass

    objective = (
        f"EXPLOIT NOW — {target}. "
        "You have done enough recon. First move: call check_knowledge for this target and target_dossier — "
        "everything already known (verified vectors, blocked patterns, creds, failed attempts) is your head start. "
        "Then go STRAIGHT to exploitation: pick the highest-probability vector from the intel and fire it. "
        "No port sweeps, no directory brute-force, no further recon unless a payload needs one specific fact. "
        "write_note every attempt with its result; record_finding on anything confirmed. "
        "Show proof (response/output evidence) the moment something lands."
    )
    # RELOAD AT LAUNCH (2026-10-16, the 'hardcoded provider' report): the
    # menu loaded config ONCE at boot — edits made while sitting at the
    # objective prompt (Settings in another window, hand-edited json)
    # never reached the run and the banner printed the stale provider.
    return run_red_team(load_config(), objective) or 0


def main():
    with contextlib.suppress(Exception):  # the dragon at every red TUI boot
        from suijin.modules.platform.lib.banner import render_boot_banner

        render_boot_banner(console)
    load_env()
    config = load_config()
    from suijin.modules.loader import set_verbose

    set_verbose(True)  # Show module loading once at startup
    discover_modules()
    set_verbose(False)  # Silence for rest of run

    # SOUL.md — professional identity; migrate the old predator-era text
    from suijin.modules.platform.lib.workspace import WORKSPACE_DIR

    soul_path = WORKSPACE_DIR / "SOUL.md"
    soul_text = """# Suijin Agent — SOUL
## Professional security research, executed with discipline.
I work authorized engagements: bug-bounty programs and operator-permitted
targets, within each program's stated rules. Method over noise, evidence
over claims, reports over trophies.
"""
    try:
        if not soul_path.exists() or "predator" in soul_path.read_text(encoding="utf-8", errors="ignore").lower():
            soul_path.parent.mkdir(parents=True, exist_ok=True)
            soul_path.write_text(soul_text)
    except OSError:
        pass

    #  Objective input: type or upload
    print()
    console.print("[bold white]Load Objective:[/]")
    console.print("  [bold #ff5555]1.[/] [white]Type manually[/]")
    console.print("  [bold #58a6ff]2.[/] [white]Upload file (.txt / .md / .rtf)[/]")
    console.print("  [bold white]3.[/] [dim]Back[/]\n")

    try:
        choice = input(" ").strip()
    except (KeyboardInterrupt, EOFError):
        return

    if choice == "2":
        console.print("\n[dim]Drag file here or type path:[/]")
        try:
            raw_path = input(" ").strip()
        except (KeyboardInterrupt, EOFError):
            return
        obj = sc.load_objective_from_file(raw_path)
        if not obj:
            return  # error already printed
    elif choice == "3":
        return
    else:
        # Default: type manually (old behavior)
        obj = input("\nTarget / Objective  ").strip()

    if obj:
        # Preview
        console.print(f"\n[dim]Objective ({len(obj)} chars):[/]")
        console.print(f"  [cyan]{obj[:500]}{'...' if len(obj) > 500 else ''}[/cyan]\n")

        # authorization ledger hook: a match renders VERIFIED into every
        # engagement order; no match gets a one-line tip
        try:
            from suijin.modules.ops.lib.authorizations import authorization_line

            _al = authorization_line(obj)
            if _al:
                console.print(f"[green]authorization on file — {_al}[/green]\n")
            else:
                console.print(
                    "[dim]tip: suijin authorize <target> --program h1 --id <auth-id> puts authorization on file[/dim]\n"
                )
        except Exception:  # noqa: BLE001 — the hook must never block a launch
            pass

        run_red_team(config, obj)


if __name__ == "__main__":
    main()
