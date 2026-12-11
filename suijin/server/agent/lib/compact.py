"""Context compaction (A7) — survive long engagements.

When conversation history grows past a share of the token budget, older
tool-result messages are compressed into a single summary message (what
was tried, what worked, current facts). The system prompt and the most
recent K exchanges are preserved verbatim.
"""

from __future__ import annotations

DEFAULT_TRIGGER_CHARS = 120_000  # ~30k tokens of history
# messages kept verbatim at the tail — 16 for a 1M-token window is still
# conservative; the old 8 amputated the working set mid-chain (measured:
# a 900k-token engagement with only 13.8k of live context — the agent
# was effectively amnesiac, forgetting every observation older than 8
# exchanges)
KEEP_RECENT = 16


def _chars(msg) -> int:
    return len(str(msg.get("content", "")))


def history_chars(messages: list) -> int:
    return sum(_chars(m) for m in messages or [] if m.get("role") != "system")


def needs_compaction(messages: list, trigger_chars: int = DEFAULT_TRIGGER_CHARS) -> bool:
    return history_chars(messages) >= trigger_chars


def _summarize_older(messages: list) -> str:
    """Deterministic digest of the messages being compressed (no LLM —
    compaction must work when the provider is the scarce resource).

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


def compact(messages: list, trigger_chars: int = DEFAULT_TRIGGER_CHARS, keep_recent: int = KEEP_RECENT) -> list:
    """Return a new message list, compacted when over budget. Never
    mutates the input; no-op under the trigger.

    FORCE mode (trigger_chars=0, the operator's /compact): never refuses
    on message COUNT — a conversation of 10 giant tool outputs (300k
    chars) was uncompactable because the guard counted messages. Under
    the floor the keep-window shrinks adaptively instead."""
    forced = int(trigger_chars or 0) == 0 and bool(messages)
    if not needs_compaction(messages, trigger_chars) and not forced:
        return messages
    system = [m for m in messages if m.get("role") == "system"]
    convo = [m for m in messages if m.get("role") != "system"]
    if forced:
        # adaptive floor: keep a third (min 4, max KEEP_RECENT) — there is
        # always something to summarize unless the convo is tiny
        keep = max(4, min(keep_recent, len(convo) // 3))
        if len(convo) <= keep + 1:
            # genuinely tiny (≤5 messages): nothing older than the floor
            return messages
    else:
        keep = keep_recent
        if len(convo) <= keep + 1:
            return messages
    older, recent = convo[:-keep], convo[-keep:]
    # (R2) PINS: findings, credentials and operator rulings enter state
    # tagged [PIN] — compaction carries them VERBATIM above the digest.
    # The old digest compressed a confirmed exploit's evidence into an
    # 80-char header line (or dropped it), which is how a run forgets
    # what it spent real effort winning.
    pins = [m for m in older if str(m.get("content", "")).lstrip().startswith("[PIN]")]
    summary = {"role": "user", "content": _summarize_older(older)}
    out = system + [summary] + recent
    if pins:
        pin_block = {
            "role": "user",
            "content": "[PINNED — findings, credentials, operator rulings — NEVER compressed]\n"
            + "\n---\n".join(str(m.get("content", ""))[:4000] for m in pins[-6:]),
        }
        # pins ride DIRECTLY above the most-recent window (highest salvage)
        return system + [summary, pin_block] + recent
    return out


def resolve_trigger(config: dict | None) -> tuple[int, int | None]:
    """(trigger_chars, keep_recent) for the model's REAL context window —
    the ONE opinion on when compaction fires (think_node and worker_loop
    both ask here; rule 4). Same contract as the inline logic this was
    extracted from: small/local windows fire early at 70% with a 6-message
    floor; big windows at 90% with a 160k-char floor and the default
    keep-window; no metadata → the conservative default trigger."""
    LOCAL_WINDOW_MAX = 8192  # ≤ this = local/small model: compact early, keep 6
    try:
        win_tokens = resolve_window(config)
        if win_tokens <= LOCAL_WINDOW_MAX:
            return int(win_tokens * 4 * 0.70), 6
        return max(160_000, int(win_tokens * 4 * 0.90)), None
    except Exception:  # noqa: BLE001 — window metadata never breaks thinking
        return 120_000, None


def resolve_window(config: dict | None) -> int:
    """The model's REAL context window in tokens (the one ask; used for
    both the compaction trigger and the embed budget)."""
    try:
        from suijin.modules.providers.lib.model_meta import resolve_context_window

        cfg = config or {}
        prov = str(cfg.get("provider") or "")
        mdl = str(cfg.get(f"{prov}_model") or "") if prov else ""
        return resolve_context_window(prov, mdl, cfg)
    except Exception:  # noqa: BLE001 — metadata never breaks thinking
        return 1_000_000
