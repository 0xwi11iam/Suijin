"""QA-home isolation: a SUIJIN_WORKSPACE instance never writes outside its home.

The Debugger's live proof (agent-vault/qa-console-isolation.md) found three
cross-home leaks on the QA console (port 8799, data home ~/.suijin/tmp/qa-home):

1. engagement_index.rebuild() defaulted its root to Path.home()/".suijin" —
   a QA session create/delete rebuilt the OPERATOR's real engagements/index.json
   (and read the real swarm.db findings counts) instead of its own.
2. memory_guard._log() appended the web sampler's line to the real
   ~/.suijin/logs/memory-guard.log.
3. The failed-hunt hint read the real logs/swarm-coordinator.log.

All three now route through the workspace opinions (runtime_root/logs_dir).
Each test proves the write/read lands in the override home while the real
home's file stays untouched (mtime unchanged).
"""

from __future__ import annotations

import json
from pathlib import Path

from suijin.server.platform.lib import workspace as workspace_module


def _real_home_guard(path: Path) -> float:
    """mtime_ns of a REAL-home file before the call — asserted unchanged after."""
    return path.stat().st_mtime_ns if path.exists() else -1.0


def test_engagement_index_rebuild_stays_in_the_override_home(tmp_path, monkeypatch):
    import sqlite3

    from suijin.server.platform.lib import engagement_index

    real_index = Path.home() / ".suijin" / "engagements" / "index.json"
    real_before = _real_home_guard(real_index)

    ws = tmp_path / "qa-home"
    (ws / "swarm").mkdir(parents=True)
    (ws / "engagements" / "qa-engagement").mkdir(parents=True)
    (ws / "engagements" / "qa-engagement" / "engagement.json").write_text(
        json.dumps({"id": "qa-engagement", "title": "QA engagement"})
    )
    (ws / "engagements" / "qa-engagement" / "events.jsonl").write_text('{"kind": "note"}\n')
    db = sqlite3.connect(str(ws / "swarm" / "swarm.db"))
    db.execute("CREATE TABLE findings (engagement TEXT, title TEXT)")
    db.execute("INSERT INTO findings VALUES ('qa-engagement', 'example finding')")
    db.commit()
    db.close()

    monkeypatch.setattr(workspace_module, "runtime_root", lambda: ws)
    out = engagement_index.rebuild()

    local_index = ws / "engagements" / "index.json"
    assert local_index.is_file(), "the rebuild never wrote the override home's index"
    ids = [e.get("id") for e in json.loads(local_index.read_text()).get("engagements", [])]
    assert "qa-engagement" in ids, f"the QA engagement is missing from its own index: {out}"
    assert _real_home_guard(real_index) == real_before, (
        "a SUIJIN_WORKSPACE instance rebuilt the OPERATOR's real engagements/index.json"
    )


def test_memory_guard_log_lands_in_the_override_home(tmp_path, monkeypatch):
    from suijin.server.platform.lib import memory_guard

    real_log = Path.home() / ".suijin" / "logs" / "memory-guard.log"
    real_before = _real_home_guard(real_log)

    ws = tmp_path / "qa-home"
    monkeypatch.setattr(workspace_module, "logs_dir", lambda: ws / "logs")
    memory_guard._log("isolation-test sample")

    local_log = ws / "logs" / "memory-guard.log"
    assert local_log.is_file(), "the guard log never landed in the override home"
    assert "isolation-test sample" in local_log.read_text()
    assert _real_home_guard(real_log) == real_before, (
        "the QA web sampler appended to the OPERATOR's real memory-guard.log"
    )


def test_failed_hunt_hint_reads_the_override_coordinator_log(tmp_path, monkeypatch):
    from suijin.server.web import console_api

    ws = tmp_path / "qa-home"
    log_dir = ws / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "swarm-coordinator.log").write_text("2026-01-01 boot ok\n2026-01-02 bind failed: port busy\n")

    monkeypatch.setattr(workspace_module, "logs_dir", lambda: log_dir)
    hint = console_api._coordinator_log_hint()
    assert "bind failed" in hint, f"the hint must read the override home's coordinator log, got: {hint!r}"
    assert "boot ok" not in hint, "the hint must be the LAST line only"


def test_failed_hunt_hint_is_silent_without_a_log(tmp_path, monkeypatch):
    from suijin.server.web import console_api

    monkeypatch.setattr(workspace_module, "logs_dir", lambda: tmp_path / "qa-home" / "logs")
    assert console_api._coordinator_log_hint() == ""


def test_production_runtime_root_is_unchanged(monkeypatch):
    """No override: runtime_root() is still ~/.suijin — the fix must not move
    production behavior, only the override homes."""
    monkeypatch.setattr(workspace_module, "WORKSPACE_DIR", Path.home() / ".suijin" / "config")
    assert workspace_module.runtime_root() == Path.home() / ".suijin"
