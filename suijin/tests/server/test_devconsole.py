"""The dev console on a fresh data home — honest results, never a lie.

DevOps proven these live on a fresh data home (agent-vault/collab/tasks/
devconsole-bugs.md): ``findings``/``errors`` crashed with sqlite OperationalError
when swarm.db did not exist yet, ``delete`` claimed success while the chat stayed
listed and on disk (a swallowed prune failure), and ``errors <session>`` queried
an events table nothing writes — the real errors live in the engagement's
events.jsonl. Plus the ``py`` verb never showed an expression's value. Tests are
class-level, against a temp workspace with NO swarm.db unless a test makes one.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import types as _types

import pytest

from suijin.server.web import console_api


@pytest.fixture()
def fresh_home(tmp_path, monkeypatch):
    """A workspace with engagements/ but NO swarm/ — the fresh-data-home shape."""
    ws = tmp_path / ".suijin"
    (ws / "engagements").mkdir(parents=True)
    monkeypatch.setattr(console_api, "_ws", lambda: ws)
    monkeypatch.setattr(console_api, "_bus", lambda: None)
    monkeypatch.setattr(console_api, "_chat_running", set())
    monkeypatch.setattr(console_api, "_chat_streamed", {})
    monkeypatch.setattr(console_api, "_deleted_sessions", set())
    monkeypatch.setattr(console_api, "_deleted_at", {})
    monkeypatch.setattr(console_api, "_rings", {})
    monkeypatch.setattr(console_api, "_seqs", {})
    fake_index = _types.ModuleType("suijin.server.platform.lib.engagement_index")
    fake_index.rebuild = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "suijin.server.platform.lib.engagement_index", fake_index)
    return ws


def _chat(ws, title="hello there"):
    created = console_api.sessions_create({"title": title, "kind": "chat"})["session"]
    return created["id"]


# ── rule 1: a missing swarm.db is an honest empty result, never a crash ─────────────────────


class TestSessionsVerbShowsEachSessionsKind:
    """The sessions verb names what each row IS (Beta 2026-12-14: every row printed
    `(?)` because engagements_list's records carried no kind)."""

    def test_a_chat_and_an_engagement_each_print_their_own_kind(self, fresh_home):
        chat = _chat(fresh_home)
        hunt = console_api.sessions_create({"title": "hunt example.com", "kind": "engagement"})["session"]["id"]
        out = console_api.devconsole_command("sessions")
        assert "?" not in out, f"no row may be a question mark: {out}"
        assert f"{chat}  (chat)" in out
        assert f"{hunt}  (engagement)" in out


class TestFindingsAndErrorsOnAFreshHome:
    def test_findings_with_no_db_at_all_is_an_honest_empty(self, fresh_home):
        assert not (fresh_home / "swarm").exists()  # the fresh-home precondition
        out = console_api.devconsole_command("findings")
        assert "OperationalError" not in out
        assert "unable to open database file" not in out
        assert "no swarm db" in out
        assert not (fresh_home / "swarm").exists(), "a read must not create the db"

    def test_findings_with_an_empty_db_is_honest_too(self, fresh_home):
        (fresh_home / "swarm").mkdir()
        sqlite3.connect(str(fresh_home / "swarm" / "swarm.db")).close()
        out = console_api.devconsole_command("findings")
        assert "no findings" in out

    def test_errors_with_no_db_at_all_is_an_honest_empty(self, fresh_home):
        out = console_api.devconsole_command("errors some-chat")
        assert "OperationalError" not in out
        assert "no errors recorded" in out

    def test_errors_without_a_session_says_the_usage(self, fresh_home):
        assert "usage" in console_api.devconsole_command("errors")

    def test_errors_reads_journaled_error_records_not_a_dead_table(self, fresh_home):
        """errors <session> is pointed at the REAL source: the engagement's
        events.jsonl — kind assistant.message with phase error."""
        slug = _chat(fresh_home)
        log = console_api._eng_dir(slug) / "events.jsonl"
        records = [
            {"kind": "user.message", "content": "look at this", "ts": "2026-12-14T10:00:00.000Z"},
            {"kind": "assistant.reasoning", "content": "thinking", "ts": "2026-12-14T10:00:01.000Z"},
            {"kind": "assistant.message", "phase": "error", "content": "provider 500 — upstream dead",
             "ts": "2026-12-14T10:00:02.000Z"},
            {"kind": "assistant.message", "phase": "final", "content": "all good now",
             "ts": "2026-12-14T10:00:03.000Z"},
            {"kind": "assistant.message", "phase": "error", "content": "attempt 2 failed — retrying",
             "ts": "2026-12-14T10:00:04.000Z"},
        ]
        log.write_text("\n".join(json.dumps(r) for r in records) + "\n")
        out = console_api.devconsole_command(f"errors {slug}")
        assert "provider 500 — upstream dead" in out
        assert "attempt 2 failed — retrying" in out
        assert "all good now" not in out and "thinking" not in out and "look at this" not in out

    def test_errors_for_a_session_with_no_journal_is_empty(self, fresh_home):
        slug = _chat(fresh_home)
        out = console_api.devconsole_command(f"errors {slug}")
        assert out == "(no errors recorded)"

    def test_the_finding_render_helpers_do_not_crash_on_a_fresh_home(self, fresh_home):
        rec = {"id": "f1", "title": "SQLi on login", "engagement": "some-engagement", "expId": "exp-1"}
        assert console_api._finding_evidence(rec) == []
        text = console_api._finding_description(rec)
        assert isinstance(text, str) and "SQLi" in text  # falls back to the title
        meta = console_api._submission_metadata(rec, None)
        assert isinstance(meta, dict) and meta.get("class") is not None  # the defaults answered


# ── rule 2: delete either deletes or reports — never claims success ─────────────────────────


class TestDeleteOnAFreshHome:
    def test_delete_on_a_fresh_home_removes_the_session_from_the_list_and_disk(self, fresh_home):
        slug = _chat(fresh_home)
        folder = console_api._eng_dir(slug)
        assert folder.is_dir() and slug in [e.get("id") for e in console_api.engagements_list()["engagements"]]
        out = console_api.devconsole_command(f"delete {slug}")
        assert f"deleted {slug}" in out
        assert slug not in [e.get("id") for e in console_api.engagements_list()["engagements"]]
        assert not folder.exists(), "the chat's disk folder must be gone"

    def test_delete_reports_a_real_prune_failure_instead_of_lying(self, fresh_home, monkeypatch):
        slug = _chat(fresh_home)

        def refusing_prune(session_id):
            raise PermissionError("disk says no")

        monkeypatch.setattr(console_api, "_prune_engagement", refusing_prune)
        out = console_api.devconsole_command(f"delete {slug}")
        assert "deleted" not in out.split("—")[0] or "could not" in out or "PermissionError" in out
        assert "disk says no" in out or "PermissionError" in out  # the failure is the message
        assert folder_exists(console_api, slug), "an unpruned folder must stay (evidence may live there)"

    def test_delete_of_a_swarm_id_refuses_and_does_not_claim_deleted(self, fresh_home):
        out = console_api.devconsole_command("delete swarm-2026-12-14-101010")
        assert not out.startswith("deleted"), "a refused delete must never say 'deleted <id>'"
        assert "swarm" in out  # the guard's own sentence came through

    def test_delete_still_works_when_a_db_exists(self, fresh_home):
        (fresh_home / "swarm").mkdir()
        db = sqlite3.connect(str(fresh_home / "swarm" / "swarm.db"))
        db.execute("CREATE TABLE agents (id TEXT PRIMARY KEY, swarm TEXT, status TEXT, current_intent TEXT, last_heartbeat REAL)")
        db.execute("CREATE TABLE intents (id TEXT PRIMARY KEY, text TEXT, title TEXT, state TEXT, created_at REAL, swarm TEXT, updated_at REAL, engagement TEXT, agent_id TEXT)")
        db.execute("CREATE TABLE findings (id TEXT PRIMARY KEY, program TEXT, engagement TEXT, target TEXT, title TEXT, severity TEXT, created_at TEXT DEFAULT '')")
        db.commit()
        db.close()
        slug = _chat(fresh_home)
        out = console_api.devconsole_command(f"delete {slug}")
        assert f"deleted {slug}" in out
        assert not console_api._eng_dir(slug).exists()


def folder_exists(api, slug):
    return api._eng_dir(slug).exists()


# ── the py verb answers ──────────────────────────────────────────────────────────────────────


class TestPyVerb:
    def test_py_shows_the_repr_of_the_last_expression(self, fresh_home):
        assert console_api.devconsole_command("py 1+1") == "2"
        assert console_api.devconsole_command("py 'a' * 3") == "'aaa'"

    def test_py_print_still_works(self, fresh_home):
        assert console_api.devconsole_command("py print('hello')") == "hello"

    def test_py_a_statement_without_a_value_is_still_no_output(self, fresh_home):
        assert console_api.devconsole_command("py x = 1") == "(no output)"

    def test_py_errors_report_as_before(self, fresh_home):
        assert "ZeroDivisionError" in console_api.devconsole_command("py 1/0")


# ── capture: the CLI verb is reachable from the dev console ────────────────────────────────


class TestCaptureVerb:
    def test_capture_start_and_stop_run_the_one_browser_service(self, fresh_home, monkeypatch):
        from suijin.server import browser_service

        seen = []
        monkeypatch.setattr(browser_service, "start_capture", lambda t: seen.append(("start", t)) or f"capture open for {t}")
        monkeypatch.setattr(browser_service, "stop_capture", lambda t: seen.append(("stop", t)) or f"capture saved: {t}")
        out = console_api.devconsole_command("capture start example.com")
        assert "capture open for example.com" in out
        out = console_api.devconsole_command("capture stop example.com")
        assert "capture saved: example.com" in out
        assert seen == [("start", "example.com"), ("stop", "example.com")]

    def test_capture_without_a_target_says_the_usage(self, fresh_home):
        out = console_api.devconsole_command("capture start")
        assert "usage" in out.lower()

    def test_help_names_capture(self, fresh_home):
        assert "capture" in console_api.devconsole_command("help")
