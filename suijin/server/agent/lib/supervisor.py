"""Supervisor detectors that production actually uses.

RETIRED 2026-12-07 (operator-ordered de-slop; ledger round 4/17): the
coach machinery — analyze_trace, the 15-detector sweep,
analyze_trace_with_llm, coach_turn, facts_brief, the tactical follow-up
table, the phase config tables and every detector only they reached —
had ZERO production callers. The reflex assessor (agent_graph's
"System One" seam) replaced it and imports exactly three things from
here; think_node imports a fourth. Everything else was test-pinned
intent, and its tests retired with it in the same commit.

Kept (callers live):
  _detect_missed_flag       reflex/supervisor/assessor.py
  _detect_repeating_tool    reflex/supervisor/assessor.py
  _confidence_from_decision nodes/think_node.py

If a future design wants an LLM coach, build it on the reflex seam —
do not resurrect the old sweep from history.
"""

from __future__ import annotations

from typing import Optional


def _detect_repeating_tool(trace: list, threshold: int = 3) -> Optional[str]:
    """Detect if the same tool+args SIGNATURE has been used 3+ times.

    Only SUCCESSFUL calls count. A tool that keeps ERRORING is not the agent
    being stuck in a rut — it is usually working around a harness/target
    failure, and that case already has its own channel (the DEAD END
    detector). Nagging "try a DIFFERENT approach" while the agent correctly
    retries a broken call with different endpoints just adds noise on top
    of the failure.

    SIGNATURE FIX (2026-10-29, live-run complaint): the old check fired on
    the TOOL NAME alone — three http_requests to three DIFFERENT endpoints
    read as 'same shape' and the nag appeared every few iterations. The
    signature is now tool + canonical args (the same normalization the
    dispatch repeat-guard uses): different endpoint/method/body = different
    signature = no nag. Only genuinely IDENTICAL calls trigger it."""
    if len(trace) < threshold:
        return None
    import contextlib

    with contextlib.suppress(Exception):
        import json as _json

        def _sig(step: dict) -> str:
            args = step.get("tool_args") or step.get("args") or {}
            try:
                canon = _json.dumps(args, sort_keys=True, default=str)[:400]
            except Exception:  # noqa: BLE001 — unserializable args → repr
                canon = repr(args)[:400]
            return f"{step.get('tool_name', '')}|{canon}"

        recent = [s for s in trace[-threshold:] if s.get("success", True)]
        sigs = [_sig(s) for s in recent]
        if len(sigs) >= threshold and len(set(sigs)) == 1 and sigs[0].split("|", 1)[0]:
            tool = sigs[0].split("|", 1)[0]
            return (
                f"OPPORTUNITY: '{tool}' has answered {threshold} times with the same shape (identical arguments) — "
                "the next win is a different tool, endpoint, or vector, not another identical call."
            )
    return None


def _detect_missed_flag(trace: list) -> Optional[str]:
    """Detect if the agent found flag-like content but didn't claim it."""
    recent = trace[-3:]
    for s in recent:
        # Check both tool_output and thought for flag patterns
        output = str(s.get("tool_output") or "")
        thought = str(s.get("thought") or "")
        combined = (output + " " + thought).lower()
        if "flag{" in combined:
            tool_name = str(s.get("tool_name") or "")
            if "claim_flag" not in tool_name:
                return (
                    "You found a FLAG in the output but didn't claim it! "
                    "Use claim_flag IMMEDIATELY with the exact flag string. "
                    "Then record_finding and write_note about it."
                )
    return None


def _confidence_from_decision(decision: dict) -> str:
    """A8 helper: normalize a decision's confidence claim."""
    raw = str(decision.get("confidence", "")).lower()
    if raw in ("verified", "confirmed", "certain"):
        return "verified"
    if raw in ("probable", "likely", "high"):
        return "probable"
    if raw in ("suspected", "possible", "low", "maybe"):
        return "suspected"
    return "probable"  # default when unclaimed — findings are never 'verified' without proof
