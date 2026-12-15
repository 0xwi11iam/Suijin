"""Thread E (ROBUSTNESS-ROUND-PLAN): compaction, for real.

Operator decisions (2026-12-15), each one a test here:
  - trigger at a FIXED 128k-char budget (never derived from the model window);
  - the last 5 messages verbatim;
  - the summary is asked for and capped (a configurable max, told to the AI);
  - pinned findings/credentials ride verbatim, never compressed;
  - ALSO compacts on a model switch when history no longer fits the new window;
  - the AI summary is the PRIMARY path, the deterministic digest the honest
    FALLBACK when the model call fails (the report says which path ran);
  - no double compaction in one turn.

All hosts are example.com (AGENTS.md).
"""

from __future__ import annotations

import asyncio

from suijin.modules.agent.lib.compact import (
    apply_compaction,
    compact,
    history_chars,
    model_key,
    plan_for,
    resolve_settings,
)


def _msgs(n, size=10_000, role="user"):
    return [{"role": role, "content": f"RESULT (nmap_scan, 10ms, iteration {i}): " + "x" * size} for i in range(n)]


class TestFixedBudget:
    def test_default_budget_is_128k_and_five_kept(self):
        settings = resolve_settings({})
        assert settings["trigger_chars"] == 128_000
        assert settings["keep_recent"] == 5

    def test_config_is_the_one_place(self):
        settings = resolve_settings(
            {"compaction_trigger_chars": 50_000, "compaction_keep_recent": 7, "compaction_summary_max_tokens": 300}
        )
        assert settings == {"trigger_chars": 50_000, "keep_recent": 7, "max_summary_tokens": 300}

    def test_fires_at_the_budget_not_before(self):
        under = _msgs(12, size=10_000)  # 120k chars
        assert history_chars(under) < 128_000
        assert plan_for(under, {}) is None
        over = _msgs(13, size=10_000)  # 130k chars
        plan = plan_for(over, {})
        assert plan is not None
        assert plan["reason"] == "budget"

    def test_the_trigger_does_not_scale_with_the_window(self):
        # a 1M-token model compacts at the SAME 128k as a 128k-token one
        assert plan_for(_msgs(13), {"context_window": 1_000_000}) is not None
        assert plan_for(_msgs(12), {"context_window": 1_000_000}) is None


class TestKeepFive:
    def test_exactly_five_kept_verbatim(self):
        msgs = _msgs(30)
        plan = plan_for(msgs, {})
        assert len(plan["recent"]) == 5
        assert plan["recent"] == msgs[-5:]
        assert plan["older"] == msgs[:-5]

    def test_system_messages_stay_untouched(self):
        msgs = [{"role": "system", "content": "SYS"}] + _msgs(30)
        plan = plan_for(msgs, {})
        assert plan["system"] == [{"role": "system", "content": "SYS"}]
        out = apply_compaction(plan, "summary")
        assert out[0] == {"role": "system", "content": "SYS"}


class TestSummaryCap:
    def test_max_tokens_is_told_to_the_summariser(self):
        plan = plan_for(_msgs(20), {"compaction_summary_max_tokens": 300})
        assert plan["max_summary_tokens"] == 300
        assert "in <= 300 tokens" in plan["prompt"]

    def test_the_request_is_bounded(self):
        plan = plan_for(_msgs(40, size=100_000), {})  # 4M chars of history
        assert len(plan["prompt"]) < 120_000, "the summariser request must be bounded"
        assert "truncated" in plan["prompt"]


class TestModelSwitch:
    def test_switch_to_a_smaller_window_compacts(self):
        # 100k chars of history fits a big model but not an 8k-token window (32k chars)
        msgs = _msgs(10, size=10_000)
        cfg = {"context_window": 8192, "provider": "ollama", "ollama_model": "qwen"}
        assert plan_for(msgs, cfg, previous_model="zai:glm-5.3") is not None
        plan = plan_for(msgs, cfg, previous_model="zai:glm-5.3")
        assert plan["reason"] == "model-switch"

    def test_no_switch_no_window_trigger(self):
        msgs = _msgs(10, size=10_000)
        cfg = {"context_window": 8192, "provider": "ollama", "ollama_model": "qwen"}
        # same model as last turn: the budget alone decides (fixed 128k)
        assert plan_for(msgs, cfg, previous_model=model_key(cfg)) is None

    def test_switch_that_still_fits_does_not_compact(self):
        msgs = _msgs(3, size=1_000)
        cfg = {"context_window": 128_000, "provider": "zai", "zai_model": "glm-5.3"}
        assert plan_for(msgs, cfg, previous_model="deepseek:deepseek-v4-flash") is None


class TestPinsSurvive:
    def _pinned_history(self):
        pin = "[PIN] RESULT (catalog_exploit): EXP-001 CONFIRMED — HIGH : auth bypass + evidence lines"
        return [{"role": "user", "content": pin}] + _msgs(30)

    def test_pinned_rides_verbatim_with_the_ai_summary(self):
        plan = plan_for(self._pinned_history(), {})
        out = apply_compaction(plan, "The AI summary of what happened.")
        pinned = [m for m in out if "EXP-001 CONFIRMED" in str(m.get("content", ""))]
        assert pinned, "the pin was compacted away"
        assert "NEVER compressed" in pinned[0]["content"]
        assert "evidence lines" in pinned[0]["content"]  # verbatim, not a header
        assert any("The AI summary" in m["content"] for m in out)

    def test_pin_is_not_folded_into_the_summary(self):
        plan = plan_for(self._pinned_history(), {})
        out = apply_compaction(plan, "AI SUMMARY")
        summary = next(m for m in out if "AI SUMMARY" in m["content"])
        assert "EXP-001" not in summary["content"]


class TestAiPrimaryDigestFallback:
    def test_ai_summary_is_the_primary_path(self):
        out = compact(_msgs(30), summarize=lambda prompt, max_tokens: "THE AI SUMMARY")
        assert "THE AI SUMMARY" in out[0]["content"]
        assert "AI summary" in out[0]["content"]
        assert "digest of earlier steps" not in out[0]["content"]

    def test_a_failing_summariser_falls_back_to_the_digest_and_says_so(self):
        def boom(prompt, max_tokens):
            raise RuntimeError("provider down")

        reports = []
        out = compact(_msgs(30), summarize=boom, report=reports.append)
        assert "digest of earlier steps" in out[0]["content"]
        assert "successful results" in out[0]["content"]  # the context is never lost silently
        assert reports[-1]["path"] == "digest"
        assert "provider down" in reports[-1]["note"]

    def test_a_provider_error_string_is_not_a_summary(self):
        # generate() reports failures as "Error: ..." strings, not exceptions
        reports = []
        out = compact(_msgs(30), summarize=lambda prompt, max_tokens: "Error: 429 rate limited", report=reports.append)
        assert "digest of earlier steps" in out[0]["content"]
        assert "429" not in out[0]["content"]
        assert reports[-1]["path"] == "digest"
        assert "provider error" in reports[-1]["note"]

    def test_an_empty_summary_falls_back_too(self):
        reports = []
        out = compact(_msgs(30), summarize=lambda prompt, max_tokens: "  ", report=reports.append)
        assert "digest of earlier steps" in out[0]["content"]
        assert reports[-1]["path"] == "digest"

    def test_the_report_names_the_ai_path_when_it_ran(self):
        reports = []
        compact(_msgs(30), summarize=lambda prompt, max_tokens: "S", report=reports.append)
        assert reports[-1]["path"] == "ai"
        assert reports[-1]["after_chars"] < reports[-1]["before_chars"]


class TestNoDoubleCompaction:
    def test_a_compacted_history_does_not_compact_again(self):
        plan = plan_for(_msgs(30), {})
        out = apply_compaction(plan, "S" * 50_000)  # a long summary + the tail
        assert plan_for(out, {}) is None

    def test_one_summariser_call_per_compaction(self):
        calls = []

        def summarise(prompt, max_tokens):
            calls.append(max_tokens)
            return "S"

        compact(_msgs(30), summarize=summarise)
        assert len(calls) == 1

    def test_under_the_trigger_never_calls_the_summariser(self):
        calls = []
        compact(_msgs(3), summarize=lambda prompt, max_tokens: calls.append(1) or "S")
        assert calls == []


class TestThinkNodeWiring:
    """The real think_node seam: a model SWITCH compacts against the NEW
    window, and a second turn does not compact again."""

    def _state(self, model_before):
        return {
            "objective": "o",
            "original_objective": "pentest example.com",
            "target_info": {},
            "current_iteration": 1,
            # 100k chars: fits a big model, not an 8k-token (32k-char) window
            "messages": _msgs(10, size=10_000),
            "_compaction_model": model_before,
        }

    def _run(self, state, cfg):
        from suijin.modules.agent.lib.nodes.think_node import think_node

        calls = []

        async def gen(messages, config=None, **kw):
            calls.append(messages)
            return '{"action":"use_tool","tool_name":"search_kb","tool_args":{"keyword":"x"},"thought":"t"}'

        asyncio.run(think_node(state, generate_fn=gen, config=cfg))
        return calls

    def test_a_model_switch_to_a_smaller_window_compacts(self):
        cfg = {"provider": "ollama", "ollama_model": "qwen", "context_window": 8192}
        state = self._state("zai:glm-5.3")
        calls = self._run(state, cfg)
        assert state["messages"][0]["content"].startswith("[CONTEXT COMPACTED")
        assert state["_compaction_model"] == model_key(cfg)
        # the summariser ran as one extra bounded call before the decision call
        assert len(calls) == 2
        assert "in <= 1024 tokens" in calls[0][0]["content"]

    def test_the_same_model_twice_does_not_compact_again(self):
        cfg = {"provider": "zai", "zai_model": "glm-5.3"}  # a big window: 100k fits
        state = self._state("zai:glm-5.3")
        self._run(state, cfg)
        assert state["messages"][0]["content"].startswith("RESULT")  # untouched
        assert len(state["messages"]) == 10

        # second turn: same model, same history → no double compaction
        state["current_iteration"] = 2
        calls = self._run(state, cfg)
        assert len(calls) == 1  # the decision call only — no summariser
        assert state["messages"][0]["content"].startswith("RESULT")
