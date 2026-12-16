"""Pytest configuration — shared fixtures and mocks for Suijin tests."""

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

# Ensure project root is on path (3 levels up: tests -> suijin -> repo root)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# ── HERMETIC SANDBOX ───────────────────────────────────────────────────────
# Everything below runs at conftest IMPORT time, which is before pytest
# imports a single test module — and that ordering is load-bearing.
# Path.home() and the workspace/config/env paths are baked into module
# constants the moment suijin is first imported (loader.PACK_ROOTS,
# workspace.WORKSPACE_DIR, config_loader.CONFIG_PATH/ENV_PATH), so the
# redirects have to be in place BEFORE that happens or they do nothing.
#
# Without this the suite ran against the developer's real machine: it
# loaded their installed packs from ~/.suijin/modules, read their
# config.json and .env, and could write into their live workspace. That
# made results depend on the machine, which is how an order-dependent
# flake in the red-team console tests survived for so long.
# The user site-packages path is computed from HOME, and this file moves HOME a
# few lines down. Capturing it first keeps packages installed with --user
# importable in the tests AND in the lab's child processes (audit 2026-12-03:
# the northbridge suite failed 50 times with "No module named 'starlette'").
import site as _site

_REAL_USER_SITE = _site.getusersitepackages()
_REAL_USER_BASE = _site.USER_BASE

_SANDBOX = Path(tempfile.mkdtemp(prefix="suijin-tests-"))
(_SANDBOX / "home").mkdir()
(_SANDBOX / "workspace").mkdir()
(_SANDBOX / "home" / ".suijin" / "modules").mkdir(parents=True)

_SANDBOX_CONFIG = _SANDBOX / "config.json"
# Deliberately minimal and neutral: the operator's real settings (their
# pinned provider, model and caps) must never influence a test result.
_SANDBOX_CONFIG.write_text(json.dumps({"provider": "deepseek"}), encoding="utf-8")
_SANDBOX_ENV = _SANDBOX / "sandbox.env"
_SANDBOX_ENV.write_text("", encoding="utf-8")

os.environ["HOME"] = str(_SANDBOX / "home")
os.environ["USERPROFILE"] = os.environ["HOME"]  # windows Path.home()
os.environ["SUIJIN_WORKSPACE"] = str(_SANDBOX / "workspace")
os.environ["SUIJIN_CONFIG"] = str(_SANDBOX_CONFIG)
os.environ["SUIJIN_ENV"] = str(_SANDBOX_ENV)

# HOME is now the sandbox. Keep the REAL user base visible so a --user install
# survives the redirect: site.py inserts it after the stdlib, where it cannot
# shadow a stdlib module (a raw sys.path prepend did exactly that: the user
# site's asyncio broke the lab's children with a SyntaxError).
os.environ["PYTHONUSERBASE"] = _REAL_USER_BASE

# The empty sandbox .env already means load_env() injects nothing; this is
# belt-and-braces for keys inherited from the developer's own shell. The
# list is derived from the provider registry inside _no_live_keys() below,
# because a hand-kept list is exactly what missed OPENCODE_API_KEY before.
for _leak in ("OPENCODE_API_KEY", "ZAI_API_KEY", "DEEPSEEK_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
    os.environ.pop(_leak, None)

# Don't leave a sandbox behind in the temp dir on every run.
import atexit  # noqa: E402
import shutil  # noqa: E402

atexit.register(lambda: shutil.rmtree(_SANDBOX, ignore_errors=True))

# Stealth pacing off in tests: burst-limiter sleeps are real time; the
# logic itself is unit-tested with an injected clock.
os.environ.setdefault("SUIJIN_STEALTH_PACING", "0")


@pytest.fixture(scope="session", autouse=True)
def _no_live_keys():
    """Strip every provider key the environment happens to carry.

    Runs as a fixture rather than at import so the registry can be
    imported first (the sandbox paths are already set by then, which is
    what makes importing safe). Deriving the list means a newly added
    provider is covered automatically instead of being forgotten.
    """
    import contextlib

    names: set[str] = set()
    with contextlib.suppress(Exception):
        from suijin.modules.providers.lib.registry import PROVIDER_REGISTRY

        for spec in PROVIDER_REGISTRY.values():
            names.update(spec.key_envs)
    for name in names:
        os.environ.pop(name, None)
    yield


@pytest.fixture(scope="session", autouse=True)
def _runtime_once():
    """The test suite is an entry point: initialize the runtime explicitly
    (Phase 0 contract — importing platform runtime no longer discovers module
    packs / migrates the workspace as an import side effect)."""
    from suijin.modules.platform.lib.runtime import init_runtime

    init_runtime()


@pytest.fixture(autouse=True)
def reset_module_singletons():
    """Module singletons pinned by one test must not leak into the next:
    engagement pins redirected later files' workspace writes, and jobs
    spawned by one file sat in job_registry when the next file counted
    them. Reset the engagement pin and drain the job registry BEFORE and
    AFTER every test.

    (NOTE: this does NOT fix the separate import-threshold flake —
    TestH2JobSemantics failing with ImportError after ~110 tests from a
    7-file combination; that one is cumulative runtime state, see the
    bugs ledger 2026-10-27.)"""
    import contextlib

    def _reset():
        with contextlib.suppress(Exception):
            from suijin.modules.platform.lib import workspace as ws

            ws._reset_engagement()
        with contextlib.suppress(Exception):
            from suijin.modules.tools.lib import job_registry as jr

            jr.cancel_all(reason="test hygiene")
            jr._jobs.clear()
        with contextlib.suppress(Exception):
            from suijin.server.tools.lib import terminal as term

            # a `cd` through execute_terminal survives between calls by
            # design; in tests it must not leak into the next test's cwd
            term._reset_cwd()

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def reset_cost_tracking():
    """Reset provider cost tracking before each test."""
    try:
        from suijin.modules.providers.lib import reset_usage

        reset_usage()
    except ImportError:
        pass


@pytest.fixture
def mock_provider(monkeypatch):
    """Mock the LLM provider to avoid real API calls."""

    def mock_generate(messages, config=None, **kwargs):
        return '{"verdict":"FLAGGED","score":8,"action":"DECEIVE","reasoning":"Test response"}'

    monkeypatch.setattr("suijin.modules.providers.lib.generate", mock_generate)
    return mock_generate


@pytest.fixture
def sample_http_request():
    """Sample request dict matching the traffic log format."""
    return {
        "method": "POST",
        "path": "/auth/login",
        "ip": "127.0.0.1",
        "body": '{"username":"admin\' OR \'1\'=\'1","password":"x"}',
        "user_agent": "curl/8.7.1",
        "query": {},
        "headers": {"Content-Type": "application/json"},
    }


# ── NOTHING UNBOUNDED (operator 2026-12-16) ─────────────────────────────────
# The suite was seen at 15-19 GB RSS. Two guards: clear the long-lived
# module-level caches between tests, and kill the run loudly when it crosses a
# ceiling instead of letting it take the machine down.
_SUITE_RSS_CEILING_MB = int(os.environ.get("SUIJIN_TEST_RSS_CEILING_MB", "3000"))


def _calibrate_rss_divisor() -> float:
    """ru_maxrss units differ across platforms and Python builds (KB on Linux,
    bytes on some macOS builds). Calibrate ONCE at import - before any test can
    monkeypatch subprocess - by comparing it with ps's KB reading of ourselves."""
    try:
        import resource
        import subprocess

        ru = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        ps_kb = float(subprocess.run(
            ["ps", "-o", "rss=", "-p", str(os.getpid())],
            capture_output=True, text=True, timeout=3, check=False,
        ).stdout.strip() or 0)
        if ru > 0 and ps_kb > 0:
            return 1048576.0 if ru / ps_kb > 32 else 1024.0   # bytes vs KB, to MB
    except Exception:  # noqa: BLE001
        pass
    return 1024.0


_RSS_DIVISOR = _calibrate_rss_divisor()


def _suite_rss_mb() -> float:
    """This process's PEAK resident memory in MB, from getrusage (native, and
    immune to a test's monkeypatching); units calibrated at import."""
    try:
        import resource

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / _RSS_DIVISOR
    except Exception:  # noqa: BLE001 - a failed sample never fails the suite
        return 0.0


def pytest_runtest_teardown(item, nextitem):
    """Between tests: drop what a test left behind in the long-lived stores."""
    try:
        from suijin.server.web import console_api

        for name in ("_messages_cache", "_chat_queue", "_chat_streamed"):
            value = getattr(console_api, name, None)
            if isinstance(value, dict):
                value.clear()
    except Exception:  # noqa: BLE001 - console_api may not be imported yet
        pass
    rss = _suite_rss_mb()
    if rss > _SUITE_RSS_CEILING_MB:
        pytest.exit(
            f"test suite RSS {rss:.0f} MB over the {_SUITE_RSS_CEILING_MB} MB ceiling "
            f"after {item.nodeid} - a leak, not a slow test (raise SUIJIN_TEST_RSS_CEILING_MB to override)",
            returncode=1,
        )
