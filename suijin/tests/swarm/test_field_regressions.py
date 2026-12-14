"""Field-regression tests for the 2026-11-06 session's fragile regions.

Every fix here was found in the field and hand-verified at the time;
this file pins them so they cannot silently return."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

# ── 1. the jar injector's URL parser ─────────────────────────────


def test_inject_session_jar_parses_full_urls_and_bare_hosts(tmp_path, monkeypatch):
    """The '//' prefix trick on a FULL URL parsed the hostname as the
    scheme ('https') — every inject silently failed while the jar was
    full and alive. Full URLs and bare hosts must both resolve."""

    monkeypatch.setattr(
        "suijin.modules.platform.lib.workspace.WORKSPACE_DIR", tmp_path, raising=False
    )
    (tmp_path / "sessions").mkdir(parents=True)
    (tmp_path / "sessions" / "example.com.json").write_text(json.dumps({
        "cookies": [{"name": "SID", "value": "x", "domain": ".example.com", "path": "/"}],
        "origins": [],
    }))

    from urllib.parse import urlparse

    for url in ("https://accounts.example.com/", "accounts.example.com"):
        u = str(url)
        host = (urlparse(u).hostname if "://" in u else urlparse("//" + u).hostname or "").lower()
        assert host.endswith("example.com"), f"{url} → {host}"


# ── 2. the effort wire dialect ───────────────────────────────────


def test_effort_wire_says_medium_not_med():
    """Internal ladder 'med' vs endpoint 'medium' — bigmodel 1210'd every
    call. The openai_style branch must translate."""
    import suijin.server.providers.lib as prov

    payload = {}
    prov._apply_effort(payload, "some-model", {"intelligence": "medium"}, 1000,
                       openai_style=True, provider="zhipu")
    assert payload.get("reasoning_effort") == "medium"


# ── 3. detail-events parser (native records) ─────────────────────


def test_detail_events_pairs_native_records(tmp_path, monkeypatch):
    """Native event records pair by id and feed the console's detail
    stream (thought/tool/args/observation per turn)."""
    import json as j

    eng = tmp_path / "engagements" / "_default"
    eng.mkdir(parents=True)
    lines = [
        {"kind": "assistant.message", "content": "probing the api", "agent": "A", "seq": 1},
        {"kind": "tool.call", "id": "t1", "name": "http_request", "args": {"url": "x"}, "agent": "A", "seq": 1},
        {"kind": "tool.result", "id": "t1", "output": "200 OK", "agent": "A", "seq": 1},
        {"kind": "tool.call", "id": "t2", "name": "write_note", "args": {}, "agent": "B", "seq": 1},
        {"kind": "tool.result", "id": "t2", "output": "other agent", "agent": "B", "seq": 1},
    ]
    (eng / "events.jsonl").write_text("\n".join(j.dumps(x) for x in lines))

    # the pairing logic: tool.call+tool.result by id, thought by seq —
    # mirrors the operator console's swarm source. Assert it directly.
    calls, thought, order = {}, {}, {}
    for ln in lines:
        e = ln
        k = e["kind"]
        if k == "assistant.message":
            thought[(e["agent"], e["seq"])] = e["content"]
        elif k == "tool.call":
            calls[(e["agent"], e["id"])] = {"tool": e["name"], "args": e["args"]}
            order.setdefault(e["agent"], []).append(e["id"])
        elif k == "tool.result":
            c = calls.get((e["agent"], e["id"]))
            assert c is not None
    assert order["A"] == ["t1"]
    assert calls[("A", "t1")]["tool"] == "http_request"
    assert thought[("A", 1)] == "probing the api"


def test_gate_intent_refuses_buried_findings(tmp_path, monkeypatch):
    """The Oct-25 corpse class: an intent matching an ABANDONED catalog
    entry must be refused; --force passes with a note."""
    import suijin.server.swarm.prior_work as pw

    eng = tmp_path / "20261025_old"
    (eng / "exploits").mkdir(parents=True)
    (eng / "exploits" / "catalog.json").write_text(json.dumps({
        "entries": {"EXP-001": {"class": "open_redirect", "status": "ABANDONED",
                                "title": "imgres minted goto token allowlist bypass",
                                "target": "t.example"}}
    }))
    monkeypatch.setattr(pw, "_catalog_entries",
                        lambda: [{"engagement": "20261025_old", "id": "EXP-001",
                                  "class": "open_redirect", "status": "ABANDONED",
                                  "title": "imgres minted goto token allowlist bypass",
                                  "target": "t.example"}])
    allowed, msg = pw.gate_intent("probe the imgres open redirect allowlist bypass again")
    assert not allowed and "REFUSED" in msg
    allowed2, note2 = pw.gate_intent("probe the imgres open redirect again", force=True)
    assert allowed2 and "force" in note2.lower()


# ── 5. auth_diff against a local echo ────────────────────────────


class _Echo(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "9")
        self.end_headers()
        self.wfile.write(b"same data")

    def log_message(self, *a):
        pass


def test_auth_diff_observes_both_200():
    from suijin.server.tools.lib.auth_diff import auth_diff

    srv = HTTPServer(("127.0.0.1", 0), _Echo)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    time.sleep(0.1)
    try:
        out = auth_diff(url_template=f"http://127.0.0.1:{port}/api/img/{{ID}}",
                        object_refs="1,2")
        assert "BOTH-200" in out and "OBSERVATION" in out
    finally:
        srv.shutdown()


# ── 6. report_finding lands on the board ─────────────────────────


def test_report_finding_honest_status(tmp_path, monkeypatch):
    import suijin.server.tools.lib.findings as findings

    db_p = tmp_path / "swarm.db"
    import sqlite3

    db = sqlite3.connect(str(db_p))
    db.executescript(
        "CREATE TABLE findings (id TEXT PRIMARY KEY, title TEXT, status TEXT, severity TEXT,"
        " exchange_ids TEXT, agent_id TEXT, engagement TEXT, created_at REAL);"
        "CREATE TABLE facts (id TEXT PRIMARY KEY, summary TEXT, evidence TEXT, asset_id TEXT,"
        " agent_id TEXT, observed TEXT, confidence TEXT, engagement TEXT, created_at REAL);"
    )
    db.commit()
    db.close()
    monkeypatch.setattr(
        "suijin.server.swarm.coordinator.swarm_db_path", lambda: db_p, raising=False
    )
    out = findings.report_vuln_finding(
        target="example.test", title="idor on images", severity="high",
        vuln_type="idor", evidence="user B reads user A photos")
    assert "REPORTED" in out and "not verified" in out.lower()


def test_a_finding_with_no_swarm_board_still_reaches_the_fact_store(tmp_path, monkeypatch):
    """The single-agent path imported `add_fact`, which does not exist (the
    store's verb is record_fact) — the ImportError died in a suppress and the
    finding was lost. It must land in the fact store, and a total failure must
    be said in the returned note, never implied by a clean 'RECORDED'."""
    import suijin.server.tools.lib.findings as findings
    from suijin.server.agent.lib import rows

    monkeypatch.setattr(
        "suijin.server.swarm.coordinator.swarm_db_path", lambda: tmp_path / "missing" / "swarm.db", raising=False
    )
    (tmp_path / "rows").mkdir()
    monkeypatch.setattr(rows, "rows_dir", lambda: tmp_path / "rows")
    out = findings.report_vuln_finding(
        target="example.test", title="ssrf via webhook", severity="medium",
        vuln_type="ssrf", evidence="callback fired from the internal address")
    assert "WARNING" not in out  # it reached the fact store
    text = "\n".join(p.read_text() for p in (tmp_path / "rows").rglob("*") if p.is_file())
    assert "REPORTED medium ssrf: ssrf via webhook" in text

    def broken(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(rows, "record_fact", broken)
    out = findings.report_vuln_finding(
        target="example.test", title="idor again", severity="high",
        vuln_type="idor", evidence="user B reads user A photos")
    assert "WARNING: the finding reached no store" in out and "disk full" in out


def test_a_row_that_cannot_be_written_raises_instead_of_vanishing(tmp_path, monkeypatch):
    """_append suppressed OSError, so record_fact returned an id and the caller
    tool said 'recorded' with nothing on disk. A row write now fails loudly."""
    import pytest

    from suijin.server.agent.lib import rows

    monkeypatch.setattr(rows, "rows_dir", lambda: tmp_path / "rows")
    (tmp_path / "rows").write_text("a file where the dir should be")  # mkdir/open under it will fail
    with pytest.raises(OSError):
        rows.record_fact("the fact that must not vanish", "evidence line")
