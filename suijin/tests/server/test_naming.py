"""Naming: what the AI names is used verbatim; only mechanical safety applies.

Operator 2026-12-16 ("ZERO hardcoded naming rules, let AI do it with full
knowledge"): one documented sanitizer keeps filesystem-safe characters, a
length cap and collision suffixes - nothing semantic. No first-sentence
trimming, no clause cutting, no word caps that override a name the AI wrote.
A deterministic fallback answers only when nothing was given (engagement-
hexcode stays the honest fallback).
"""

from __future__ import annotations

from suijin.server.platform.lib import naming


class TestMechanicalSafety:
    def test_a_name_survives_verbatim(self):
        for name in (
            "SQLi in the login form of Example.com",
            "Recon: api.example.com (v2) - subdomain sweep",
            "Ünïcode näme with ümlauts",
            "a name with  double  spaces",
        ):
            assert naming.safe_name(name) == name.strip()

    def test_unsafe_characters_are_the_only_thing_cleaned(self):
        got = naming.safe_name('bad/name\\with\x00nulls and\nnewlines')
        assert "/" not in got and "\\" not in got and "\x00" not in got and "\n" not in got
        # the words themselves are kept, in order
        assert got.startswith("bad") and "name" in got and "nulls" in got

    def test_the_length_cap_is_mechanical_and_explicit(self):
        long = "word " * 200
        got = naming.safe_name(long, cap=64)
        assert len(got) <= 64
        assert naming.safe_name("short", cap=64) == "short"

    def test_an_empty_name_gets_the_deterministic_fallback(self):
        assert naming.safe_name("") == ""
        fallback = naming.fallback(prefix="engagement")
        assert fallback.startswith("engagement-")
        assert all(c in "0123456789abcdef" for c in fallback.split("-")[-1])

    def test_collision_suffixes_keep_both(self):
        taken = {"demo"}
        assert naming.unique("demo", taken) == "demo-2"
        taken.add("demo-2")
        assert naming.unique("demo", taken) == "demo-3"
        assert naming.unique("fresh", taken) == "fresh"


class TestTheSlugIsMechanical:
    def test_a_slug_keeps_meaning_and_is_filesystem_safe(self):
        assert naming.slug("SQLi in the login form") == "sqli-in-the-login-form"
        assert naming.slug("Recon: api.example.com") == "recon-api-example-com"

    def test_a_slug_of_nothing_falls_back(self):
        assert naming.slug("!!!") == "untitled"
        assert naming.slug("", fallback="target") == "target"


class TestNoSemanticRules:
    def test_the_semantic_title_trimmer_is_gone(self):
        """_short_title cut a name at its first sentence/clause - a semantic
        override of what the AI wrote. It must not survive."""
        from suijin.server.web import console_api

        assert not hasattr(console_api, "_short_title")

    def test_a_long_ai_name_is_not_clause_trimmed_on_the_session(self, tmp_path, monkeypatch):
        from suijin.server.web import console_api

        ws = tmp_path / ".suijin"
        (ws / "engagements").mkdir(parents=True)
        monkeypatch.setattr(console_api, "_ws", lambda: ws)
        name = (
            "Bug bounty hunt against example.com's public attack surface: "
            "web assets, APIs and the auth flow, building on last week's findings"
        )
        created = console_api.sessions_create({"title": name, "kind": "engagement"})["session"]
        meta = console_api._session_engagement_meta(created["id"])
        # the AI's name rides whole (only the mechanical cap applies) - no clause cut
        assert meta["name"].startswith("Bug bounty hunt against example.com's public attack surface:")
        assert "auth flow" in meta["name"]
