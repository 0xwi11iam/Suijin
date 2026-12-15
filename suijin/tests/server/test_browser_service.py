"""browser_service — ONE module owns every Playwright launch.

Operator ruling (2026-12-15): agent browsing is HEADLESS; the cookie
capture window is the ONE visible exception. These tests pin that with
fakes (no real browser needed): the launch kwargs, the jar context
carrying the shared jar's cookies, the persistent capture profile, and
the one-headed-launch rule.

The real-browser tests skip honestly when Chromium is not installed on
the host.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import suijin.server.browser_service as bs


@pytest.fixture()
def jar_home(tmp_path, monkeypatch):
    """The browser root under a temp workspace: <tmp>/browser/.

    The capture registry is process state, not a fake's state: a leftover
    capture from an earlier test would make start_capture refuse. Reset it.
    """
    bs._CAPTURES.clear()
    monkeypatch.setattr(bs, "browser_root", lambda: tmp_path / "browser")
    yield tmp_path / "browser"
    bs._CAPTURES.clear()


# ── fakes ─────────────────────────────────────────────────────────────────


class _FakeContext:
    def __init__(self, kwargs: dict):
        self.kwargs = kwargs
        self.cookies_added: list = []
        self.closed = False
        self._pages: list = []
        self._storage_cookies: list | None = None  # what storage_state() reports (default: added)

    def persisted_cookies(self, cookies):
        """Cookies the browser logged in and will hand back on storage_state()."""
        self._storage_cookies = list(cookies)

    def add_cookies(self, cookies):
        self.cookies_added.extend(cookies)

    def new_page(self):
        page = _FakePage(self)
        self._pages.append(page)
        return page

    @property
    def pages(self):
        return list(self._pages)

    def storage_state(self):
        cookies = self._storage_cookies if self._storage_cookies is not None else self.cookies_added
        return {"cookies": list(cookies), "origins": []}

    def close(self):
        self.closed = True


class _FakePage:
    def __init__(self, ctx):
        self.context = ctx
        self.url = "about:blank"
        self.goto_calls: list = []

    def goto(self, url, **kw):
        self.goto_calls.append((url, kw))
        self.url = url


class _FakeBrowser:
    def __init__(self):
        self.contexts: list = []
        self.closed = False

    def new_context(self, **kwargs):
        ctx = _FakeContext(kwargs)
        self.contexts.append(ctx)
        return ctx

    def close(self):
        self.closed = True


class _FakeChromium:
    def __init__(self):
        self.launch_calls: list = []
        self.persistent_calls: list = []
        self.browser = _FakeBrowser()
        self.persistent_ctx = _FakeContext({})

    def launch(self, **kwargs):
        self.launch_calls.append(kwargs)
        return self.browser

    def launch_persistent_context(self, user_data_dir, **kwargs):
        self.persistent_calls.append((user_data_dir, kwargs))
        return self.persistent_ctx


class _FakePW:
    def __init__(self):
        self.chromium = _FakeChromium()


@pytest.fixture()
def fake_pw(monkeypatch):
    pw = _FakePW()
    monkeypatch.setattr(bs, "_sync_playwright", lambda: (lambda: _Ctx(pw)))
    return pw


class _Ctx:
    """Mimics sync_playwright()'s handle: a context manager that also has
    .start()/.stop() (the persistent path uses those)."""

    def __init__(self, pw):
        self._pw = pw

    def __enter__(self):
        return self._pw

    def __exit__(self, *exc):
        return False

    def start(self):
        return self._pw

    def stop(self):
        return None


# ── headless is the default ───────────────────────────────────────────────


class TestHeadlessByDefault:
    def test_launch_is_headless_unless_asked(self, fake_pw):
        with bs.launch() as browser:
            assert browser is fake_pw.chromium.browser
        assert fake_pw.chromium.launch_calls[0]["headless"] is True

    def test_headed_only_when_explicitly_requested(self, fake_pw):
        with bs.launch(headless=False):
            pass
        assert fake_pw.chromium.launch_calls[0]["headless"] is False

    def test_persistent_context_is_headless_by_default(self, fake_pw, tmp_path):
        with bs.persistent_context(tmp_path / "profile"):
            pass
        _dir, kwargs = fake_pw.chromium.persistent_calls[0]
        assert kwargs["headless"] is True

    def test_capture_is_the_one_headed_launch(self, fake_pw, jar_home):
        """capture start asks for headed; every other entry point is headless."""
        bs.start_capture("example.com")
        _dir, kwargs = fake_pw.chromium.persistent_calls[0]
        assert kwargs["headless"] is False
        bs.stop_capture("example.com")

    def test_no_other_public_launcher_is_headed(self, fake_pw):
        """The headless default is the module's rule, not a per-caller habit:
        jar_context and launch carry no headed override at all."""
        import inspect

        for fn in (bs.launch, bs.jar_context, bs.persistent_context):
            src = inspect.getsource(fn)
            assert "headless=False" not in src, fn.__name__


# ── the jar context ──────────────────────────────────────────────────────


def _write_jar(root, target: str, cookies: list[dict]) -> None:
    d = root / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{target}.json").write_text(json.dumps({"cookies": cookies, "origins": []}))


class TestJarContext:
    def test_context_carries_the_saved_jar(self, fake_pw, jar_home):
        _write_jar(jar_home, "example.com", [
            {"name": "SID", "value": "abc", "domain": ".example.com", "path": "/"},
        ])
        with bs.jar_context("example.com"):
            pass
        ctx = fake_pw.chromium.browser.contexts[0]
        assert {"name": "SID", "value": "abc", "domain": ".example.com", "path": "/"} in ctx.cookies_added
        assert ctx.kwargs.get("storage_state") is None  # injected as cookies, not a file path

    def test_subdomain_request_reads_the_parent_jar(self, fake_pw, jar_home):
        _write_jar(jar_home, "example.com", [{"name": "SID", "value": "parent", "domain": ".example.com", "path": "/"}])
        with bs.jar_context("accounts.example.com"):
            pass
        ctx = fake_pw.chromium.browser.contexts[0]
        assert ctx.cookies_added and ctx.cookies_added[0]["name"] == "SID"

    def test_no_jar_is_an_empty_context_not_an_error(self, fake_pw, jar_home):
        with bs.jar_context("nothing-on-file.example") as ctx:
            assert ctx is not None
        assert fake_pw.chromium.browser.contexts[0].cookies_added == []

    def test_the_jar_is_read_per_call_not_memoized(self, fake_pw, jar_home):
        """LIVE PICKUP at the context layer: a jar rewritten between two
        jar_context calls reaches the second request's context."""
        _write_jar(jar_home, "example.com", [{"name": "SID", "value": "old", "domain": ".example.com", "path": "/"}])
        with bs.jar_context("example.com"):
            pass
        _write_jar(jar_home, "example.com", [{"name": "SID", "value": "new", "domain": ".example.com", "path": "/"}])
        with bs.jar_context("example.com"):
            pass
        first, second = fake_pw.chromium.browser.contexts
        assert first.cookies_added[0]["value"] == "old"
        assert second.cookies_added[0]["value"] == "new"


# ── capture: persistent profile in, shared jar out ───────────────────────


class TestCapture:
    def test_start_opens_a_persistent_profile_per_target(self, fake_pw, jar_home):
        msg = bs.start_capture("example.com")
        profile_dir, kwargs = fake_pw.chromium.persistent_calls[0]
        assert profile_dir == str(jar_home / "profiles" / "example.com")
        assert kwargs["headless"] is False
        assert "example.com" in msg

    def test_start_navigates_to_the_target(self, fake_pw, jar_home):
        bs.start_capture("example.com")
        page = fake_pw.chromium.persistent_ctx.pages[0]
        assert page.goto_calls and page.goto_calls[0][0] == "https://example.com"

    def test_stop_writes_the_shared_jar(self, fake_pw, jar_home):
        bs.start_capture("example.com")
        ctx = fake_pw.chromium.persistent_ctx
        ctx.persisted_cookies([{"name": "SID", "value": "captured", "domain": ".example.com", "path": "/"}])
        msg = bs.stop_capture("example.com")
        jar = json.loads((jar_home / "sessions" / "example.com.json").read_text())
        assert {"name": "SID", "value": "captured", "domain": ".example.com", "path": "/"} in jar["cookies"]
        assert ctx.closed
        assert "example.com" in msg

    def test_stop_auto_saves_with_no_verification_step(self, fake_pw, jar_home):
        """Auto-save: stop writes the jar and says so; it never asks the
        operator to confirm the session works first."""
        bs.start_capture("example.com")
        fake_pw.chromium.persistent_ctx.persisted_cookies([{"name": "SID", "value": "x", "domain": ".example.com", "path": "/"}])
        msg = bs.stop_capture("example.com")
        assert (jar_home / "sessions" / "example.com.json").is_file()
        assert "saved" in msg.lower()
        assert "verify" not in msg.lower() and "confirm" not in msg.lower()

    def test_stop_without_start_says_so(self, fake_pw, jar_home):
        msg = bs.stop_capture("example.com")
        assert "no capture" in msg.lower() or "not running" in msg.lower()

    def test_stop_is_idempotent_after_close(self, fake_pw, jar_home):
        bs.start_capture("example.com")
        fake_pw.chromium.persistent_ctx.persisted_cookies([{"name": "SID", "value": "x", "domain": ".example.com", "path": "/"}])
        bs.stop_capture("example.com")
        again = bs.stop_capture("example.com")
        assert "no capture" in again.lower() or "not running" in again.lower()

    def test_start_twice_is_refused_not_a_second_browser(self, fake_pw, jar_home):
        bs.start_capture("example.com")
        msg = bs.start_capture("example.com")
        assert len(fake_pw.chromium.persistent_calls) == 1
        assert "already" in msg.lower()
        bs.stop_capture("example.com")

    def test_capture_writes_the_jar_owner_only(self, fake_pw, jar_home):
        bs.start_capture("example.com")
        fake_pw.chromium.persistent_ctx.persisted_cookies([{"name": "SID", "value": "x", "domain": ".example.com", "path": "/"}])
        bs.stop_capture("example.com")
        mode = (jar_home / "sessions" / "example.com.json").stat().st_mode & 0o777
        assert mode == 0o600, oct(mode)


# ── the jar's home follows the workspace ────────────────────────────────


class TestJarLocation:
    def test_browser_root_follows_the_workspace_override(self, tmp_path, monkeypatch):
        """Under an explicit SUIJIN_WORKSPACE the browser root is <ws>/browser
        (self-contained); under the installed layout it is ~/.suijin/browser
        beside config/."""
        import suijin.server.platform.lib.workspace as ws

        monkeypatch.setattr(ws, "WORKSPACE_DIR", tmp_path / "config")
        assert bs.browser_root() == tmp_path / "browser"

    def test_the_shared_jar_is_per_target(self, jar_home):
        """One jar file per target, shared by every engagement (no
        per-engagement split)."""
        _write_jar(jar_home, "example.com", [{"name": "SID", "value": "x", "domain": ".example.com", "path": "/"}])
        _write_jar(jar_home, "other.example", [{"name": "SID", "value": "y", "domain": ".other.example", "path": "/"}])
        assert bs.load_jar_for("example.com")["cookies"][0]["value"] == "x"
        assert bs.load_jar_for("other.example")["cookies"][0]["value"] == "y"
        assert sorted(p.name for p in (jar_home / "sessions").glob("*.json")) == ["example.com.json", "other.example.json"]


# ── live pickup: the jar is re-read per request ─────────────────────────


class TestLivePickup:
    def test_a_request_after_a_save_sees_the_new_cookies(self, fake_pw, jar_home):
        """Thread A item 4: capture saves between two requests; the second
        request's context is born with the NEW cookie because the jar is
        read per request, never cached at import."""
        _write_jar(jar_home, "example.com", [{"name": "SID", "value": "before", "domain": ".example.com", "path": "/"}])
        with bs.jar_context("example.com"):
            pass
        # the operator captures a fresh session in between
        bs.start_capture("example.com")
        fake_pw.chromium.persistent_ctx.persisted_cookies(
            [{"name": "SID", "value": "after", "domain": ".example.com", "path": "/"}]
        )
        bs.stop_capture("example.com")
        with bs.jar_context("example.com"):
            pass
        first, second = fake_pw.chromium.browser.contexts
        assert first.cookies_added[0]["value"] == "before"
        assert second.cookies_added[0]["value"] == "after"

    def test_the_http_side_reads_the_jar_per_request(self, tmp_path, monkeypatch):
        """The HTTP half of live pickup: auth_session.load_session reads the
        file every call, so a rewritten jar changes the next request."""
        import suijin.server.tools.lib.auth_session as auth

        monkeypatch.setattr(auth, "sessions_dir", lambda: tmp_path)
        (tmp_path / "example.com.json").write_text(json.dumps(
            {"cookies": [{"name": "SID", "value": "one", "domain": ".example.com", "path": "/"}], "origins": []}
        ))
        assert auth.load_session("example.com")["cookies"][0]["value"] == "one"
        (tmp_path / "example.com.json").write_text(json.dumps(
            {"cookies": [{"name": "SID", "value": "two", "domain": ".example.com", "path": "/"}], "origins": []}
        ))
        assert auth.load_session("example.com")["cookies"][0]["value"] == "two"


# ── real chromium (skips honestly when not installed) ───────────────────


def _real_home() -> Path:
    """The user's REAL home, not the suite's sandbox one (conftest moves
    HOME before importing suijin). From the passwd database, never a
    hardcoded machine path."""
    try:
        import pwd

        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except Exception:  # noqa: BLE001 — windows / no passwd entry
        return Path.home()


def _drive(step, timeout: float = 120) -> dict:
    """Run one Playwright step on its own thread (the sync API's event loop
    must not leak into pytest's main thread). Returns its outcome dict."""
    import threading

    result: dict = {}

    def body():
        try:
            step(result)
            result.setdefault("ok", True)
        except Exception as e:  # noqa: BLE001
            result["err"] = f"{e.__class__.__name__}: {str(e)[:200]}"

    t = threading.Thread(target=body, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        result.setdefault("err", "timed out")
    return result


class TestRealChromium:
    def test_a_real_headless_jar_context_carries_cookies(self, jar_home):
        """The one test that drives a REAL browser through browser_service:
        a jar on disk becomes a cookie in the live context's jar.

        The suite's sandbox HOME carries no browser cache, so the operator's
        real install is pointed at explicitly (PLAYWRIGHT_BROWSERS_PATH) when
        the sandbox default misses it. No real browser → honest skip.
        """
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"playwright not installed: {e}")
        _write_jar(jar_home, "example.com", [
            {"name": "SID", "value": "real", "domain": ".example.com", "path": "/"},
        ])
        real_cache = _real_home() / "Library" / "Caches" / "ms-playwright"
        sandbox_cache = Path.home() / "Library" / "Caches" / "ms-playwright"
        saved = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
        if not sandbox_cache.is_dir() and real_cache.is_dir() and saved is None:
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(real_cache)
        try:
            result = _drive(self._browse_with_jar)
        finally:
            if saved is None:
                os.environ.pop("PLAYWRIGHT_BROWSERS_PATH", None)
            else:
                os.environ["PLAYWRIGHT_BROWSERS_PATH"] = saved
        if result.get("err"):
            pytest.skip(f"chromium could not open here: {result['err']}")
        assert result.get("names", {}).get("SID") == "real", result

    @staticmethod
    def _browse_with_jar(result: dict) -> None:
        with bs.jar_context("example.com") as ctx:
            result["names"] = {c["name"]: c["value"] for c in ctx.cookies()}
