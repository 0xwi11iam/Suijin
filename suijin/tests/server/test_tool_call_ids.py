"""Tool-call ids: readable, unique in a session, legacy still renders.

Operator 2026-12-16: "No more 48 hex chars, 2 keys bullshit" and NO per-turn
counter. One helper mints every id: the tool name plus a short stable suffix
only when that name already occurred in the session. The rendered tool row
carries the useful keys for its tool (path for read/write, command for shell,
query for search), collapsed and expanded; old journal records with legacy hex
ids still parse and render.
"""

from __future__ import annotations

import pytest

from suijin.server.tools.lib import tool_ids


class TestMinting:
    def test_the_first_call_is_just_the_tool_name(self):
        mint = tool_ids.Minter()
        assert mint.mint("nmap_scan") == "nmap_scan"
        assert mint.mint("http_request") == "http_request"

    def test_a_repeat_gets_a_short_suffix_only_when_needed(self):
        mint = tool_ids.Minter()
        first = mint.mint("nmap_scan")
        second = mint.mint("nmap_scan")
        third = mint.mint("nmap_scan")
        assert first == "nmap_scan"
        assert second == "nmap_scan-2" and third == "nmap_scan-3"
        # no hex blob anywhere: the suffix is a plain ordinal, the name stays the name
        assert not any(len(part) > 4 and all(c in "0123456789abcdef" for c in part)
                       for got in (first, second, third) for part in got.split("-"))

    def test_ids_are_unique_within_one_session(self):
        mint = tool_ids.Minter()
        ids = [mint.mint("read_file" if i % 2 else "nmap_scan") for i in range(50)]
        assert len(ids) == len(set(ids))

    def test_a_name_with_no_letters_still_mints_something_safe(self):
        mint = tool_ids.Minter()
        got = mint.mint("!!!")
        assert got and all(c.isalnum() or c in "-_" for c in got)

    def test_the_tool_name_is_never_invented(self):
        # the id keeps the real tool name, readably; it is not truncated mid-word
        mint = tool_ids.Minter()
        assert mint.mint("a_very_long_tool_name_indeed") == "a_very_long_tool_name_indeed"


class TestLegacy:
    def test_a_legacy_hex_id_still_parses(self):
        # the shapes old journals carry for TOOL CALLS: bare hex, and chat-N-hex
        for legacy in ("a1b2c3d4", "chat-3-9f8e7d6c", "job-12345678"):
            parsed = tool_ids.parse(legacy)
            assert parsed["legacy"] is True
            assert tool_ids.render_label(legacy) == legacy  # rendered unchanged, never dropped
        assert tool_ids.parse("chat-3-9f8e7d6c")["tool"] == "chat"

    def test_a_legacy_session_id_parses_with_its_readable_head(self):
        # sh_deadbeef is a shell SESSION id: legacy-shaped (a hex blob), and its
        # readable head still comes back so a row can be labeled
        parsed = tool_ids.parse("sh_deadbeef")
        assert parsed["legacy"] is True and parsed["tool"] == "sh"

    def test_a_new_id_parses_as_non_legacy(self):
        parsed = tool_ids.parse("nmap_scan-2")
        assert parsed["legacy"] is False


class TestTheRenderedRow:
    @pytest.mark.parametrize("tool,args,collapsed,expanded", [
        ("read_file", {"path": "/tmp/x.txt", "offset": 10}, "read_file  /tmp/x.txt", ["/tmp/x.txt", "offset: 10"]),
        ("execute_terminal", {"command": "ls -la /tmp"}, "execute_terminal  ls -la /tmp", ["ls -la /tmp"]),
        ("web_search", {"query": "sql injection cheat sheet"}, "web_search  sql injection cheat sheet", ["sql injection cheat sheet"]),
        ("nmap_scan", {"target": "example.com", "flags": "-sV"}, "nmap_scan  example.com", ["example.com", "flags: -sV"]),
    ])
    def test_the_row_carries_the_useful_key_for_that_tool(self, tool, args, collapsed, expanded):
        row = tool_ids.row(tool, args)
        assert row["collapsed"] == collapsed
        lines = row["expanded"].splitlines()
        assert lines[0] == expanded[0]  # the useful value first, whole
        for piece in expanded[1:]:
            assert piece in lines
        # full args always survive for expand
        assert row["args"] == args

    def test_an_unknown_tool_shows_its_first_arg(self):
        row = tool_ids.row("mystery_tool", {"alpha": "one", "beta": "two"})
        assert "one" in row["collapsed"]
        assert row["args"] == {"alpha": "one", "beta": "two"}

    def test_no_args_is_just_the_name(self):
        row = tool_ids.row("swarm_status", {})
        assert row["collapsed"] == "swarm_status"
        assert row["expanded"] == ""

    def test_a_long_value_is_cut_for_the_collapsed_line_but_whole_on_expand(self):
        long_path = "/very/" * 100 + "x.txt"
        row = tool_ids.row("read_file", {"path": long_path})
        assert len(row["collapsed"]) < len(long_path) + 20
        assert row["expanded"].startswith(long_path)
