"""One-shot: make every domain module read facade names through `_facade`.

A star import COPIES names, so a test patching `console_api._ws` would never
reach the moved code's copied binding. This rewrites each bare reference to a
facade-defined name into `_facade.<name>` (scope-aware: function locals,
parameters and imports are left alone), so patches always propagate and the
facade stays the ONE override point.
"""

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "suijin/server/web/console"
sys.path.insert(0, str(ROOT))  # this checkout's suijin, never an installed older copy


def _bound_names(node) -> set[str]:
    """Every name a function scope binds (params, assignments, imports …)."""
    bound: set[str] = set()
    if hasattr(node, "args"):  # a FunctionDef; a Module has no args
        args = node.args
        for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]:
            bound.add(a.arg)
        if args.vararg:
            bound.add(args.vararg.arg)
        if args.kwarg:
            bound.add(args.kwarg.arg)
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, (ast.Store, ast.Del)):
            bound.add(sub.id)
        elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(sub.name)
        elif isinstance(sub, ast.ExceptHandler) and sub.name:
            bound.add(sub.name)
        elif isinstance(sub, (ast.Import, ast.ImportFrom)):
            for alias in sub.names:
                bound.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(sub, ast.Global):
            bound.difference_update(sub.names)
    return bound


def rewrite(path: Path, facade_names: set[str]) -> int:
    source = path.read_text()
    tree = ast.parse(source)
    lines = source.splitlines(keepends=True)
    edits: list[tuple[int, int, int, str]] = []  # (line, col, end_col, replacement)

    def plan(scope_node, extra_bound: set[str]):
        bound = _bound_names(scope_node) | extra_bound if scope_node else extra_bound
        for sub in ast.walk(scope_node) if scope_node else tree.body:
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                if sub.id in facade_names and sub.id not in bound:
                    edits.append((sub.lineno, sub.col_offset, sub.end_col_offset, f"_facade.{sub.id}"))

    module_bound = _bound_names(tree) | {"_facade"}
    # A def is NOT a reason to skip: the facade re-exports every moved function,
    # and tests patch it THERE, so same-module calls must go through _facade too
    # (a patch on console_api.<name> then reaches every caller).
    module_bound -= {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            plan(node, module_bound)
        else:
            for sub in ast.walk(node):
                if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                    if sub.id in facade_names and sub.id not in module_bound:
                        edits.append((sub.lineno, sub.col_offset, sub.end_col_offset, f"_facade.{sub.id}"))
    # apply from the end so offsets stay valid
    for lineno, col, end_col, replacement in sorted(edits, reverse=True):
        line = lines[lineno - 1]
        lines[lineno - 1] = line[:col] + replacement + line[end_col:]
    path.write_text("".join(lines))
    return len(edits)


def main() -> int:
    import suijin.server.web.console_api as facade

    names = set(facade.__all__)
    total = 0
    for p in sorted(PKG.glob("*.py")):
        if p.name == "__init__.py":
            continue
        # the star import goes: every reference now goes through _facade
        text = p.read_text()
        text = text.replace(
            "from suijin.server.web.console_api import *  # noqa: E402,F401,F403  (the constants + core)\n", ""
        )
        p.write_text(text)
        n = rewrite(p, names)
        total += n
        print(f"{p.name}: {n} references -> _facade")
    print("total:", total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
