"""Every tool the model can call says what it does, how it is used and why.

Operator 2026-12-05: "make sure all tools have defined prompts and explain how they are used and
why." A tool with a one-word purpose gets misused, because the model cannot tell when it applies.
"""

from __future__ import annotations

from suijin.server.agent.lib.prompts.tool_registry import TOOL_REGISTRY


def test_every_tool_has_a_real_description() -> None:
    thin = {name: tool.get("description") for name, tool in TOOL_REGISTRY.items()
            if len(str(tool.get("description") or "").strip()) < 40}
    assert not thin, "tools without a real description:\n" + "\n".join(f"  {k}: {v!r}" for k, v in thin.items())


def test_every_tool_says_when_to_use_it() -> None:
    missing = [name for name, tool in TOOL_REGISTRY.items()
               if not str(tool.get("when_to_use") or "").strip() and not str(tool.get("purpose") or "").strip()]
    assert not missing, f"tools with no when_to_use or purpose: {missing}"
