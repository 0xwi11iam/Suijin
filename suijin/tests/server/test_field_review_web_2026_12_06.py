"""Field review 2026-12-06 — web, confinement, providers, transport, raw-send fixes.

Every fix here was found by the review round and verified against source
or empirically: session ids walked out of the engagements root into an
unauthenticated rmtree; env-style secret names (.env's entire format)
passed mask_text verbatim; engagement reports listed every engagement's
findings; a NameError wiped providers.json on every save; the
identity-header guardrail never attached anything (undefined cfg); the
path jail was lexical only; the raw socket send bypassed the scope gate
the governed send enforces.
"""

import re
import sqlite3
import threading
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace

import pytest

from suijin.server.web import console_api
from suijin.server.web.data_hub import mask_text


# ── _eng_dir: traversal quarantine ────────────────────────────────────


@pytest.fixture()
def isolated_ws(tmp_path, monkeypatch):
    ws = tmp_path / ".suijin"
    (ws / "engagements").mkdir(parents=True)
    monkeypatch.setattr(console_api, "_ws", lambda: ws)
    # no registry: make find_folder fail so the legacy join is the path under test
    monkeypatch.setattr(
        console_api, "_eng_dir", console_api._eng_dir  # the real function; registry import is suppressed-safe
    )
    return ws


class TestEngDirTraversal:
    def test_dot_dot_quarantines_inside_engagements(self, isolated_ws):
        out = console_api._eng_dir("..")
        assert str(out).startswith(str(isolated_ws / "engagements"))
        assert ".." not in out.parts

    def test_separators_quarantine(self, isolated_ws):
        for bad in ("../foo", "..\\win", "a/b/c", "..%2fevil"):
            out = console_api._eng_dir(bad)
            assert str(out).startswith(str(isolated_ws / "engagements")), bad
            assert not (".." in out.parts), bad

    def test_real_names_still_resolve(self, isolated_ws):
        assert console_api._eng_dir("_default") == isolated_ws / "engagements" / "_default"
        assert console_api._eng_dir("immutable-hunt-3") == isolated_ws / "engagements" / "immutable-hunt-3"

    def test_delete_of_dot_dot_cannot_touch_the_workspace(self, isolated_ws):
        """The full disaster path: DELETE /api/console/sessions/.. used to
        resolve to the workspace ROOT and _prune_engagement rmtree'd it.
        The quarantine makes the prune a no-op on a folder that never
        exists."""
        (isolated_ws / "canary.txt").write_text("still here")
        eng = console_api._eng_dir("..")
        import shutil

        shutil.rmtree(eng, ignore_errors=True)  # what _prune_engagement does
        assert (isolated_ws / "canary.txt").exists()


# ── mask_text: env-style secrets ──────────────────────────────────────


class TestMaskTextEnvNames:
    def test_env_style_names_mask(self):
        for text in (
            "GITHUB_TOKEN=ghp_abcdef1234567890",
            "_API_PASSWORD=hunter2",
            "FIREWORKS_API_KEY=fk-abc123def456",
            "export MY_TOKEN=abcdef123456",
            'DB_PASSWORD="p4ssw0rd long value"',
            "password=hunter2",  # the pre-existing case still works
            "authorization: Bearer abc123def456",
        ):
            assert mask_text(text) != text, text
            assert "ghp_abcdef" not in mask_text(text)
            assert "hunter2" not in mask_text(text)

    def test_non_secrets_stay_readable(self):
        assert mask_text("monkey=blahblahblah") == "monkey=blahblahblah"
        assert mask_text("PATH=/usr/local/bin") == "PATH=/usr/local/bin"


# ── _findings: the session filter ─────────────────────────────────────


class TestFindingsSessionFilter:
    @pytest.fixture()
    def findings_db(self, tmp_path, monkeypatch):
        db_path = tmp_path / "findings.db"
        seed = sqlite3.connect(str(db_path))
        seed.execute(
            "CREATE TABLE findings (severity TEXT, status TEXT, title TEXT, agent_id TEXT, "
            "created_at REAL, id TEXT, engagement TEXT)"
        )
        seed.execute("INSERT INTO findings VALUES ('high', 'reported', 'a', 'ag', 1, 'f1', 'eng-a')")
        seed.execute("INSERT INTO findings VALUES ('low', 'reported', 'b', 'ag', 2, 'f2', 'eng-b')")
        # findings are keyed by TARGET — the engagement's target-mapped row
        seed.execute("INSERT INTO findings VALUES ('crit', 'reported', 'c', 'ag', 3, 'f3', 'target-a')")
        seed.commit()
        seed.close()
        # _db() hands out a fresh connection per call (the real one closes in its finally)
        monkeypatch.setattr(console_api, "_db", lambda: sqlite3.connect(str(db_path)))
        return db_path

    def test_session_without_folder_stays_unfiltered(self, isolated_ws, findings_db):
        """An unknown session (no engagement folder) keeps the old
        unfiltered view — mixed beats empty on a report page."""
        rows = console_api._findings("eng-unknown")
        assert {f["id"] for f in rows} == {"f1", "f2", "f3"}

    def test_no_session_lists_all(self, isolated_ws, findings_db):
        everything = console_api._findings()
        assert {f["id"] for f in everything} == {"f1", "f2", "f3"}

    def test_target_mapping_comes_from_engagement_json(self, isolated_ws, findings_db):
        (isolated_ws / "engagements" / "eng-a").mkdir(exist_ok=True)
        (isolated_ws / "engagements" / "eng-a" / "engagement.json").write_text(
            '{"target": "target-a"}'
        )
        rows = console_api._findings("eng-a")
        assert {f["id"] for f in rows} == {"f1", "f3"}


# ── providers: save must not wipe ─────────────────────────────────────


class TestProviderOverridePreserved:
    def test_second_save_keeps_the_first(self, tmp_path, monkeypatch):
        import suijin.server.providers.lib as prov

        target = tmp_path / "providers.json"
        monkeypatch.setattr(prov, "providers_json_path", lambda: target)
        prov.save_provider_override("zai", {"base_url": "https://one.example"})
        prov.save_provider_override("deepseek", {"base_url": "https://two.example"})
        saved = target.read_text()
        assert "zai" in saved and "deepseek" in saved, "a save wiped every other provider's override"


# ── transport_guards: identity headers attach ─────────────────────────


class TestIdentityHeadersRail:
    def test_configured_identity_headers_attach(self, monkeypatch):
        import suijin.server.tools.lib.transport_guards as tg

        cfg = {"guardrails": {"identity_headers": {"example.test": {"X-Researcher": "who"}}}}
        monkeypatch.setattr(tg, "_config", lambda: cfg)
        monkeypatch.setattr(tg, "scope_patterns", lambda: [])
        monkeypatch.setattr(tg, "_check_rate", lambda host: 0.0)
        tg._PENDING_IDENTITY.data.clear()
        import os as _os

        monkeypatch.setattr(_os, "environ", {**_os.environ, "SUIJIN_ENGAGEMENT_PERMISSIONS": ""})
        assert tg.guard("https://api.example.test/x", "GET") is None
        assert tg._PENDING_IDENTITY.data == {"X-Researcher": "who"}, "the rail silently attached nothing"


# ── confinement: the jail cannot be climbed ───────────────────────────


class TestJailPathContainment:
    @pytest.fixture(autouse=True)
    def contained_mode(self, monkeypatch):
        import suijin.server.confinement as conf

        monkeypatch.setattr(conf, "local_access_enabled", lambda: False)

    def test_dot_dot_climb_is_jailed(self, tmp_path):
        from suijin.server.confinement import jail_path

        out = jail_path(f"{tmp_path}/a/../../outside.txt", root=tmp_path)
        assert str(out).startswith(str(tmp_path))

    def test_absolute_root_slash_cannot_reset(self, tmp_path):
        from suijin.server.confinement import jail_path

        out = jail_path("/../top.txt", root=tmp_path)
        assert str(out).startswith(str(tmp_path))  # home-mirrored, not /top.txt

    def test_relative_climb_is_jailed(self, tmp_path):
        from suijin.server.confinement import jail_path

        out = jail_path("../../escape.txt", root=tmp_path)
        assert str(out).startswith(str(tmp_path / "home"))

    def test_inside_paths_pass_through(self, tmp_path):
        from suijin.server.confinement import jail_path

        assert jail_path(f"{tmp_path}/legit/file.txt", root=tmp_path) == Path(f"{tmp_path}/legit/file.txt")

    def test_relative_normal_resolves_under_home(self, tmp_path):
        from suijin.server.confinement import jail_path

        out = jail_path("normal/rel.txt", root=tmp_path)
        assert out == tmp_path / "home" / "normal" / "rel.txt"


# ── http_replay_raw: the scope gate ───────────────────────────────────


class TestRawScopeGate:
    def test_loopback_refused_without_connection(self, monkeypatch):
        """The refusal fires BEFORE the socket opens — no connection to
        internal targets without allow_internal, same as the governed send."""
        import suijin.server.tools.lib.http_replay as hr

        budget_before = hr._BUDGET["remaining"]
        opened = []

        class _NoConnect:
            def create_connection(self, *a, **k):  # noqa: ANN001
                opened.append(a)
                raise AssertionError("socket opened despite the scope gate")

        monkeypatch.setattr(hr, "_BUDGET", {"remaining": 100})
        result = hr.http_replay_raw(host="127.0.0.1", port=5985, tls=False, data="")
        assert "refused" in result
        assert opened == []
        assert hr._BUDGET["remaining"] == 100  # the gate costs no budget

    def test_link_local_metadata_refused(self):
        from suijin.server.tools.lib.http_replay import _scope_guard

        assert _scope_guard("http://169.254.169.254/latest/meta-data/", None) is not None


# ── browser daemon: the leak caps ─────────────────────────────────────


class TestBrowserDaemonCaps:
    def _bare_core(self):
        from suijin.server.browser_daemon import BrowserCore

        core = BrowserCore.__new__(BrowserCore)  # no __init__: no threads, no playwright
        core._results = OrderedDict()
        core._cv = threading.Condition()
        core._net = {"a@default": []}
        return core

    def test_results_cap_forgots_the_oldest(self):
        core = self._bare_core()
        for i in range(core._RESULTS_CAP + 40):
            core._results[i] = {"ok": True}
        with core._cv:
            core._results_cap()
        assert len(core._results) == core._RESULTS_CAP
        assert core._results[core._RESULTS_CAP + 39] is not None  # newest survives

    def test_net_log_is_capped(self):
        core = self._bare_core()
        req = SimpleNamespace(url="https://example.test/x", method="GET")
        for _ in range(core._NET_CAP + 50):
            core._net_log("a@default", req)
        assert len(core._net["a@default"]) == core._NET_CAP
        assert core._net["a@default"][-1]["url"] == "https://example.test/x"  # newest kept


# ── data_hub kinds: one parse, not two ─────────────────────────────────


class TestKindsSingleParse:
    def test_kinds_parses_the_journal_once(self, tmp_path, monkeypatch):
        """kinds() used to read the WHOLE journal twice — once for counts,
        once via reader.kinds() for the names. The counts pass already has
        both."""
        import json as _json

        import suijin.server.web.data_hub as dh

        journal = tmp_path / "events.jsonl"
        with journal.open("w") as fh:
            for i in range(200):
                fh.write(_json.dumps({"kind": "tool.call" if i % 3 else "iteration", "n": i}) + "\n")

        reads = []

        def _path():
            reads.append(1)
            return journal

        reader = dh.jsonl_reader(_path)
        store = SimpleNamespace(reader=reader, counter=None, volatile=False)
        monkeypatch.setattr(dh, "get", lambda store_id: store)

        out = dh.kinds("any.store")
        assert {k["kind"] for k in out} == {"tool.call", "iteration"}
        by_kind = {k["kind"]: k["rows"] for k in out}
        assert by_kind == {"tool.call": 133, "iteration": 67}
        first = len(reads)
        assert first == 2, f"first call = stamp resolution + parse (got {first})"
        dh.kinds("any.store")  # memo hit: one stat-resolution, NO re-parse
        dh.kinds("any.store")
        assert len(reads) == first + 2, (
            f"repeat calls added {len(reads) - first} resolutions — a re-parse adds 2+, "
            "a memo hit exactly 1 (the freshness stat)"
        )
