"""Command safety guardrails — extracted from dispatch.py for maintainability."""

from __future__ import annotations

import os

#: operator override (prompt.md: "@suijin override guardrails") — the
#: operator's prompt is the top authority; when they declare it, the
#: pattern floor stands down for the engagement
_OPERATOR_OVERRIDE = {"on": False}


def set_operator_override(on: bool) -> None:
    _OPERATOR_OVERRIDE["on"] = bool(on)


_BLOCKED_PATTERNS = [
    "rm -rf /",
    "rm -rf ~",
    "rm -rf .",
    "mkfs.",
    "dd if=",
    ":(){ :|:& };:",
    "> /dev/sda",
    "chmod 777 /",
    "wget.*-o/tmp/[^|]*\\|(ba)?sh",
    "curl[^|]*\\|(ba)?sh",
    "sudo rm -rf",
    "sudo shutdown",
    "sudo reboot",
    "sudo halt",
    "> /etc/passwd",
    "> /etc/shadow",
]


def is_dangerous(cmd: str):
    """Check command against blocked patterns. Returns (is_dangerous, pattern).

    The patterns are REGEX-SHAPED (``curl .*\\|.*sh``) — the old plain
    substring check never matched them, so the intended blocks (curl|sh
    pipe-to-shell among them) were silently inert. Regex both sides,
    spaces stripped, exactly like the original intent."""
    import re

    if _OPERATOR_OVERRIDE["on"]:
        return False, None
    cmd_lower = cmd.lower().replace(" ", "")
    for pattern in _BLOCKED_PATTERNS:
        p = pattern.lower().replace(" ", "")
        try:
            if re.search(p, cmd_lower):
                return True, pattern
        except re.error:
            if p in cmd_lower:  # a non-regex pattern still works as a substring
                return True, pattern
    return False, None


def confirm_global_action(cmd: str, pattern: str) -> bool:
    """Require operator confirmation for dangerous commands."""
    if os.environ.get("SUIJIN_AUTO_APPROVE", "").lower() == "true":
        return True
    try:
        from rich.console import Console as _RichConsole

        _RichConsole(stderr=True).print(f"  [bold red]BLOCKED:[/bold red] '{pattern}' matched in command")
    except Exception:  # noqa: BLE001 - the refusal returns regardless; only its echo is lost
        pass
    return False
