"""Regressions for the 2026-12-02 dispatch audit.

Pinned here: the catalog builder's self-recursion (which emptied the pack-tool
registry, leaving every pack tool answering TOOL NOT FOUND), and the shared
ledgers (repeat guard / action cache / fetched pages) that crossed agents in
one process.
"""

import time

import pytest

from suijin.server.tools.lib import dispatch, ux_tools
from suijin.server.tools.lib.scope import scope as dispatch_scope


@pytest.fixture(autouse=True)
def _clean_ledgers():
    def clear():
        dispatch._REPEAT_STATE["fails"].clear()
        dispatch._REPEAT_STATE["last_error"].clear()
        dispatch._REPEAT_STATE["blocked"] = 0
        dispatch._FETCHED_AUTH_TARGETS.clear()
        ux_tools.cache_clear()

    clear()
    yield
    clear()


def test_catalog_keeps_pack_tools():
    from suijin.modules.loader import discover_modules, get_module_tools

    discover_modules()
    before = set(get_module_tools())
    catalog = dispatch.get_tool_catalog()
    after = set(get_module_tools())

    assert catalog
    assert after == before, "a catalog build emptied the pack-tool registry"
    assert len(dispatch.list_route_tools()) >= len(before)


def test_catalog_is_memoized():
    dispatch.get_tool_catalog()
    started = time.monotonic()
    again = dispatch.get_tool_catalog()
    assert time.monotonic() - started < 0.2
    assert again == dispatch.get_tool_catalog()


def test_discovery_is_reentrant(monkeypatch):
    """A scan triggered while a scan runs must not empty the registry."""
    from suijin.modules import loader

    real = loader._force_load_module
    fired = {"n": 0}

    def nested(module_name, file_path):
        if fired["n"] == 0:
            fired["n"] = 1
            loader.discover_modules()
        return real(module_name, file_path)

    monkeypatch.setattr(loader, "_force_load_module", nested)
    loader.discover_modules()
    assert loader.get_module_tools(), "nested scan emptied the pack-tool registry"


def test_action_cache_is_scoped():
    with dispatch_scope("eng:A"):
        ux_tools.cache_record("http_request", {"url": "u"}, "A-only result")
        assert ux_tools.cache_check("http_request", {"url": "u"})
    with dispatch_scope("eng:B"):
        assert ux_tools.cache_check("http_request", {"url": "u"}) is None


def test_repeat_guard_is_scoped():
    with dispatch_scope("eng:A"):
        for _ in range(dispatch._REPEAT_LIMIT):
            dispatch._repeat_guard_record("http_request", {"url": "u"}, "Error: nope")
        assert dispatch._repeat_guard_check("http_request", {"url": "u"})
    with dispatch_scope("eng:B"):
        assert dispatch._repeat_guard_check("http_request", {"url": "u"}) is None


def test_fetched_auth_pages_are_scoped(monkeypatch):
    import suijin.modules.ops.lib.authorizations as auth

    calls = {"n": 0}

    def fake_fetch(target, url):
        calls["n"] += 1
        return "authorization page text"

    monkeypatch.setattr(auth, "fetch_page", fake_fetch)
    with dispatch_scope("eng:A"):
        assert "authorization" in dispatch._fetch_auth_page("example.com", "")
        assert "ALREADY FETCHED" in dispatch._fetch_auth_page("example.com", "")
        dispatch.reset_fetched_auth_pages()
        assert "authorization" in dispatch._fetch_auth_page("example.com", "")
    with dispatch_scope("eng:B"):
        assert "authorization" in dispatch._fetch_auth_page("example.com", "")
    assert calls["n"] == 3


def test_route_table_is_cached_per_config(monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    dispatch.reset_route_cache()
    first = dispatch._routes_for({})
    assert dispatch._routes_for({}) is first
    other = dispatch._routes_for({"mode_hitl": "on"})
    assert other is not first
    assert dispatch._routes_for({"mode_hitl": "on"}) is other
    dispatch.reset_route_cache()


def test_chat_title_is_sanitized():
    from suijin.server.web.console_api import _clean_chat_title

    assert _clean_chat_title("  Acme\n\nrecon  ") == "Acme recon"
    assert _clean_chat_title("https://acme.example/login") == ""
    assert _clean_chat_title("\x00\x07") == ""
    assert len(_clean_chat_title("x" * 200)) == 60


def test_worker_retries_transient_provider_errors(monkeypatch):
    from suijin.server.swarm import worker_loop

    # the cadence waits are patched (the BANDS are pinned in test_provider_retry.py);
    # this pins the DECISION: a transient error retries
    monkeypatch.setattr(worker_loop.time, "sleep", lambda s: None)
    attempts = {"n": 0}

    def flaky(messages, cfg, on_delta=None):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise RuntimeError("503 service unavailable")
        return "{}"

    assert worker_loop._generate_with_retry(flaky, [], {}, None) == "{}"
    assert attempts["n"] == 3


def test_worker_does_not_retry_permanent_errors(monkeypatch):
    from suijin.server.swarm import worker_loop

    monkeypatch.setattr(worker_loop.time, "sleep", lambda s: None)
    attempts = {"n": 0}

    def bad(messages, cfg, on_delta=None):
        attempts["n"] += 1
        raise ValueError("invalid api key")

    with pytest.raises(ValueError):
        worker_loop._generate_with_retry(bad, [], {}, None)
    assert attempts["n"] == 1


def test_stop_poll_is_cached(tmp_path, monkeypatch):
    import sqlite3

    from suijin.server.swarm import worker_loop

    db = tmp_path / "swarm.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE agents(id text, status text)")
    con.execute("INSERT INTO agents VALUES ('a1', 'running')")
    con.commit()
    con.close()
    monkeypatch.setattr("suijin.server.swarm.coordinator.swarm_db_path", lambda: db)
    worker_loop._STOP_CACHE.clear()

    assert worker_loop._stopped_by_operator("a1") is False
    con = sqlite3.connect(db)
    con.execute("UPDATE agents SET status = 'stopped'")
    con.commit()
    con.close()
    assert worker_loop._stopped_by_operator("a1") is False, "cache must hold within TTL"
    worker_loop._STOP_CACHE.clear()
    assert worker_loop._stopped_by_operator("a1") is True
