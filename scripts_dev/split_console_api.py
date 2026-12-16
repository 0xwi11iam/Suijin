"""One-shot: split console_api.py by MOVING code into domain modules.

The facade (console_api.py) keeps the shared core, the module state and every
re-export; the domain modules hold their own code and read the facade lazily
(``_facade``), so the state has ONE home and tests keep one override point.
"""

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "suijin/server/web/console_api.py"
OUT = ROOT / "suijin/server/web/console"


def main() -> int:
    assignment = json.load(open("/tmp/console_split_assignment.json"))
    source = API.read_text()
    lines = source.splitlines()
    tree = ast.parse(source)

    top = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))]
    by_name = {n.name: n for n in top}

    # each domain function's span, INCLUDING its @router decorator lines
    spans: dict[str, tuple[int, int]] = {}
    for n in top:
        start = n.lineno
        for dec in n.decorator_list:
            start = min(start, dec.lineno)
        spans[n.name] = (start, n.end_lineno)

    domains = assignment["domains"]
    written: dict[str, list[str]] = {}
    for domain, members in sorted(domains.items()):
        members = [m for m in members if m in by_name]
        if not members:
            continue
        chunks = []
        for name in sorted(members, key=lambda m: spans[m][0]):
            start, end = spans[name]
            chunks.append("\n".join(lines[start - 1: end]))
        header = (
            f'"""console_api · {domain} — moved out of the one file, unchanged.\n\n'
            "The shared core, the module state and the re-exports stay in the facade\n"
            "(console_api.py); this module reads them through ``_facade`` so the state\n"
            "has ONE home and tests keep ONE override point.\n\"\"\"\n\n"
            "from __future__ import annotations\n\n"
            "import suijin.server.web.console_api as _facade  # the shared core + state\n\n"
        )
        path = OUT / f"{domain}.py"
        path.write_text(header + "\n\n".join(chunks) + "\n", encoding="utf-8")
        written[domain] = members
        print(f"wrote {path.relative_to(ROOT)}: {len(members)} funcs")

    # the facade: drop the moved spans, add the re-exports
    moved = {name for members in written.values() for name in members}
    drop: set[int] = set()
    for name in moved:
        start, end = spans[name]
        drop.update(range(start, end + 1))
    kept = [line for i, line in enumerate(lines, start=1) if i not in drop]
    exports = ["", "# ── domain modules: re-exported so every name keeps ONE home for callers ──"]
    for domain, members in sorted(written.items()):
        names = ", ".join(sorted(members))
        exports.append(f"from suijin.server.web.console.{domain} import (  # noqa: E402,F401")
        exports.append(f"    {names},")
        exports.append(")")
    API.write_text("\n".join(kept + exports) + "\n", encoding="utf-8")
    print(f"facade: {len(moved)} funcs moved, {len(kept)} lines kept")
    return 0


if __name__ == "__main__":
    sys.exit(main())
