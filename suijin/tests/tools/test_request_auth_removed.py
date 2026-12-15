"""request_auth is GONE (operator 2026-12-15: "Remove the request_auth tool,
user will add cookies if they want to").

The tool, its dispatch route, its contract and every prompt hint that told
the model to call it were removed. The auth story is now plain talk: the
agent asks the operator in plain words, the operator captures cookies, the
session lands in the shared jar.

This guard fails on ANY resurrection: a route re-added, a registry entry
re-added, or a prompt string naming the tool again.
"""

from __future__ import annotations


def test_not_in_the_dispatch_surface():
    from suijin.modules.loader import discover_modules

    discover_modules()

    from suijin.modules.tools.lib import dispatch

    assert "request_auth" not in dispatch.list_route_tools()
    assert "request_auth" not in dispatch._build_routes(None)


def test_not_in_the_tool_registry():
    from suijin.server.agent.lib.prompts.tool_registry import _ALL_TOOLS, TOOL_REGISTRY

    assert "request_auth" not in TOOL_REGISTRY
    assert "request_auth" not in _ALL_TOOLS


def test_module_is_deleted():
    import importlib.util

    assert importlib.util.find_spec("suijin.modules.tools.lib.request_auth") is None


def _prompt_texts() -> dict[str, str]:
    """The prompt builders' OUTPUT (not their source) plus the free-text
    hint builders that ride prompts."""
    out: dict[str, str] = {}

    from suijin.modules.agent.lib import environment
    from suijin.modules.agent.lib.prompts.base import build_agent_system_prompt
    from suijin.modules.agent.lib.prompts.tool_registry import build_tool_catalog_prompt

    out["system_prompt"] = build_agent_system_prompt({"objective": "pentest https://example.com"})
    out["tool_catalog"] = build_tool_catalog_prompt("exploitation")
    out["box_contract"] = environment.box_environment_contract()
    out["host_contract"] = environment.host_environment_contract()

    from suijin.server.swarm import worker_loop

    out["session_hint"] = worker_loop._session_hint()
    return out


def test_no_prompt_names_the_tool():
    named = [name for name, text in _prompt_texts().items() if "request_auth" in text]
    assert named == [], f"prompt output still names request_auth: {named}"


def test_no_source_string_names_the_tool():
    """Source-level sweep: no module outside this guard's own tests may
    carry the name in a string literal, comment-free (the prompt text
    lives in source strings that are not all reachable in a test run)."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[3] / "suijin"
    hits = []
    for path in root.rglob("*.py"):
        if "tests" in path.parts:
            continue
        if re.search(r"request_auth", path.read_text(errors="ignore")):
            hits.append(str(path.relative_to(root)))
    assert hits == [], f"request_auth still referenced in: {hits}"
