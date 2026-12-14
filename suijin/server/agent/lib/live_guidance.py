"""Live guidance — the file-based channel from operator to AI.

The operator types in the input box → the line lands in
engagement_dir()/live_guidance.md → the think node reads it on EVERY
invocation (at the TOP of the system prompt, above everything) →
truncates the file (consumed). No LangGraph state mutation, no
update_state, no concurrency — a file read is atomic and cannot fail.

context.md — the live manifest of what the AI was fed (overwritten each
think turn): guidance verbatim, phase, iteration, recent actions, prompt
sizes. The operator can tail -f to see what the AI sees in real time.
"""

from __future__ import annotations

from pathlib import Path


def guidance_path() -> Path:
    from suijin.modules.platform.lib.workspace import state_dir

    return state_dir() / "live_guidance.md"


def context_path() -> Path:
    from suijin.modules.platform.lib.workspace import state_dir

    return state_dir() / "context.md"


def write_guidance(line: str, mode: str = "", origin: str = "console") -> str:
    """Append one operator guidance line. The think node consumes it.

    FORENSIC PERSISTENCE (2026-10-30, the fabricated-wrap-up incident):
    the live file is consumed+truncated by design — when an agent quoted
    'operator-requested wrap-up' the operator never sent, NO trace
    existed to prove the source. Every write now also lands in the
    append-only guidance_log.md WITH its origin, so the next fabrication
    (or fat-fingered autocomplete) is provable.

    Returns "" on success or a short reason it was not delivered: the
    operator typed it and the console said it was written, so a failed
    write must reach the caller instead of dying here."""
    import time

    try:
        p = guidance_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%H:%M:%S")
        tag = f"[{mode.upper()}] " if mode else ""
        with p.open("a", encoding="utf-8") as fh:
            fh.write(f"- {stamp} {tag}{str(line).strip()}\n")
        log = p.parent / "guidance_log.md"
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"- {time.strftime('%Y-%m-%d %H:%M:%S')} [{origin}] {tag}{str(line).strip()[:400]}\n")
        return ""
    except OSError as e:  # guidance must never break the input loop
        return f"{type(e).__name__}: {e}"


def read_and_clear_guidance() -> str:
    """Read all pending guidance, return as a section body, truncate.
    Empty string when nothing is pending.

    A read that FAILS is not "nothing pending": the guidance stays on disk
    (never truncated on an error) and the failure is said on stderr so the
    operator knows their line was not delivered this turn."""
    try:
        p = guidance_path()
        if not p.is_file():
            return ""
        body = p.read_text(encoding="utf-8", errors="ignore").strip()
        if body:
            p.write_text("", encoding="utf-8")  # consumed
        return body
    except OSError as e:
        import sys

        print(f"[guidance] unreadable, kept for the next turn: {type(e).__name__}: {e}", file=sys.stderr)
        return ""


def write_context_manifest(
    *,
    guidance: str,
    phase: str,
    iteration: int,
    attack_path: str,
    recent_actions: str,
    msg_count: int,
    prompt_chars: int,
    section_sizes: dict | None = None,
) -> None:
    """Overwrite the live context manifest — what the AI was fed THIS turn.

    section_sizes (R6): chars per context-block section — context cost
    becomes measurable per mechanism in the field-review loop."""
    import time

    try:
        p = context_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        g = (
            f"## OPERATOR GUIDANCE (delivered this turn)\n{guidance}\n"
            if guidance
            else "## OPERATOR GUIDANCE\n(none pending)\n"
        )
        sec = ""
        if section_sizes:
            _rows = "\n".join(f"- {k}: {v:,} chars" for k, v in sorted(section_sizes.items(), key=lambda kv: -kv[1]))
            sec = f"\n## CONTEXT SECTIONS (chars, biggest first)\n{_rows}\n"
        p.write_text(
            f"# Context Manifest — {time.strftime('%H:%M:%S')} every think turn\n\n"
            f"{g}\n"
            f"## STATE\n"
            f"- phase: {phase}\n"
            f"- iteration: {iteration}\n"
            f"- attack_path: {attack_path}\n"
            f"- messages in state: {msg_count}\n"
            f"- system prompt: {prompt_chars:,} chars\n"
            f"{sec}\n"
            f"## RECENT ACTIONS\n{recent_actions or '(none)'}\n",
            encoding="utf-8",
        )
    except OSError:
        pass  # the manifest must never break thinking
