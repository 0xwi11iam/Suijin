"""Pre-call gate: MISSING_KEY stops before any HTTP (PROVIDER-ERROR-PLAN §4).

The operator learns the key is missing at once, with the actionable message —
never as a provider error discovered mid-call, and never after burning retries.
Wording per provider matches what the branches say, so only the timing changes.
"""

import pytest

from suijin.server.providers import lib as providers
from suijin.server.providers.lib.registry import PROVIDER_REGISTRY

MSG = [
    {"role": "user", "content": "hi"},
]


@pytest.fixture()
def no_keys(monkeypatch):
    """Every key lookup comes up empty, wherever it looks (env + .env file)."""
    monkeypatch.setattr(providers, "env_key", lambda name: "")


@pytest.fixture()
def no_http(monkeypatch):
    posted = []

    class _Resp:
        status_code = 401
        text = "denied"

    monkeypatch.setattr(providers._HTTP, "post", lambda *a, **k: posted.append(1) or _Resp())
    monkeypatch.setattr(providers, "_stream_chat", lambda *a, **k: posted.append(1))
    return posted


def test_amd_missing_key_stops_before_any_http(no_keys, no_http):
    """AMD's branch had NO key check — a missing key rode the wire as Bearer None and
    came back as a provider 401. The gate catches it before the call."""
    monkey_del = pytest.MonkeyPatch()
    try:
        monkey_del.delenv("AMD_API_KEY", raising=False)
        result = providers.generate(MSG, {"provider": "amd"}, retries=2)
        assert result == "Error: AMD API key not set. Use Settings to add your key, or export AMD_API_KEY."
        assert no_http == [], "the gate must stop before any HTTP"
    finally:
        monkey_del.undo()


def test_a_registry_provider_missing_key_gates_with_its_own_wording(no_keys, no_http):
    """Registry providers gate through their spec: same wording _compat_call used,
    zero calls. The row is picked dynamically so the test survives registry edits."""
    key = next(k for k, s in PROVIDER_REGISTRY.items() if s.requires_key and s.key_envs)
    spec = PROVIDER_REGISTRY[key]
    result = providers.generate(MSG, {"provider": key}, retries=2)
    expected = f"Error: {spec.label} API key not set. Add {' or '.join(spec.key_envs)} to .env (suijin env) or Settings."
    assert result == expected
    assert no_http == []


def test_keyless_providers_pass_the_gate():
    """No false positives: local and keyless providers need no key."""
    assert providers.ensure_provider_ready("custom") is None
    assert providers.ensure_provider_ready("ollama") is None


def test_a_present_key_passes_the_gate(monkeypatch):
    # the REAL env is set: the gate AND the branch's own check both see the key
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k-test")
    monkeypatch.setattr(providers, "_stream_chat", lambda *a, **k: (200, "gate ok", "", {"prompt_tokens": 1, "completion_tokens": 1}, ""))
    result = providers.generate(MSG, {"provider": "deepseek", "deepseek_model": "deepseek-v4-flash"}, retries=1)
    assert result == "gate ok"
