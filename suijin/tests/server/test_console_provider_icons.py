"""Provider-icon endpoints answer with an image even when no artwork exists.

Open item 9 (Beta retests 2026-12-12/13): a missing logo is a normal state, but the
endpoints answered 404, and the browser logs a console error for every 404 an <img>
hits — one per unknown domain on every full-list load (sensenova.cn et al.). A
missing icon must come back as a transparent placeholder so the console stays clean;
the frontend's letter avatars are keyed by provider id client-side and unaffected.
"""

from suijin.server.web import console_api

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _network_down(req, timeout=0):
    raise OSError("network unreachable — the field case")


def _isolated(tmp_path, monkeypatch):
    ws = tmp_path / ".suijin"
    ws.mkdir(parents=True)
    monkeypatch.setattr(console_api, "_ws", lambda: ws)
    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", _network_down)


def test_a_domain_without_artwork_serves_a_transparent_placeholder(tmp_path, monkeypatch):
    """The exact field case: sensova-class domains whose three sources all fail —
    the endpoint must answer 200 with a transparent PNG, never a 404."""
    _isolated(tmp_path, monkeypatch)
    resp = console_api.provider_icon("sensenova.cn")
    assert resp.status_code == 200, "a missing icon is a normal state, not an error"
    body = bytes(resp.body)
    assert body.startswith(PNG_SIGNATURE) and body.rstrip().endswith(b"IEND\xaeB`\x82")
    assert resp.media_type == "image/png"
    assert resp.headers.get("cache-control") == "public, max-age=300"


def test_the_github_avatar_route_serves_the_placeholder_too(tmp_path, monkeypatch):
    """Same class, shared helper: _cached_avatar's miss must not 404 either."""
    _isolated(tmp_path, monkeypatch)
    resp = console_api.provider_icon_github("some-uncached-org")
    assert resp.status_code == 200
    assert bytes(resp.body).startswith(PNG_SIGNATURE)


def test_a_cached_icon_still_serves_its_bytes(tmp_path, monkeypatch):
    """The placeholder must never mask a real (cached) logo."""
    ws = tmp_path / ".suijin"
    cache_dir = ws / "cache" / "provider-icons"
    cache_dir.mkdir(parents=True)
    real = PNG_SIGNATURE + b"x" * 60
    (cache_dir / "deepseek.com.png").write_bytes(real)
    monkeypatch.setattr(console_api, "_ws", lambda: ws)
    resp = console_api.provider_icon("deepseek.com")
    assert resp.status_code == 200 and bytes(resp.body) == real


def test_an_invalid_domain_still_404s():
    """Malformed input is a genuine bad request — the 404 stays there."""
    resp = console_api.provider_icon("../etc/passwd")
    assert resp.status_code == 404
