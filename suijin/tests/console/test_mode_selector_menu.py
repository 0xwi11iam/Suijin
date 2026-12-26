"""The mode selector's menu — every mode must be REACHABLE.

Regression history: the v6.9.0 "Focus Release" trimmed the selector and
silently dropped Settings; the settings TUI survived as an orphan module
with no way to open it. These tests pin the exact menu — a row that
disappears (or reappears) is a FAILURE, not a quiet feature reduction
nobody notices until they go looking for it.

The operator's menu (2026-12-19): Red Team / Settings / Exit — TWO modes.
The advanced/basic spine, Operator Tools, and the Swarm Control row are
retired; their CLI verbs (load, replay, clean, swarm …) keep working.
"""

from __future__ import annotations

from pathlib import Path

MAIN = Path(__file__).resolve().parents[2] / "main.py"

#: the exact menu rows, in order — TWO modes, that is the whole selector
EXPECTED_MENU = ("Red Team", "Settings", "Exit")


def _source() -> str:
    return MAIN.read_text(encoding="utf-8")


def _selector_block() -> str:
    """The selector's print + dispatch block (the first `except` AFTER the
    menu header)."""
    src = _source()
    start = src.index("Select Mode")
    end = src.index("except (KeyboardInterrupt, EOFError)", start)
    return src[start:end]


def test_the_selector_is_exactly_two_modes():
    block = _selector_block()
    for row in EXPECTED_MENU:
        assert row in block, f"menu row missing: {row}"
    # …and in order
    at = [block.index(row) for row in EXPECTED_MENU]
    assert at == sorted(at), f"menu rows out of order: {list(zip(EXPECTED_MENU, at, strict=True))}"
    # nothing else advertises itself as a mode
    for retired in ("Operator Tools", "Swarm Control", "Operational Module"):
        assert retired not in block, f"{retired!r} is retired — it must not be a menu row"


def test_the_selector_is_named_select_mode():
    src = _source()
    assert "Select Mode" in src
    assert "Mode Selector" not in src


def test_the_first_mode_row_sits_directly_under_the_panel():
    """The blank spacer row between the panel and the first mode is gone
    (operator 2026-12-19: 'close up the row of spacing')."""
    block = _selector_block()
    header_at = block.index("Select Mode")
    first_row_at = block.index("Red Team")
    between = block[header_at:first_row_at]
    assert between.count("\n") == 1, (
        "a spacing row crept back between the panel and the first mode"
    )


def test_the_retired_menus_are_gone_from_main():
    src = _source()
    for gone in ("OPERATOR_TOOLS", "_swarm_menu", "operator_menu", "operator_mode"):
        assert gone not in src, f"{gone!r} is retired — it must not be in main.py"


def test_no_module_imports_the_retired_operator_tui():
    """OperatorTUI is deleted; nothing anywhere may import it again."""
    import suijin

    root = Path(suijin.__file__).resolve().parent
    me = Path(__file__).resolve()
    hits = []
    for path in root.rglob("*.py"):
        if path == me:  # this pin mentions the retired module by name
            continue
        if "operator_tui" in path.read_text(encoding="utf-8", errors="replace"):
            hits.append(str(path))
    assert not hits, f"modules still referencing the retired operator_tui: {hits}"
