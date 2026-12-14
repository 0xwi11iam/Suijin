"""Pasted URLs as attachments — the backend fetches, the browser is never trusted.

A pasted text/uri-list entry arrives as ``{kind: "url", value: "<http(s) URL>"}``.
The server GETs it itself: scheme check, host refused when it points anywhere
private (loopback, RFC1918, link-local, cloud metadata, localhost family) BEFORE
connecting, redirects re-gated per hop and capped, body capped, content-type
allowlisted (the same raster families the composer's kinds carry, plus text/*),
and a successful fetch converts into the image or text attachment the rest of
the pipeline already understands. Every fetch is mocked here — no live network.
"""

from __future__ import annotations

import base64
import socket as socket_module

import pytest

from suijin.server.web import chat_operator as chat


class _FakeResponse:
    def __init__(self, status=200, headers=None, chunks=(), peer=None):
        self.status_code = status
        self.headers = headers or {}
        self._chunks = list(chunks)
        self.closed = False
        if peer is not None:
            # the shape the post-connect peer check reads (urllib3's raw socket)
            self.raw = type("Raw", (), {"socket": type("Sock", (), {"getpeername": (lambda s: (peer, 0))})()})()

    def iter_content(self, chunk_size=65536):
        return iter(self._chunks)

    def close(self):
        self.closed = True


class _FakeSession:
    """A requests.Session stand-in: answers exactly the URLs it was given."""

    def __init__(self, responses):
        self.responses = dict(responses)
        self.calls: list[dict] = []

    def get(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        response = self.responses.get(url)
        if response is None:
            raise ConnectionError(f"no fake answer for {url}")
        return response


def _session(monkeypatch, responses) -> _FakeSession:
    session = _FakeSession(responses)
    monkeypatch.setattr(chat, "_URL_FETCH_SESSION", session)
    return session


def _dns(monkeypatch, mapping):
    """Resolve only what the mapping names; everything else is NXDOMAIN.
    The 5-tuple shape is what a real getaddrinfo answer carries."""

    def fake_getaddrinfo(host, port, *args, **kwargs):
        host = str(host).strip().lower().rstrip(".")
        if host not in mapping:
            raise socket_module.gaierror(socket_module.EAI_NONAME, "Name or service not known")
        return [(socket_module.AF_INET, socket_module.SOCK_STREAM, 6, "", (mapping[host], port or 0))]

    monkeypatch.setattr(socket_module, "getaddrinfo", fake_getaddrinfo)


def _refused(batch, needle):
    with pytest.raises(chat.AttachmentError) as refused:
        chat.validate_attachments([{"kind": "url", "value": batch}])
    assert needle in str(refused.value)


# ── accepted and converted ──────────────────────────────────────────────────────────────────


def test_a_pasted_image_url_is_fetched_and_rides_as_an_image_attachment(monkeypatch):
    _dns(monkeypatch, {"cdn.example.com": "93.184.216.34"})
    body = b"\x89PNG\r\n\x1a\n" + bytes(range(16))
    _session(monkeypatch, {
        "https://cdn.example.com/pic.png": _FakeResponse(
            headers={"Content-Type": "image/png"}, chunks=[body]
        )
    })
    clean = chat.validate_attachments([{"kind": "url", "value": "https://cdn.example.com/pic.png"}])
    assert clean == [{
        "kind": "image",
        "mediaType": "image/png",
        "data": base64.b64encode(body).decode("ascii"),
        "name": "pic.png",  # the URL's own basename when the client names nothing
    }]


def test_a_pasted_text_url_is_fetched_and_rides_as_a_text_attachment(monkeypatch):
    _dns(monkeypatch, {"example.com": "93.184.216.34"})
    _session(monkeypatch, {
        "https://example.com/notes.md": _FakeResponse(
            headers={"Content-Type": "text/plain; charset=utf-8"}, chunks=[b"caf\xc3\xa9 = 1\n"]
        )
    })
    clean = chat.validate_attachments([{"kind": "url", "value": "https://example.com/notes.md", "name": "notes"}])
    assert clean == [{"kind": "text", "value": "café = 1\n", "name": "notes"}]  # client name wins


def test_a_pasted_text_url_honors_a_non_utf8_charset(monkeypatch):
    _dns(monkeypatch, {"example.com": "93.184.216.34"})
    _session(monkeypatch, {
        "https://example.com/legacy.txt": _FakeResponse(
            headers={"Content-Type": "text/plain; charset=iso-8859-1"}, chunks=[b"caf\xe9"]
        )
    })
    clean = chat.validate_attachments([{"kind": "url", "value": "https://example.com/legacy.txt"}])
    assert clean[0]["value"] == "café"


# ── the scheme gate ─────────────────────────────────────────────────────────────────────────


def test_a_non_http_scheme_is_refused_before_any_fetch(monkeypatch):
    session = _session(monkeypatch, {})
    _refused("file:///etc/passwd", "http(s)")
    _refused("ftp://example.com/pub/x.txt", "http(s)")
    assert session.calls == []  # nothing connected


def test_a_url_with_no_host_is_refused(monkeypatch):
    _session(monkeypatch, {})
    _refused("https:///path/only", "no host")


# ── the SSRF classes ────────────────────────────────────────────────────────────────────────


def test_localhost_is_refused_before_connecting(monkeypatch):
    session = _session(monkeypatch, {})
    _refused("http://localhost:8790/api", "localhost")
    _refused("http://127.0.0.1:8790/api", "loopback")
    assert session.calls == []


def test_rfc1918_hosts_are_refused_before_connecting(monkeypatch):
    session = _session(monkeypatch, {})
    _refused("http://10.1.2.3/admin", "private (RFC1918)")
    _refused("http://192.168.1.1/", "private (RFC1918)")
    _refused("http://172.16.0.9/", "private (RFC1918)")
    assert session.calls == []


def test_a_hostname_resolving_private_is_refused(monkeypatch):
    _dns(monkeypatch, {"intranet.example.com": "10.9.9.9"})
    session = _session(monkeypatch, {})
    _refused("http://intranet.example.com/wiki", "private (RFC1918)")
    assert session.calls == []


def test_link_local_and_cloud_metadata_are_refused(monkeypatch):
    session = _session(monkeypatch, {})
    _refused("http://169.254.169.254/latest/meta-data/", "cloud metadata")
    _refused("http://[fd00:ec2::254]/latest/meta-data/", "cloud metadata")
    assert session.calls == []


def test_a_metadata_hostname_is_refused_even_when_dns_lies_public(monkeypatch):
    # the name itself is refused — DNS is not trusted to keep metadata internal
    _dns(monkeypatch, {"metadata.google.internal": "93.184.216.34"})
    session = _session(monkeypatch, {})
    _refused(
        "http://metadata.google.internal/computeMetadata/v1/project/",
        "metadata.google.internal",
    )
    assert session.calls == []


def test_an_unresolvable_host_is_refused(monkeypatch):
    _dns(monkeypatch, {})  # nothing resolves
    _session(monkeypatch, {})
    _refused("https://no-such-host.example.com/x", "unresolvable")


# ── redirects ───────────────────────────────────────────────────────────────────────────────


def test_a_redirect_may_not_escape_into_a_private_network(monkeypatch):
    _dns(monkeypatch, {"public.example.com": "93.184.216.34"})
    session = _session(monkeypatch, {
        "https://public.example.com/asset": _FakeResponse(
            status=302, headers={"Location": "http://10.255.255.9/secret"}
        )
    })
    _refused("https://public.example.com/asset", "private (RFC1918)")
    assert [c["url"] for c in session.calls] == ["https://public.example.com/asset"]  # the private hop never connected


def test_a_pasted_url_follows_at_most_three_redirects(monkeypatch):
    _dns(monkeypatch, {"s.example.com": "93.184.216.34", "t.example.com": "93.184.216.35"})
    def hop(_n, nxt):
        return _FakeResponse(status=302, headers={"Location": nxt})
    session = _session(monkeypatch, {
        "https://s.example.com/a": hop(1, "https://s.example.com/b"),
        "https://s.example.com/b": hop(2, "https://t.example.com/c"),
        "https://t.example.com/c": hop(3, "https://t.example.com/d"),
        "https://t.example.com/d": hop(4, "https://t.example.com/e"),
    })
    _refused("https://s.example.com/a", "redirected more than 3 times")
    # the original + exactly three redirect hops were fetched; the fourth redirect
    # was refused on sight — nothing ever touched its target
    assert [c["url"] for c in session.calls] == [
        "https://s.example.com/a",
        "https://s.example.com/b",
        "https://t.example.com/c",
        "https://t.example.com/d",
    ]


# ── the response gates ──────────────────────────────────────────────────────────────────────


def test_a_body_over_the_fetch_cap_is_refused(monkeypatch):
    _dns(monkeypatch, {"example.com": "93.184.216.34"})
    big = bytes(151_000)
    _session(monkeypatch, {
        "https://example.com/big.png": _FakeResponse(
            headers={"Content-Type": "image/png"}, chunks=[big[:100_000], big[100_000:]]
        )
    })
    _refused("https://example.com/big.png", "fetch cap")


def test_a_disallowed_content_type_is_refused(monkeypatch):
    _dns(monkeypatch, {"example.com": "93.184.216.34"})
    _session(monkeypatch, {
        "https://example.com/api": _FakeResponse(headers={"Content-Type": "application/json"}, chunks=[b"{}"]),
        "https://example.com/vector.svg": _FakeResponse(
            headers={"Content-Type": "image/svg+xml"}, chunks=[b"<svg/>"]
        ),
    })
    _refused("https://example.com/api", "application/json")
    _refused("https://example.com/vector.svg", "image/svg+xml")


def test_an_http_error_status_is_refused(monkeypatch):
    _dns(monkeypatch, {"example.com": "93.184.216.34"})
    _session(monkeypatch, {"https://example.com/gone": _FakeResponse(status=404, chunks=[])})
    _refused("https://example.com/gone", "HTTP 404")


def test_a_transport_failure_is_refused_with_the_reason(monkeypatch):
    _dns(monkeypatch, {"example.com": "93.184.216.34"})
    _session(monkeypatch, {})  # the fake raises ConnectionError for everything
    _refused("https://example.com/x", "fetching https://example.com/x failed")


def test_a_private_peer_on_the_wire_refuses_even_when_dns_lied_public(monkeypatch):
    """The DNS-rebinding catch: resolution said public, the socket landed private."""
    _dns(monkeypatch, {"rebind.example.com": "93.184.216.34"})
    _session(monkeypatch, {
        "https://rebind.example.com/x": _FakeResponse(
            headers={"Content-Type": "image/png"}, chunks=[b"png"], peer="192.168.0.10"
        )
    })
    _refused("https://rebind.example.com/x", "private (RFC1918)")


def test_an_empty_answer_is_refused(monkeypatch):
    _dns(monkeypatch, {"example.com": "93.184.216.34"})
    _session(monkeypatch, {
        "https://example.com/empty.txt": _FakeResponse(headers={"Content-Type": "text/plain"}, chunks=[])
    })
    _refused("https://example.com/empty.txt", "no content")


# ── the same door as every other kind ───────────────────────────────────────────────────────


def test_a_fetched_attachment_counts_toward_the_total_cap(monkeypatch):
    _dns(monkeypatch, {"example.com": "93.184.216.34"})
    # 510k of prior attachments (each inside the 250k item cap), then a 150k fetched
    # body — the fetched CONTENT is what counts, and it tips past the 650k total.
    _session(monkeypatch, {
        "https://example.com/big.txt": _FakeResponse(
            headers={"Content-Type": "text/plain"}, chunks=[("y" * chat.CHAT_URL_BODY_MAX_BYTES).encode()]
        )
    })
    with pytest.raises(chat.AttachmentError) as refused:
        chat.validate_attachments([
            {"kind": "text", "value": "x" * chat.CHAT_ATTACHMENT_ITEM_CAP, "name": "one.txt"},
            {"kind": "text", "value": "x" * chat.CHAT_ATTACHMENT_ITEM_CAP, "name": "two.txt"},
            {"kind": "text", "value": "x" * 10_000, "name": "three.txt"},
            {"kind": "url", "value": "https://example.com/big.txt"},
        ])
    assert "too large together" in str(refused.value)


def test_an_empty_url_value_refuses_like_any_empty_value():
    with pytest.raises(chat.AttachmentError) as refused:
        chat.validate_attachments([{"kind": "url", "value": "   "}])
    assert "empty value" in str(refused.value)


def test_an_unknown_kind_is_still_refused_with_the_kind_sentence():
    with pytest.raises(chat.AttachmentError) as refused:
        chat.validate_attachments([{"kind": "video", "value": "x"}])
    assert "kind must be image, text, url or path" in str(refused.value)
