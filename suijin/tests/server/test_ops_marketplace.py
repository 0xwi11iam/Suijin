"""GET /api/ops/marketplace: the real catalog from the marketplace loader.

The page is WIP by its own label; the DATA is never invented: the loader's index
(bundled when the remote is unreachable) or an honest error sentence.
"""

from __future__ import annotations

from suijin.server.web import ops_api


def test_marketplace_lists_the_real_catalog(monkeypatch):
    import suijin.modules.marketplace as marketplace

    monkeypatch.setattr(
        marketplace,
        "fetch_index",
        lambda url=marketplace.DEFAULT_INDEX: {
            "packs": {
                "recon-pack": {"version": "1.2.0", "description": "Passive recon helpers"},
                "exploit-pack": {"version": "0.3.1", "description": "Exploit cataloguer"},
            }
        },
    )
    answer = ops_api.ops_marketplace()
    assert [pack["id"] for pack in answer["packs"]] == ["recon-pack", "exploit-pack"]
    assert answer["packs"][0]["version"] == "1.2.0"
    assert answer["error"] == ""


def test_marketplace_says_so_when_the_index_cannot_be_read(monkeypatch):
    import suijin.modules.marketplace as marketplace

    def broken(url=marketplace.DEFAULT_INDEX):
        raise ValueError("index document has no 'packs' map")

    monkeypatch.setattr(marketplace, "fetch_index", broken)
    answer = ops_api.ops_marketplace()
    assert answer["packs"] == []
    assert "packs" in answer["error"]
