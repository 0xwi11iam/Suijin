"""Capability-derived tool prompt (operator 2026-12-15, thread D).

Availability = "can it run": a tool's config carries a CHECK COMMAND that
proves it exists on this host, and the prompt only advertises tools whose
check passes AND that this agent is granted.

ONE SOURCE OF TRUTH: `available_tools(context)` decides the exact set for
(role, mode, phase, grants, platform); the executor and the prompt builder
both consume it. These tests pin the contract from both directions.
"""

from __future__ import annotations

import pytest

from suijin.server.tools.lib import capability


@pytest.fixture(autouse=True)
def _fresh_probes():
    capability.reset_probes()
    yield
    capability.reset_probes()


def _context(**kw):
    return capability.ToolContext(**kw)


class TestTheCheckIsDeclared:
    """Every pack tool carries an availability check in its manifest."""

    def test_every_pack_declares_a_check_for_every_tool(self):
        from suijin.modules.loader import discover_modules, get_loaded_modules

        discover_modules()
        undeclared = []
        for pack, mod in sorted(get_loaded_modules().items()):
            manifest = mod.get("manifest") or {}
            availability = manifest.get("availability") or {}
            for tool_name in manifest.get("tools") or {}:
                entry = availability.get(tool_name)
                if not isinstance(entry, dict) or "check" not in entry:
                    undeclared.append(f"{pack}:{tool_name}")
        assert not undeclared, f"packs with no availability check: {undeclared}"

    def test_pure_python_tools_say_so_explicitly(self):
        """A tool with no external binary still declares it, with the reason."""
        from suijin.modules.loader import discover_modules, get_loaded_modules

        discover_modules()
        for pack, mod in sorted(get_loaded_modules().items()):
            manifest = mod.get("manifest") or {}
            deps = list(manifest.get("dependencies") or [])
            if deps:
                continue
            for tool_name, entry in (manifest.get("availability") or {}).items():
                if tool_name in (manifest.get("tools") or {}):
                    assert str(entry.get("check") or "").strip(), f"{pack}:{tool_name} has an empty check"
                    assert entry.get("why") or str(entry.get("check")) == "true", (
                        f"{pack}:{tool_name} must say WHY its check is trivial"
                    )


class TestRunTheCheck:
    def test_check_command_runs_once_and_is_cached(self):
        calls = []

        def runner(tool, cmd):
            calls.append((tool, cmd))
            return True

        ctx = _context(checks={"probe_tool": "command -v probe"})
        assert capability.tool_available("probe_tool", ctx, runner=runner)
        assert capability.tool_available("probe_tool", ctx, runner=runner)
        assert len(calls) == 1, "the check must run once per tool, then be cached"

    def test_a_failing_check_removes_the_tool(self):
        ctx = _context(checks={"nmap_scan": "which nmap"})
        assert not capability.tool_available("nmap_scan", ctx, runner=lambda t, c: False)
        capability.reset_probes()
        assert capability.tool_available("nmap_scan", ctx, runner=lambda t, c: True)

    def test_a_tool_without_a_check_is_available(self):
        """No declared check = nothing to prove (pure-python or core route)."""
        assert capability.tool_available("http_request", _context(), runner=lambda t, c: False)


class TestTheGates:
    def test_policy_blocked_tool_is_not_granted(self):
        ctx = _context(policy={"blocked_tools": ["nmap_scan"]})
        assert "nmap_scan" not in capability.granted_tools(ctx, ["nmap_scan", "http_request"])
        assert "http_request" in capability.granted_tools(ctx, ["nmap_scan", "http_request"])

    def test_grants_intersect_when_present(self):
        ctx = _context(grants=frozenset({"http_request"}))
        assert capability.granted_tools(ctx, ["http_request", "nmap_scan"]) == {"http_request"}

    def test_no_grants_means_everything_not_blocked(self):
        ctx = _context()
        assert capability.granted_tools(ctx, ["a", "b"]) == {"a", "b"}

    def test_platform_unsupported_hides_the_tool(self):
        ctx = _context(platform="macos", platforms={"wifi_scan": ["linux"]})
        assert not capability.platform_allows("wifi_scan", ctx)
        assert capability.platform_allows("wifi_scan", _context(platform="linux", platforms={"wifi_scan": ["linux"]}))

    def test_mode_hitl_restricts_to_the_read_only_set(self):
        ctx = _context(mode_hitl=True)
        assert capability.mode_allows("http_request", ctx)
        assert not capability.mode_allows("msf_run", ctx)

    def test_phase_scoping(self):
        ctx = _context(phase="recon", phase_tools={"recon": {"http_request"}, "exploitation": {"msf_run"}})
        assert capability.phase_allows("http_request", ctx)
        assert not capability.phase_allows("msf_run", ctx)


class TestAvailableTools:
    def test_context_key_is_stable_and_discriminating(self):
        a = _context(role="worker", grants=frozenset({"x", "y"}))
        b = _context(role="worker", grants=frozenset({"y", "x"}))
        c = _context(role="leader", grants=frozenset({"x", "y"}))
        assert capability.context_key(a) == capability.context_key(b)
        assert capability.context_key(a) != capability.context_key(c)

    def test_two_agents_in_one_process_get_their_own_sets(self):
        """The whole point: a check cached for agent A must not leak to B."""
        probes = {"A": lambda t, c: True, "B": lambda t, c: False}
        ctx_a = _context(checks={"shared_tool": "which shared"}, scope="A")
        ctx_b = _context(checks={"shared_tool": "which shared"}, scope="B")
        assert capability.tool_available("shared_tool", ctx_a, runner=probes["A"])
        assert not capability.tool_available("shared_tool", ctx_b, runner=probes["B"])

    def test_available_tools_is_the_intersection(self):
        ctx = _context(
            candidates=["a", "b", "c"],
            checks={"b": "which b"},
            policy={"blocked_tools": ["c"]},
        )
        got = capability.available_tools(ctx, runner=lambda t, c: t != "b")
        assert got == ["a"]

    def test_available_tools_is_cached_by_context_key(self):
        calls = []

        def runner(tool, cmd):
            calls.append(tool)
            return True

        ctx = _context(candidates=["x", "y"], checks={"x": "which x", "y": "which y"})
        first = capability.available_tools(ctx, runner=runner)
        second = capability.available_tools(ctx, runner=runner)
        assert first == second
        assert len(calls) == 2, "one probe per tool, then the context key hit the cache"

    def test_a_new_context_never_reads_a_stale_catalog(self):
        ctx_1 = _context(candidates=["x"], checks={"x": "which x"}, scope="one")
        assert capability.available_tools(ctx_1, runner=lambda t, c: True) == ["x"]
        ctx_2 = _context(candidates=["x"], checks={"x": "which x"}, scope="two")
        assert capability.available_tools(ctx_2, runner=lambda t, c: False) == []


class TestTheCatalogConsumesIt:
    def test_catalog_equals_available_set_both_directions(self):
        from suijin.server.agent.lib.prompts.tool_registry import (
            TOOL_REGISTRY,
            available_catalog_context,
            build_tool_catalog_prompt,
        )

        ctx = available_catalog_context(phase="exploitation")
        expected = capability.available_tools(ctx)
        text = build_tool_catalog_prompt("exploitation", ctx=ctx)
        for name in expected:
            if name in TOOL_REGISTRY:
                assert f"- {name}(" in text, f"available {name} missing from the catalog"
        listed = {n for n in TOOL_REGISTRY if f"- {n}(" in text}
        assert listed <= set(expected), f"catalog advertises ungranted/unavailable: {listed - set(expected)}"

    def test_a_granted_tool_appears(self):
        from suijin.server.agent.lib.prompts.tool_registry import available_catalog_context, build_tool_catalog_prompt

        ctx = available_catalog_context(grants=frozenset({"http_request"}))
        text = build_tool_catalog_prompt("informational", ctx=ctx)
        assert "- http_request(" in text
        assert "- execute_terminal(" not in text

    def test_a_tool_with_a_failing_check_disappears(self):
        from suijin.server.agent.lib.prompts.tool_registry import available_catalog_context, build_tool_catalog_prompt

        ctx = available_catalog_context(checks={"http_request": "which http_request"})
        text = build_tool_catalog_prompt("informational", ctx=ctx, runner=lambda t, c: False)
        assert "- http_request(" not in text

    def test_the_executor_set_is_the_same_source(self):
        """The route table a turn may call and the catalog a turn reads are
        decided by the same function."""
        from suijin.server.agent.lib.prompts.tool_registry import available_catalog_context
        from suijin.server.tools.lib.dispatch import available_route_tools

        ctx = available_catalog_context(phase="informational")
        catalog_set = set(capability.available_tools(ctx))
        routed = set(available_route_tools(ctx))
        assert routed == catalog_set & routed, "the executor may not offer more than the catalog"

    def test_missing_tools_are_silent_by_default(self):
        from suijin.server.agent.lib.prompts.tool_registry import available_catalog_context, build_tool_catalog_prompt

        ctx = available_catalog_context(checks={"http_request": "which http_request"})
        text = build_tool_catalog_prompt("informational", ctx=ctx, runner=lambda t, c: False)
        assert "Not installed" not in text

    def test_missing_tools_get_one_honest_line_when_asked(self):
        from suijin.server.agent.lib.prompts.tool_registry import available_catalog_context, build_tool_catalog_prompt

        ctx = available_catalog_context(
            checks={"http_request": "which http_request"}, policy={"announce_missing": True}
        )
        text = build_tool_catalog_prompt("informational", ctx=ctx, runner=lambda t, c: False)
        assert "Not installed on this host" in text and "http_request" in text.split("Not installed")[1]

    def test_the_executor_refuses_a_tool_whose_check_failed(self, monkeypatch):
        """Same decision at call time: a routed tool with a failing check is
        refused with its install story, never run."""
        from suijin.server.tools.lib import capability as cap
        from suijin.server.tools.lib import dispatch

        monkeypatch.setattr(
            dispatch,
            "route_capabilities",
            lambda: {"candidates": ["nmap_scan"], "checks": {"nmap_scan": "which nmap"}, "platforms": {}},
        )
        monkeypatch.setattr(cap, "_run_check", lambda command: False)
        cap.reset_probes()
        out = dispatch.route_tool("nmap_scan", {"target": "example.com"}, {})
        assert "not available on this host" in out and "install" in out

    def test_the_executor_still_runs_when_the_check_passes(self, monkeypatch):
        from suijin.server.tools.lib import capability as cap
        from suijin.server.tools.lib import dispatch

        cap.reset_probes()
        monkeypatch.setattr(cap, "_run_check", lambda command: True)
        out = dispatch.route_tool("http_request", {"url": ""}, {})
        assert "not available on this host" not in str(out)

    def test_mode_and_grants_reach_the_catalog(self):
        from suijin.server.agent.lib.prompts.tool_registry import available_catalog_context, build_tool_catalog_prompt

        hitl = available_catalog_context(phase="informational", mode_hitl=True)
        text = build_tool_catalog_prompt("informational", ctx=hitl)
        assert "- catalog_exploit(" not in text, "HITL (recon only) must not advertise the exploit tools"

        granted = available_catalog_context(grants=frozenset({"http_request"}))
        text = build_tool_catalog_prompt("informational", ctx=granted)
        assert "- http_request(" in text and "- execute_terminal(" not in text
