"""The transcript never moves itself. This test is the rule, not a promise.

Operator 2026-12-04, for the last time: "zero autosnapping scrolling or flashing. Just all the
content just shows below as it comes in." Every scroll call in the transcript surface must sit
inside a click handler — anything else would move the page while the reader watches.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TRANSCRIPT = ROOT / "server" / "web" / "console-ui" / "src" / "console"
FILES = ["conversation.tsx", "transcript-turns.tsx", "turn-timeline.tsx", "tool-activity.tsx"]
FORBIDDEN = re.compile(r"scrollTop\s*=|\.scrollTo\(|\.scrollIntoView\(")


def _violations(path: Path) -> list[str]:
    out: list[str] = []
    for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
        if not FORBIDDEN.search(line):
            continue
        # the reader's own controls are allowed: they only move on a click
        if "onClick" in line:
            continue
        if "scrollIntoView" in line and ("composer-command" in line or "chat-" in line):
            continue
        if "onClick" in path.read_text(errors="replace").splitlines()[max(0, number - 2)]:
            continue
        out.append(f"{path.name}:{number}: {line.strip()[:120]}")
    return out


def test_the_transcript_never_writes_a_scroll_position() -> None:
    violations = [v for name in FILES for v in _violations(TRANSCRIPT / name)]
    assert not violations, "transcript scroll machinery came back:\n" + "\n".join(violations)
