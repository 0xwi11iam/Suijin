"""Tool-call ids: readable, unique in a session, legacy records still render.

Operator 2026-12-16: "No more 48 hex chars, 2 keys bullshit. Doesn't serve a
purpose so don't want." And no per-turn counter. ONE helper mints every id:
the tool's own name, plus a short stable suffix (``-2``, ``-3`` …) only when
that name already occurred in the session. A name is never truncated or
invented; the suffix is the minimum that keeps ids unique.

:func:`row` is the rendered tool row: the collapsed line carries the useful
key for that tool (path for read/write, command for shell, query for search),
the expanded state carries every argument, and ``args`` is always the full
mapping for the detail view.

:func:`parse` reads any id, old or new. Old journal records carry hex blobs
(``a1b2c3d4``, ``chat-3-9f8e7d6c``, ``job-12345678``, ``sh_deadbeef``) and are
marked ``legacy``; :func:`render_label` shows them unchanged, so a journal
from before the scheme still opens.
"""

from __future__ import annotations

import re

#: The useful argument per tool for the collapsed line, first hit wins.
_USEFUL_KEYS = (
    "path", "file_path", "command", "query", "url", "target", "host",
    "agent_id", "id", "name", "message", "keyword",
)

#: Characters an id may carry (the tool name, already a slug, plus the suffix).
_ID_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")

#: The collapsed line's value cap (the full value stays in the expanded state).
COLLAPSED_VALUE_CAP = 60


class Minter:
    """One session's id mint: name first, ``-2``/``-3`` only on repeats."""

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}

    def mint(self, tool_name: str) -> str:
        base = _ID_SAFE.sub("-", str(tool_name or "").strip()).strip("-") or "tool"
        n = self._counts.get(base, 0) + 1
        self._counts[base] = n
        return base if n == 1 else f"{base}-{n}"


def parse(call_id: str) -> dict:
    """Any id, old or new → {tool, legacy}.

    LEGACY means the id carries a hex blob (a segment of 6+ pure hex chars) —
    the shape old journals minted (``a1b2c3d4``, ``chat-3-9f8e7d6c``,
    ``job-12345678``, ``sh_deadbeef``). The tool is the first non-hex,
    non-numeric segment; a bare blob has none."""
    text = str(call_id or "")
    segments = re.split(r"[-_]", text)
    legacy = any(re.fullmatch(r"[0-9a-f]{6,}", seg) for seg in segments)
    tool = ""
    if not legacy:
        tool = re.sub(r"-\d+$", "", text)
    else:
        for seg in segments:
            if seg and not re.fullmatch(r"[0-9a-f]+", seg) and not seg.isdigit():
                tool = seg
                break
    return {"tool": tool, "legacy": legacy}


def render_label(call_id: str) -> str:
    """The id as the UI shows it: unchanged. Old ids are never rewritten."""
    return str(call_id or "")


def _short(value) -> str:
    text = " ".join(str(value if value is not None else "").split())
    return text if len(text) <= COLLAPSED_VALUE_CAP else text[: COLLAPSED_VALUE_CAP - 1] + "…"


def row(tool_name: str, args: dict | None) -> dict:
    """The rendered tool row: {collapsed, expanded, args}.

    collapsed: ``<tool>  <the useful value>`` (the tool's own key, else the
    first argument). expanded: every argument, ``key: value`` per line, the
    useful value first and whole. args: the full mapping, untouched.
    """
    args = dict(args or {})
    tool = str(tool_name or "tool")
    key = next((k for k in _USEFUL_KEYS if k in args and str(args[k]).strip()), "")
    if not key and args:
        key = next(iter(args))
    useful = args.get(key) if key else ""
    collapsed = f"{tool}  {_short(useful)}".rstrip() if useful != "" else tool
    # expanded: the useful value FIRST and whole (a copyable path/command),
    # then every argument labeled
    lines = []
    if key:
        lines.append(str(useful))
    lines += [f"{k}: {args[k]}" for k in args if k != key]
    return {"collapsed": collapsed, "expanded": "\n".join(lines), "args": args}
