"""capability — ONE source of truth for "which tools can this agent actually use".

Operator decision (2026-12-15): availability = "can it run". A tool is
available when ALL of these hold:

  installed  its declared CHECK passes on this host (a tool with no
             external binary declares the trivial check and says why)
  granted    the agent's grants (when any are in force) include it and the
             engagement policy does not block it
  platform   the host platform is one the tool declares
  mode       the active safety mode permits it (HITL = read-only set)
  phase      the phase's tool table permits it

Everything that needs the answer consumes this module: the executor
(`dispatch.available_route_tools`) and the prompt builder
(`prompts.tool_registry.build_tool_catalog_prompt`). There is no second
list.

Caching: probe results are memoized PER (agent scope, tool, check
command), and the computed tool set is memoized per `context_key`. A
different agent context (role, grants, platform, …) never reads another's
catalog, and a probe runs once per tool per agent. `reset_probes()` is the
test/operator seam that drops both memos.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import subprocess
import threading


@dataclasses.dataclass(frozen=True)
class ToolContext:
    """Everything the availability decision depends on, for one agent.

    Defaults describe a plain single-host engagement: no grants in force,
    no policy, the host's own platform, no mode or phase restriction.
    """

    candidates: tuple[str, ...] = ()
    checks: dict = dataclasses.field(default_factory=dict)  # tool -> check command
    grants: frozenset | None = None  # None = no grant list in force
    policy: dict = dataclasses.field(default_factory=dict)
    platforms: dict = dataclasses.field(default_factory=dict)  # tool -> declared platforms
    platform: str = ""  # "" = this host
    role: str = ""
    mode_hitl: bool = False
    mode_guardrail: bool = False
    phase: str = ""
    phase_tools: dict = dataclasses.field(default_factory=dict)  # phase -> set of tools
    scope: str = ""  # the agent identity this context belongs to (cache isolation)

    def __post_init__(self) -> None:
        object.__setattr__(self, "candidates", tuple(self.candidates))


def host_context(policy: dict | None = None, scope: str = "", **kw) -> ToolContext:
    """The context of THIS process on THIS host at THIS moment: the host
    platform, the active safety-mode flags (from the given policy/config
    dict, else the live config), and the agent identity as the cache scope.

    Everything an agent's tool set depends on that is not a static table
    is read here, once, so callers hand in only what they know.
    """
    import os

    from suijin.server.tools.lib.tool_manifest import host_platform

    pol = dict(policy or {})
    if not pol:
        with contextlib.suppress(Exception):
            from suijin.modules.platform.lib.config_loader import load_config

            pol = dict(load_config() or {})
    kw.setdefault("platform", host_platform())
    kw.setdefault("mode_hitl", bool(pol.get("mode_hitl")))
    kw.setdefault("mode_guardrail", bool(pol.get("mode_guardrail")))
    kw.setdefault("policy", pol)
    if not scope:
        # the per-agent dispatch scope is the working identity: a swarm
        # agent, a chat session, an engagement. Empty = single-engagement.
        with contextlib.suppress(Exception):
            from suijin.server.tools.lib.scope import get_scope

            scope = get_scope()
    kw.setdefault("scope", scope or os.environ.get("SUIJIN_AGENT_ID", ""))
    return ToolContext(**kw)


def context_key(ctx: ToolContext) -> str:
    """A stable digest of every input the decision reads. Two calls with the
    same key must decide the same set; different keys never share a memo."""
    payload = {
        "candidates": sorted(ctx.candidates),
        "checks": {k: str(v) for k, v in sorted(ctx.checks.items())},
        "grants": sorted(ctx.grants) if ctx.grants is not None else None,
        "policy": ctx.policy or {},
        "platforms": {k: list(v) for k, v in sorted(ctx.platforms.items())},
        "platform": ctx.platform,
        "role": ctx.role,
        "mode_hitl": bool(ctx.mode_hitl),
        "mode_guardrail": bool(ctx.mode_guardrail),
        "phase": ctx.phase,
        "phase_tools": {k: sorted(v) for k, v in sorted(ctx.phase_tools.items())},
        "scope": ctx.scope,
    }
    blob = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:24]


# ── probes: the check commands, run once per (scope, tool, command) ──

class _ProbeMemo:
    """The probe and set memos with one owner (holder object, not a bare
    module dict) — the same shape dispatch's route cache uses."""

    __slots__ = ("probes", "sets", "lock")

    def __init__(self) -> None:
        self.probes: dict[tuple[str, str, str], bool] = {}
        self.sets: dict[str, tuple[str, ...]] = {}
        self.lock = threading.Lock()


_MEMO = _ProbeMemo()


def reset_probes() -> None:
    """Drop the probe memo and the per-context set memo (tests, operator)."""
    with _MEMO.lock:
        _MEMO.probes.clear()
        _MEMO.sets.clear()


def _run_check(command: str) -> bool:
    """Run one declared check command. Exit 0 = the tool exists here.

    The command IS a shell command (the operator's example: ``which nmap``;
    declared checks may chain with ``&&``/``||``) so it runs through the
    shell. Manifests are in-tree trusted data. No stdin (a supervisor's open
    pipe would hang it), bounded time.
    """
    try:
        if not str(command or "").strip():
            return True
        proc = subprocess.run(  # noqa: S602 — our own manifests, not user input
            command,
            shell=True,
            capture_output=True,
            timeout=20,
            stdin=subprocess.DEVNULL,
        )
        return proc.returncode == 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def tool_available(tool: str, ctx: ToolContext, runner=None) -> bool:
    """Does this tool's declared check pass on this host? Cached per
    (agent scope, tool, command) — one agent's probe never answers for another.

    ``runner(tool, command) -> bool`` is the test seam; the real runner
    executes the command.
    """
    command = str((ctx.checks or {}).get(tool) or "").strip()
    if not command:
        return True  # no declared check = nothing to prove
    key = (ctx.scope, tool, command)
    with _MEMO.lock:
        if key in _MEMO.probes:
            return _MEMO.probes[key]
    ok = bool(runner(tool, command)) if runner is not None else _run_check(command)
    with _MEMO.lock:
        _MEMO.probes[key] = ok
    return ok


# ── the gates ─────────────────────────────────────────────────────────


def granted_tools(ctx: ToolContext, names) -> set[str]:
    """Names this agent may use: the grant list (when one is in force)
    intersected with everything the engagement policy does not block."""
    out = set(names)
    if ctx.grants is not None:
        out &= set(ctx.grants)
    blocked = set((ctx.policy or {}).get("blocked_tools") or [])
    return out - blocked


def platform_allows(tool: str, ctx: ToolContext) -> bool:
    declared = (ctx.platforms or {}).get(tool)
    if not declared:
        return True
    from suijin.server.tools.lib.tool_manifest import platform_supported

    return platform_supported(list(declared), ctx.platform or None)


def mode_allows(tool: str, ctx: ToolContext) -> bool:
    from suijin.server.tools.lib.modes import check_mode_restrictions

    if not (ctx.mode_hitl or ctx.mode_guardrail):
        return True
    config = {"mode_hitl": ctx.mode_hitl, "mode_guardrail": ctx.mode_guardrail}
    return check_mode_restrictions(tool, {}, config) is None


def phase_allows(tool: str, ctx: ToolContext) -> bool:
    if not ctx.phase_tools:
        return True
    allowed = ctx.phase_tools.get(ctx.phase or "informational")
    if allowed is None:
        return True
    return tool in set(allowed)


# ── the answer ────────────────────────────────────────────────────────


def available_tools(ctx: ToolContext, runner=None) -> list[str]:
    """The exact tool set for this context, sorted. Cached by context key."""
    key = context_key(ctx)
    with _MEMO.lock:
        cached = _MEMO.sets.get(key)
    if cached is not None:
        return list(cached)
    granted = granted_tools(ctx, ctx.candidates)
    out = sorted(
        t
        for t in granted
        if platform_allows(t, ctx) and mode_allows(t, ctx) and phase_allows(t, ctx) and tool_available(t, ctx, runner)
    )
    with _MEMO.lock:
        _MEMO.sets[key] = tuple(out)
    return out
