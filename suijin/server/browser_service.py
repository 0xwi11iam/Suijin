"""browser_service — ONE module owns every Playwright launch.

Operator ruling (2026-12-15): agent browsing is HEADLESS; the cookie
capture window is the ONE visible exception.

  launch()              a plain headless browser (the general path)
  jar_context(target)   a context born with the shared cookie jar's
                        cookies for the target, so navigation is
                        authenticated without a login
  persistent_context()  a persistent profile (capture keeps cookies,
                        localStorage and IndexedDB across runs)
  start_capture()       the ONE headed launch: opens the target in
                        Playwright's Chromium under
                        browser/profiles/<target>/
  stop_capture()        storage_state() → the shared jar
                        (browser/sessions/<target>.json), auto-saved

The jar is shared by every engagement (one file per target) and is
re-read on every call — a capture saved mid-engagement is picked up by
the agent's NEXT request/browse with no restart.

Every other browser consumer (the mcp_playwright pack, the browser
daemon, the web-session tools) goes through this module, so the
headless rule lives in one place instead of per-caller habits.
"""

from __future__ import annotations

import contextlib
import json
import threading
from pathlib import Path
from urllib.parse import urlparse
from suijin.server.platform.lib.swallow import best_effort


def _workspace_root() -> Path:
    try:
        from suijin.server.platform.lib.workspace import WORKSPACE_DIR

        base = Path(WORKSPACE_DIR)
        return base.parent if base.name == "config" else base
    except Exception:  # loaded outside the suijin process
        return Path.home() / ".suijin"


def browser_root() -> Path:
    """~/.suijin/browser (resolved at call time so tests can redirect it)."""
    return _workspace_root() / "browser"


def jar_path(target: str) -> Path:
    """The shared jar file for a target: browser/sessions/<slug>.json."""
    slug = _slug(target)
    return browser_root() / "sessions" / f"{slug}.json"


def profile_path(target: str) -> Path:
    """The persistent capture profile for a target: browser/profiles/<slug>/."""
    return browser_root() / "profiles" / _slug(target)


def _slug(target: str) -> str:
    host = host_of(target)
    return host or "target"


def host_of(url_or_host: str) -> str:
    """A URL or bare host → lowercase hostname (no port, no scheme)."""
    text = str(url_or_host or "").strip()
    if not text:
        return ""
    host = urlparse(text).hostname if "://" in text else urlparse("//" + text).hostname
    return (host or "").lower().strip(".")


def _jar_candidates(target: str) -> list[str]:
    """Jar names the target may live under, most specific first.

    accounts.example.com reads its own jar, then the registrable
    parent's (.example.com) — auth cookies ride the parent domain.
    IPs and single-label hosts match only themselves.
    """
    host = host_of(target)
    if not host:
        return []
    out = [host]
    labels = host.split(".")
    if len(labels) > 2 and not all(part.isdigit() for part in labels):
        out.append(".".join(labels[-2:]))
    return out


def load_jar_for(target: str) -> dict:
    """The saved storage_state for the target (own jar, else the parent's).
    Read from disk on every call — never memoized (live pickup)."""
    for name in _jar_candidates(target):
        path = browser_root() / "sessions" / f"{name}.json"
        if path.is_file():
            with contextlib.suppress(Exception):
                state = json.loads(path.read_text())
                if isinstance(state, dict) and state.get("cookies"):
                    return state
    return {"cookies": [], "origins": []}


# ── the playwright stack ────────────────────────────────────────────────


def _stealth():
    """Prefer patchright (protocol-level stealth) over stock playwright.
    Capability check: absent → stock playwright. Returns (sync_playwright,
    stack_name)."""
    with contextlib.suppress(Exception):
        from patchright.sync_api import sync_playwright

        return sync_playwright, "patchright"
    from playwright.sync_api import sync_playwright

    return sync_playwright, "playwright"


def _sync_playwright():
    return _stealth()[0]


#: automation signals stripped from every launch (both stacks)
_LAUNCH_ARGS = ["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-setuid-sandbox"]


@contextlib.contextmanager
def launch(headless: bool = True, args: list[str] | None = None):
    """A plain browser, HEADLESS by default. Yields the browser object.

    The caller owns contexts/pages; this closes the browser and the
    playwright handle on exit. The ONE headed caller is capture.
    """
    sync_playwright = _sync_playwright()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=headless, args=list(args or _LAUNCH_ARGS))
        try:
            yield browser
        finally:
            with contextlib.suppress(Exception):
                browser.close()


@contextlib.contextmanager
def jar_context(target: str, headless: bool = True, viewport: dict | None = None):
    """A browser context born with the shared jar's cookies for target.

    This is what makes navigation authenticated without a login: the jar
    is read from disk per call, so a capture saved a moment ago is in the
    NEXT context. Yields the context.
    """
    state = load_jar_for(target)
    with launch(headless=headless) as browser:
        kwargs: dict = {
            "locale": "en-US",
            "viewport": viewport or {"width": 1280, "height": 800},
            "ignore_https_errors": True,
        }
        with contextlib.suppress(Exception):
            from suijin.server.platform.lib.stealth import browser_identity

            kwargs["user_agent"] = browser_identity().get("User-Agent", "Mozilla/5.0")
        ctx = browser.new_context(**kwargs)
        try:
            cookies = state.get("cookies") or []
            if cookies:
                ctx.add_cookies(cookies)
            yield ctx
        finally:
            with contextlib.suppress(Exception):
                ctx.close()


def open_persistent(profile_dir, headless: bool = True, channel: str = "") -> tuple:
    """Open a persistent-profile context (cookies, localStorage, IndexedDB
    survive between runs). Returns (playwright_handle, context) — the
    caller owns closing both (persistent_context wraps this; capture keeps
    it open across calls).

    ``channel`` selects a real Chrome install when present ('chrome');
    empty = Playwright's bundled Chromium (the capture engine).
    """
    sync_playwright = _sync_playwright()
    profile = Path(profile_dir)
    profile.mkdir(parents=True, exist_ok=True)
    kwargs: dict = {
        "headless": headless,
        "locale": "en-US",
        "args": list(_LAUNCH_ARGS),
        "ignore_default_args": ["--enable-automation"],
        "viewport": {"width": 1280, "height": 800},
    }
    if channel:
        kwargs["channel"] = channel
    pw = sync_playwright().start()
    try:
        ctx = pw.chromium.launch_persistent_context(str(profile), **kwargs)
    except Exception:
        with best_effort('browser_service.py:203 pw.stop()'):
            pw.stop()
        raise
    return pw, ctx


@contextlib.contextmanager
def persistent_context(profile_dir, headless: bool = True, channel: str = ""):
    """A persistent-profile context as a context manager. Yields the context."""
    pw, ctx = open_persistent(profile_dir, headless=headless, channel=channel)
    try:
        yield ctx
    finally:
        with contextlib.suppress(Exception):
            ctx.close()
        with best_effort('browser_service.py:218 pw.stop()'):
            pw.stop()


# ── capture: the one headed launch, persistent, auto-saving ─────────────

_CAPTURES: dict[str, dict] = {}  # target -> {ctx, pw, stack}
_CAPTURE_LOCK = threading.Lock()


def capture_running(target: str) -> bool:
    with _CAPTURE_LOCK:
        return _slug(target) in _CAPTURES


def start_capture(target: str, start_url: str = "") -> str:
    """Open the target in the ONE visible browser: a persistent Chromium
    profile under browser/profiles/<target>/. Returns the operator-facing
    message (never raises for the ordinary no-display case)."""
    key = _slug(target)
    with _CAPTURE_LOCK:
        if key in _CAPTURES:
            return f"capture already running for {key} — finish it with: capture stop {key}"
    host = host_of(target)
    if not host:
        return "Error: capture needs a target (a host or URL)."
    profile = profile_path(host)
    try:
        pw, ctx = open_persistent(profile, headless=False)
    except Exception as e:  # noqa: BLE001 — the no-display case is ordinary
        msg = str(e)
        if any(part in msg.lower() for part in ("display", "headed", "headless", "x server")):
            return (
                "cannot open the capture window on this host (no display) — "
                "use paste mode instead: suijin auth <target> --paste"
            )
        return f"capture could not start ({e.__class__.__name__}: {msg[:160]})"
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    with contextlib.suppress(Exception):
        page.goto(start_url or f"https://{host}", timeout=20000)
    # one visible page even when the profile opened without one: the
    # capture window IS the operator's login surface
    if not ctx.pages:
        ctx.new_page()
    with _CAPTURE_LOCK:
        _CAPTURES[key] = {"ctx": ctx, "pw": pw, "profile": profile}
    return (
        f"capture open for {host} (profile: {profile})\n"
        f"  log in in the window; stop with: capture stop {host} "
        f"(the jar saves to {jar_path(host)} on stop)"
    )


def stop_capture(target: str) -> str:
    """Close the capture window and AUTO-SAVE its storage_state into the
    shared jar. No verification step: an expired session simply does not
    work, and the operator can re-capture."""
    key = _slug(target)
    host = host_of(target) or key
    with _CAPTURE_LOCK:
        running = _CAPTURES.pop(key, None)
    if running is None:
        return f"no capture running for {key} (start one: capture start {key})"
    ctx = running["ctx"]
    state: dict = {"cookies": [], "origins": []}
    with contextlib.suppress(Exception):
        state = ctx.storage_state()
    with contextlib.suppress(Exception):
        ctx.close()
    with best_effort("browser_service.py:287 running['pw'].stop()"):
        running["pw"].stop()
    cookies = state.get("cookies") or []
    if not cookies and not state.get("origins"):
        return f"capture closed for {host} — nothing was captured, the jar is unchanged"
    path = jar_path(host)
    _write_private(path, json.dumps(state, indent=2))
    with contextlib.suppress(Exception):
        from suijin.modules.credential_store.main import creds_add_replace

        header = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
        if header:
            creds_add_replace(service=host, cred_type="cookie", value=header)
    return (
        f"capture saved: {len(cookies)} cookie(s) → {path}\n"
        f"  every engagement reads this jar on its next request (no restart)"
    )


def _write_private(path: Path, data: str) -> None:
    """Atomic, owner-only write: the jar holds live session cookies."""
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(data)
    tmp.chmod(0o600)
    os.replace(tmp, path)
