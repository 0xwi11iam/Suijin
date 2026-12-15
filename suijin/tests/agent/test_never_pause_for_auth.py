"""A missing login never pauses an engagement (operator 2026-12-15): the agent tests
the unauthenticated surface and keeps hunting unless authenticated testing was
explicitly asked for."""

from suijin.server.agent.lib.prompts.base import build_agent_system_prompt


def _prompt() -> str:
    return build_agent_system_prompt({"objective": "test example.com"})


def test_the_prompt_forbids_pausing_for_a_login():
    text = _prompt()
    assert "never pause" in text.lower()
    assert "authenticated testing" in text.lower()


def test_the_prompt_still_points_at_plain_talk_not_an_auth_tool():
    text = _prompt()
    assert "There is no auth tool" in text
    assert "request_auth" not in text
