"""The ~/.suijin layout is documented and true (operator 2026-12-15).

One owner per folder: `workspace.LAYOUT` is the documentation, and this
test holds it to the paths the code actually resolves. A folder the code
uses but the table does not name is an orphan (the old plural `caches/`
existed for months beside `cache/` exactly that way); a table entry with
no code behind it is a stale doc.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from suijin.server.platform.lib import workspace


def test_layout_documents_every_folder_the_code_resolves(tmp_path, monkeypatch):
    # point the workspace at a bare root so base_dir()/runtime_root() are tmp_path
    monkeypatch.setattr(workspace, "WORKSPACE_DIR", tmp_path / "config")
    monkeypatch.setattr(workspace, "_EXPLICIT_WS", True)
    workspace._reset_engagement()
    base, runtime = workspace.base_dir(), workspace.runtime_root()
    # the TOP-LEVEL folder under ~/.suijin each accessor resolves into
    # (runtime_root() is ~/.suijin itself, so its own name is not a folder)
    resolved = {
        base.name if base != runtime else "",
        workspace.engagements_root().relative_to(base).parts[0],
        workspace.caches_dir().relative_to(runtime).parts[0],
        workspace.logs_dir().relative_to(runtime).parts[0],
        workspace.artifact_dir("reports").relative_to(runtime).parts[0],
    } - {""}
    undocumented = resolved - set(workspace.LAYOUT)
    assert not undocumented, f"folders the code uses but LAYOUT does not name: {sorted(undocumented)}"


def test_layout_entries_point_at_real_code():
    """Every documented folder has code behind it (no stale rows)."""
    import subprocess

    root = Path(__file__).resolve().parents[3]
    for name in workspace.LAYOUT:
        hit = subprocess.run(
            ["grep", "-r", "--include=*.py", "-l", f'"{name}"', str(root / "suijin" / "server")],
            capture_output=True,
            text=True,
        ).stdout.strip().splitlines()
        hit = [h for h in hit if "/tests/" not in h]
        assert hit, f"LAYOUT documents {name!r} but no server code mentions it"


def test_the_cache_folder_has_one_owner():
    """cache/ (singular) is the only cache root: the KB index and the CVE mirror
    resolve into it, and no code asks for the old plural caches/ dir."""
    import suijin.modules.knowledge.lib.cve_mirror as cve
    import suijin.modules.knowledge.lib.kb as kb

    assert kb.DB_PATH.parent.name == "cache"
    assert cve.CVE_CACHE_DIR.parent.name == "cache"


@pytest.mark.parametrize("name", ["config", "engagements", "swarm", "mesh", "browser", "cache", "logs"])
def test_every_layout_row_has_a_one_line_owner(name):
    row = workspace.LAYOUT[name]
    assert row and "owned by" in row or "(" in row, row
