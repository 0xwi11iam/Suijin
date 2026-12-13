"""ONE error taxonomy: classify_provider_error is the single opinion (rule 4).

Table-driven over the marker strings every layer used to match separately, the
status codes the transport sees, and the decisions the operator set (2026-12-13):
hard errors stop dead, rate limits ride the bounded cadence (5s/10s/30s, stop at
100 — pinned in test_provider_retry.py), UNKNOWN retries 3 times then stops with
the raw error. The classifier CLASSIFIES; it never rewrites a provider response.
"""

from suijin.server.providers.lib import ProviderErrorClass, classify_provider_error


def test_markers_map_to_their_class():
    cases = [
        # BAD_KEY — 401/auth/key markers, stop dead
        ("Error: Invalid Z.ai API Key", ProviderErrorClass.BAD_KEY),
        ("Error: 401 — unauthorized", ProviderErrorClass.BAD_KEY),
        ("Error: invalid_api_key: the key was revoked", ProviderErrorClass.BAD_KEY),
        ("Error: HF API key was disabled on the account", ProviderErrorClass.BAD_KEY),
        # NO_CREDIT — 402/credit/billing, stop dead
        ("Error: 402", ProviderErrorClass.NO_CREDIT),
        ("Error: 402 (Z.ai plan quota exhausted or out of credits)", ProviderErrorClass.NO_CREDIT),
        ("Error: payment required — billing is past due", ProviderErrorClass.NO_CREDIT),
        # FORBIDDEN — 403, stop dead
        ("Error: 403 forbidden for this endpoint", ProviderErrorClass.FORBIDDEN),
        ("Error: permission denied for this key", ProviderErrorClass.FORBIDDEN),
        # UNKNOWN_MODEL — 404/not-found, stop dead
        ("Error: 404 not found: model 'nope' does not exist", ProviderErrorClass.UNKNOWN_MODEL),
        ("Error: unknown model 'glm-99'", ProviderErrorClass.UNKNOWN_MODEL),
        # RATE_LIMITED — bounded cadence
        ("Error: Numes unreachable after 3 attempt(s) — rate-limited (429)", ProviderErrorClass.RATE_LIMITED),
        ("Error: 1302 rate limit exceeded", ProviderErrorClass.RATE_LIMITED),
        ("Error: quota exceeded for this project", ProviderErrorClass.RATE_LIMITED),
        # OVERLOADED — bounded cadence
        ("Error: 503 overloaded, try again", ProviderErrorClass.OVERLOADED),
        # TRANSIENT — bounded cadence
        ("Error: connect timeout — host did not answer in 10s", ProviderErrorClass.TRANSIENT),
        ("Error: DNS failure — the API hostname did not resolve", ProviderErrorClass.TRANSIENT),
        ("Error: 500 internal server error", ProviderErrorClass.TRANSIENT),
        ("Error: 502 bad gateway", ProviderErrorClass.TRANSIENT),
        ("Error: TLS handshake failed", ProviderErrorClass.TRANSIENT),
        ("Error: read timeout — no bytes within the read window", ProviderErrorClass.TRANSIENT),
    ]
    for text, klass in cases:
        assert classify_provider_error(text=text).klass is klass, f"{text!r} → {klass}"


def test_status_codes_classify():
    assert classify_provider_error(status=401).klass is ProviderErrorClass.BAD_KEY
    assert classify_provider_error(status=402).klass is ProviderErrorClass.NO_CREDIT
    assert classify_provider_error(status=403).klass is ProviderErrorClass.FORBIDDEN
    assert classify_provider_error(status=404).klass is ProviderErrorClass.UNKNOWN_MODEL
    assert classify_provider_error(status=429).klass is ProviderErrorClass.RATE_LIMITED
    assert classify_provider_error(status=408).klass is ProviderErrorClass.TRANSIENT
    assert classify_provider_error(status=500).klass is ProviderErrorClass.TRANSIENT
    assert classify_provider_error(status=502).klass is ProviderErrorClass.TRANSIENT
    assert classify_provider_error(status=503).klass is ProviderErrorClass.OVERLOADED


def test_retry_decisions():
    assert not classify_provider_error(text="Error: Invalid Z.ai API Key").retryable
    assert not classify_provider_error(text="Error: 402").retryable
    assert not classify_provider_error(text="Error: 403 forbidden").retryable
    assert not classify_provider_error(text="Error: 404 not found").retryable
    assert classify_provider_error(text="Error: 429 rate limited").retryable
    assert classify_provider_error(text="Error: 503 overloaded").retryable
    assert classify_provider_error(text="Error: connection failed mid-transport").retryable


def test_unknown_is_retryable_bounded_three():
    """Operator 2026-12-13: unmatched errors retry 3 attempts, then stop. The classifier
    only says retryable — the bound lives in the surface loops and is pinned there."""
    verdict = classify_provider_error(text="Error: total nonsense from nowhere")
    assert verdict.klass is ProviderErrorClass.UNKNOWN and verdict.retryable


def test_the_dead_key_field_regression_stops():
    """THE incident: a dead HuggingFace key whose wording matched no transient marker
    retried forever under unknown→retryable-forever. Key wording stops outright."""
    verdict = classify_provider_error(text="Error: HF API key was disabled on the account")
    assert verdict.klass is ProviderErrorClass.BAD_KEY and not verdict.retryable


def test_non_error_text_is_not_an_error():
    assert classify_provider_error(text="hello world") is None
    assert classify_provider_error(text="") is None
    assert classify_provider_error(text=None) is None


def test_an_exception_diagnoses_as_transport():
    verdict = classify_provider_error(exc=TimeoutError("provider timed out"))
    assert verdict.klass is ProviderErrorClass.TRANSIENT and verdict.retryable
