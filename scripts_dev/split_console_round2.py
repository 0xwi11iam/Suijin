"""One-shot round 2: move already-split functions into finer domain modules.

misc_routes (2480 lines) and sessions_chat (1228) are over the ~800-line bar.
This moves named functions OUT of those modules into new ones, keeping the
facade's re-exports whole: the source module no longer defines them, and every
domain (and the facade) reaches them through `_facade` as always.
"""

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "suijin/server/web/console"

# (source module, new module) -> the function names to move
MOVES = {
    ("misc_routes", "knowledge"): json.load(open("/tmp/console_split_round2.json"))["move"].get("knowledge", []),
    ("misc_routes", "addressing"): json.load(open("/tmp/console_split_round2.json"))["move"].get("addressing", []),
    ("misc_routes", "events_ring"): json.load(open("/tmp/console_split_round2.json"))["move"].get("events_ring", []),
    ("misc_routes", "agents_sessions"): json.load(open("/tmp/console_split_round2.json"))["move"].get("agents_sessions", []),
    ("misc_routes", "tools_meta"): json.load(open("/tmp/console_split_round2.json"))["move"].get("tools_meta", []),
    ("misc_routes", "scans"): json.load(open("/tmp/console_split_round2.json"))["move"].get("scans", []),
    ("misc_routes", "workflows"): json.load(open("/tmp/console_split_round2.json"))["move"].get("workflows", []),
    ("misc_routes", "intents"): json.load(open("/tmp/console_split_round2.json"))["move"].get("intents", []),
    ("misc_routes", "team"): json.load(open("/tmp/console_split_round2.json"))["move"].get("team", []),
    ("sessions_chat", "chat_tool"): json.load(open("/tmp/console_split_round2b.json"))["move"]["chat_tool"],
    ("sessions_chat", "session_actions"): json.load(open("/tmp/console_split_round2b.json"))["move"]["sessions"],
}

HEADER = '''"""console_api · {name} — moved out of {source}, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

import suijin.server.web.console_api as _facade  # the shared core + state

from fastapi import APIRouter, Body, HTTPException  # noqa: F401
from fastapi.responses import JSONResponse  # noqa: F401

router = APIRouter()  # this domain's routes; assembled into the console router
'''


def main() -> int:
    for (source_name, new_name), names in sorted(MOVES.items()):
        names = [n for n in names if n]
        if not names:
            continue
        source_path = PKG / f"{source_name}.py"
        lines = source_path.read_text().splitlines()
        tree = ast.parse("\n".join(lines))
        top = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        missing = [n for n in names if n not in top]
        if missing:
            print(f"{source_name}: SKIP missing {missing[:3]}")
            continue
        spans = []
        for name in names:
            n = top[name]
            start = n.lineno
            for dec in n.decorator_list:
                start = min(start, dec.lineno)
            spans.append((start, n.end_lineno))
        chunks = ["\n".join(lines[s - 1: e]) for s, e in sorted(spans)]
        drop = set()
        for s, e in spans:
            drop.update(range(s, e + 1))
        target = PKG / f"{new_name}.py"
        existing = target.read_text() if target.is_file() else HEADER.format(name=new_name, source=source_name)
        # keep __all__ last: insert before it when present
        if "__all__" in existing:
            head, _, tail = existing.rpartition("\n__all__")
            merged = head + "\n\n" + "\n\n".join(chunks) + "\n\n__all__" + tail
        else:
            merged = existing.rstrip("\n") + "\n\n" + "\n\n".join(chunks) + "\n"
        target.write_text(merged)
        source_path.write_text("\n".join(l for i, l in enumerate(lines, start=1) if i not in drop) + "\n")
        # refresh both __all__ lists
        for module_path in (source_path, target):
            text = module_path.read_text()
            tree2 = ast.parse(text)
            names2 = sorted(n.name for n in tree2.body if isinstance(n, ast.FunctionDef))
            if "__all__" in text:
                head, _, _tail = text.rpartition("\n__all__")
                text = head + "\n\n__all__ = " + repr(names2) + "\n"
            module_path.write_text(text)
        print(f"{source_name} -> {new_name}: moved {len(names)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
