"""Context compaction (A7) — survive long engagements.

When conversation history grows past a budget, older messages are replaced
by a summary (what was tried, what worked, what is next, current facts).
The system prompt, pinned findings/credentials and the most recent K
messages are preserved verbatim.

Thread E (operator 2026-12-15) made this real:

  - TRIGGER: a FIXED 128k-char budget (config ``compaction_trigger_chars``).
    It does NOT scale with the model window any more.
  - KEEP: the last 5 messages verbatim (config ``compaction_keep_recent``).
  - SUMMARY: AI-written, the PRIMARY path. One bounded request asks the
    model to say what has occurred and what is next, in <= the configured
    max tokens (config ``compaction_summary_max_tokens``) — the request's
    own max_tokens does the capping, never a blind string cut.
  - FALLBACK: the deterministic digest, when the model call fails. The
    report says which path ran, so no context is lost silently.
  - MODEL SWITCH: when a session's model changes and prompt+history no
    longer fits the NEW model's window, the same path runs before the
    next turn.
  - PINS: [PIN] messages (findings, credentials, operator rulings) ride
    verbatim above the summary, exactly as before.
"""

from __future__ import annotations

import contextlib
import time

DEFAULT_TRIGGER_CHARS = 128_000  # the operator's fixed budget (~32k tokens of history)
DEFAULT_KEEP_RECENT = 5  # the operator's tail: last 5 messages verbatim
DEFAULT_SUMMARY_MAX_TOKENS = 1024  # the summary's cap, told to the summariser

CHARS_PER_TOKEN = 4  # the codebase's ÷4 convention (model_meta.CHARS_PER_TOKEN)
#: the summariser request never carries more than this many chars of history
SUMMARISER_INPUT_CAP = 80_000


def _chars(msg) -> int:
    return len(str(msg.get("content", "")))


def history_chars(messages: list) -> int:
    return sum(_chars(m) for m in messages or [] if m.get("role") != "system")


def needs_compaction(messages: list, trigger_chars: int = DEFAULT_TRIGGER_CHARS) -> bool:
    return history_chars(messages) >= trigger_chars


def _int_from(cfg: dict, key: str, default: int, minimum: int = 1) -> int:
    """A positive int from config; anything unreadable falls back to the default."""
    try:
        value = int(cfg.get(key) or 0)
    except (TypeError, ValueError):
        return default
    return value if value >= minimum else default


def resolve_settings(config: dict | None) -> dict:
    """The ONE opinion on the compaction knobs (threshold, keep window, summary cap).

    Config keys, with the constants as fallback:
      compaction_trigger_chars     (128_000)
      compaction_keep_recent       (5)
      compaction_summary_max_tokens (1024)
    """
    cfg = config or {}
    return {
        "trigger_chars": _int_from(cfg, "compaction_trigger_chars", DEFAULT_TRIGGER_CHARS),
        "keep_recent": _int_from(cfg, "compaction_keep_recent", DEFAULT_KEEP_RECENT),
        "max_summary_tokens": _int_from(cfg, "compaction_summary_max_tokens", DEFAULT_SUMMARY_MAX_TOKENS),
    }


def model_key(config: dict | None) -> str:
    """'provider:model' for the config's active model — the identity a model
    SWITCH is detected against. Empty parts are dropped; a silent config is
    '' (never a fabricated name)."""
    cfg = config or {}
    provider = str(cfg.get("provider") or "").strip().lower()
    model = ""
    if provider:
        model = str(cfg.get(f"{provider}_model") or "").strip()
    if not model:
        model = str(cfg.get("model") or cfg.get("model_1") or "").strip()
    if provider and model and not model.startswith(f"{provider}:"):
        return f"{provider}:{model}"
    return model or provider


def resolve_window(config: dict | None) -> int:
    """The model's REAL context window in tokens (the one ask; used for
    both the embed budget and the model-switch check)."""
    try:
        from suijin.modules.providers.lib.model_meta import resolve_context_window

        cfg = config or {}
        prov = str(cfg.get("provider") or "")
        mdl = str(cfg.get(f"{prov}_model") or "") if prov else ""
        return resolve_context_window(prov, mdl, cfg)
    except Exception:  # noqa: BLE001 — metadata never breaks thinking
        return 1_000_000


def resolve_trigger(config: dict | None) -> tuple[int, int]:
    """(trigger_chars, keep_recent) for the caller: the FIXED budget and the
    operator's keep window, both from config with the constants as fallback.
    Every model size uses the same numbers (thread E) — the window only
    matters for the model-switch check."""
    settings = resolve_settings(config)
    return settings["trigger_chars"], settings["keep_recent"]


def plan_for(messages: list, config: dict | None = None, *, previous_model: str | None = None) -> dict | None:
    """How to compact this history, or None when it fits. Pure: no model call,
    no mutation.

    Fires when the FIXED budget is crossed, or — on a MODEL SWITCH
    (``previous_model`` names the last turn's model, different from this
    config's) — when prompt+history no longer fits the NEW model's window.
    """
    messages = messages or []
    settings = resolve_settings(config)
    reason = ""
    if needs_compaction(messages, settings["trigger_chars"]):
        reason = "budget"
    elif previous_model is not None and previous_model != model_key(config):
        used_chars = history_chars(messages)
        window_chars = resolve_window(config) * CHARS_PER_TOKEN
        if used_chars >= window_chars:
            reason = "model-switch"
    if not reason:
        return None
    system = [m for m in messages if m.get("role") == "system"]
    convo = [m for m in messages if m.get("role") != "system"]
    keep = settings["keep_recent"]
    if len(convo) <= keep + 1:
        return None  # nothing older than the tail: compacting would summarize nothing
    older, recent = convo[:-keep], convo[-keep:]
    # (R2) PINS: [PIN] messages (findings, credentials, operator rulings) ride
    # VERBATIM above the summary. A confirmed exploit's evidence must never be
    # compressed into a header line.
    pins = [m for m in older if str(m.get("content", "")).lstrip().startswith("[PIN]")]
    return {
        "reason": reason,
        "system": system,
        "older": older,
        "recent": recent,
        "pins": pins,
        "before_chars": history_chars(messages),
        "max_summary_tokens": settings["max_summary_tokens"],
        "prompt": _summariser_prompt(older, settings["max_summary_tokens"]),
    }


def _summariser_prompt(older: list, max_tokens: int) -> str:
    """The ONE bounded request: what occurred, what is next, capped."""
    lines = []
    used = 0
    for m in reversed(older):  # newest first: the tail of the past matters most
        role = str(m.get("role") or "?")
        text = str(m.get("content") or "")
        remaining = SUMMARISER_INPUT_CAP - used
        if remaining <= 0:
            lines.append("(older messages truncated)")
            break
        if len(text) > remaining:
            text = text[:remaining] + " …(truncated)"
        lines.append(f"[{role}] {text}")
        used += len(text)
        if text.endswith("(truncated)"):
            lines.append("(older messages truncated)")
            break
    transcript = "\n\n".join(reversed(lines))
    return (
        "You are compacting your own working memory on a long engagement. Below is the older "
        "part of the conversation that is about to be replaced by your summary.\n\n"
        "Write a summary of what has OCCURRED so far and what is NEXT: what was tried, what "
        "worked or failed (say which must not be repeated blindly), what is already known "
        "about the target, and the immediate next step. Keep names, hosts, credentials ids, "
        "endpoints and evidence lines exact. No preamble.\n"
        f"Answer in <= {max_tokens} tokens.\n\n"
        f"--- OLDER CONVERSATION ---\n{transcript}"
    )


def _summarize_older(messages: list) -> str:
    """Deterministic digest of the messages being compressed (no LLM) — the
    FALLBACK path when the model call fails (compaction must still work when
    the provider is the scarce resource).

    (2026-09-27 R2) assistant decisions are digested too — the agent's own
    reasoning used to vanish from the deep past entirely, leaving a
    transcript of results with no memory of what it decided."""
    tools_ok, tools_fail, notes, decisions = [], [], [], []
    for m in messages:
        c = str(m.get("content", ""))
        role = m.get("role")
        if role == "user" and c.startswith("RESULT ("):
            # header like: RESULT (nmap_scan, 840ms, iteration 3):
            head = c.splitlines()
            first = head[0][:80] if head else ""
            ok_step = "Error" not in c[:200] and "FAIL" not in first
            (tools_ok if ok_step else tools_fail).append(first)
        elif role == "user" and "NOTE:" in c[:12]:
            notes.append(c[:120])
        elif role == "assistant" and c.strip():
            # the decision one-liner: first non-empty line, capped
            first = next((ln for ln in c.splitlines() if ln.strip()), "")[:100]
            if first:
                decisions.append(first)
    lines = ["[CONTEXT COMPACTED — digest of earlier steps]"]
    if decisions:
        lines.append("your past decisions (" + str(len(decisions)) + "): " + "; ".join(decisions[-8:]))
    if tools_ok:
        lines.append(f"successful results ({len(tools_ok)}): " + "; ".join(tools_ok[-10:]))
    if tools_fail:
        lines.append(f"failed results ({len(tools_fail)}, do not repeat blindly): " + "; ".join(tools_fail[-6:]))
    if notes:
        lines.append("notes: " + "; ".join(notes[-5:]))
    lines.append("Pinned findings/credentials ride above this digest, verbatim.")
    return "\n".join(lines)


def apply_compaction(plan: dict, summary: str, path: str = "ai") -> list:
    """The new message list for a plan: system, summary block, pins verbatim,
    then the kept window. Never mutates the input."""
    label = "AI summary" if path == "ai" else "digest of earlier steps"
    header = f"[CONTEXT COMPACTED ({label})] The older conversation was replaced by this. What happened and what is next:\n"
    summary_msg = {"role": "user", "content": header + summary}
    out = list(plan["system"]) + [summary_msg]
    pins = plan["pins"]
    if pins:
        pin_block = {
            "role": "user",
            "content": "[PINNED — findings, credentials, operator rulings — NEVER compressed]\n"
            + "\n---\n".join(str(m.get("content", ""))[:4000] for m in pins[-6:]),
        }
        # pins ride DIRECTLY above the most-recent window (highest salvage)
        out.append(pin_block)
    return out + list(plan["recent"])


def _ai_summary(plan: dict, summarize) -> str:
    return str(summarize(plan["prompt"], plan["max_summary_tokens"]) or "").strip()


def compact(
    messages: list,
    trigger_chars: int | None = None,
    keep_recent: int | None = None,
    *,
    summarize=None,
    max_summary_tokens: int | None = None,
    previous_model: str | None = None,
    config: dict | None = None,
    report=None,
) -> list:
    """Return a new message list, compacted when over budget. Never mutates
    the input; no-op under the trigger. Unset knobs come from ``config``
    (resolve_settings), then the constants.

    ``summarize(prompt, max_tokens) -> str`` is the model call (sync). When it
    is None or fails, the deterministic digest is the honest fallback and
    ``report`` (a callable) is told which path ran.

    FORCE mode (trigger_chars=0, the operator's /compact): never refuses on
    message COUNT — a conversation of 10 giant tool outputs (300k chars) was
    uncompactable because the guard counted messages. Under the floor the
    keep-window shrinks adaptively instead.
    """
    started_at = time.monotonic()  # wall time for the report's elapsed_ms
    forced = trigger_chars is not None and int(trigger_chars or 0) == 0 and bool(messages)
    cfg = dict(config or {})
    if trigger_chars is not None and not forced:
        cfg["compaction_trigger_chars"] = int(trigger_chars)
    if keep_recent is not None:
        cfg["compaction_keep_recent"] = int(keep_recent)
    if max_summary_tokens is not None:
        cfg["compaction_summary_max_tokens"] = int(max_summary_tokens)

    if forced:
        convo = [m for m in messages if m.get("role") != "system"]
        # adaptive floor: keep a third (min 4, max keep window) — there is
        # always something to summarize unless the convo is tiny
        keep = max(4, min(resolve_settings(cfg)["keep_recent"], len(convo) // 3))
        if len(convo) <= keep + 1:
            # genuinely tiny (≤5 messages): nothing older than the floor
            return messages
        cfg["compaction_trigger_chars"] = 1  # force: any history is over the trigger
        cfg["compaction_keep_recent"] = keep

    plan = plan_for(messages, cfg, previous_model=previous_model)
    if plan is None:
        return messages

    path, note, summary = "digest", "", ""
    if summarize is not None:
        try:
            summary = _ai_summary(plan, summarize)
        except Exception as e:  # noqa: BLE001 — compaction must never raise
            note = f"summariser failed: {type(e).__name__}: {e}"
        else:
            if summary.startswith("Error:"):
                # the provider layer reports failures as "Error: ..." strings,
                # not exceptions — that text is never a summary
                note = f"summariser returned a provider error: {summary[:200]}"
                summary = ""
            if summary:
                path = "ai"
            elif not note:
                note = "summariser returned an empty summary"
    else:
        note = "no summariser wired"
    if path != "ai":
        summary = _summarize_older(plan["older"])

    out = apply_compaction(plan, summary, path=path)
    if report is not None:
        with contextlib.suppress(Exception):  # a reporter must never break compaction
            report(
                {
                    "path": path,
                    "reason": plan["reason"],
                    "note": note,
                    "before_chars": plan["before_chars"],
                    "after_chars": history_chars(out),
                    "summarized": len(plan["older"]),
                    "kept": len(plan["recent"]),
                    "pins": len(plan["pins"]),
                    # the wall time of the whole compaction (the summariser call is
                    # the slow part) - the transcript shows "Compacted in Ns"
                    "elapsed_ms": int(round((time.monotonic() - started_at) * 1000)),
                }
            )
    return out
