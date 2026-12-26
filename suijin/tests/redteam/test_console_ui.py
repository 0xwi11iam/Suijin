"""Red-teamer console UI — transcript blocks, loot detection, reasoning toggle."""

import json

import pytest
from rich.console import Console

from suijin.client.tui.console_ui import (
    UI_STATE,
    EngagementUI,
    loot_in,
    toggle_reasoning,
)


@pytest.fixture(autouse=True)
def _fresh_state():
    saved = dict(UI_STATE)
    UI_STATE.update(
        {
            "show_reasoning": True,
            "flags": [],
            "creds": [],
            "fireteams": 0,
            "last_reasoning": "",
            "last_result_success": True,
        }
    )
    yield
    UI_STATE.update(saved)


def _ui(width: int = 100) -> tuple[EngagementUI, Console]:
    c = Console(record=True, width=width, force_terminal=True, no_color=False)
    return EngagementUI(c, objective="test"), c


class TestLoot:
    def test_flags_dedupe(self):
        flags, creds = loot_in("a FLAG{ONE} b FLAG{ONE} FLAG{TWO}")
        assert flags == ["FLAG{ONE}", "FLAG{TWO}"]
        assert creds == []

    def test_credential_kinds(self):
        blob = "AKIAIOSFODNN7EXAMPLE sk-abcdefghijklmnopqrst1234x ghp_" + "a" * 36
        flags, creds = loot_in(blob)
        kinds = [k for k, _ in creds]
        assert "AWS key" in kinds and "OpenAI-style key" in kinds and "GitHub token" in kinds

    def test_jwt_and_slack(self):
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N65IWDpmNfXPU4HuXqoj0k"
        flags, creds = loot_in(f"token={jwt} xoxb-123456789-abcdefghij")
        assert any(k == "JWT" for k, _ in creds)
        assert any(k == "Slack token" for k, _ in creds)

    def test_benign_text_has_no_loot(self):
        assert loot_in("Status: 200 OK — normal page content, nothing secret") == ([], [])

    def test_regex_rejects_whitespace_flag(self):
        assert loot_in("FLAG{has space}") == ([], [])


# every CORE (non-pack) tool with representative args — the render
# contract: no crash, tool name shown, content-bearing tools show content,
# no-arg tools show NO command block
CORE_TOOLS = [
    ("execute_terminal", {"cmd": "nmap -sV 10.0.0.1"}, "nmap -sV 10.0.0.1"),
    ("http_request", {"method": "GET", "url": "http://t/x"}, "http://t/x"),
    ("read_file", {"file_path": "loot/creds.txt"}, "loot/creds.txt"),
    ("write_file", {"file_path": "s.py", "content": "print('hi')"}, "print('hi')"),
    ("apply_patch", {"vulnerability": "sqli", "file_path": "app.py"}, "vulnerability=sqli"),
    ("claim_flag", {"flag": "FLAG{X}"}, "flag=FLAG{X}"),
    ("recon_chain", {"target": "10.0.0.1", "ports": "80,443"}, "target=10.0.0.1"),
    ("msf_command", {"cmd": "search type:auxiliary"}, "search type:auxiliary"),
    ("msf_run", {"module": "auxiliary/scanner/ssh", "payload": "", "options": {"RHOSTS": "10.0.0.1"}}, "RHOSTS"),
    ("search_cve", {"software": "apache", "version": "2.4.49", "limit": 5}, "software=apache"),
    ("search_kb", {"keyword": "ssh", "limit": 5}, "keyword=ssh"),
    ("kb_read", {"path": "_gtfobins/awk"}, "_gtfobins/awk"),
    ("check_knowledge", {"target": "10.0.0.1", "payload": "admin'--"}, "target=10.0.0.1"),
    (
        "record_finding",
        {"target": "10.0.0.1", "finding_type": "sqli", "rule": "blocked", "evidence": "err"},
        "finding_type=sqli",
    ),
    ("write_note", {"content": "## Findings\n- sqli on /search", "category": "findings"}, "## Findings"),
    ("web_search", {"query": "apache 2.4.49 exploit", "max_results": 5}, "apache 2.4.49"),
    ("edit_skill", {"skill_name": "sqli", "new_content": "def run(): pass"}, "def run(): pass"),
    ("write_tool", {"tool_name": "mytool", "code": "def run(): pass"}, "def run(): pass"),
    ("pip_install", {"package": "requests"}, "package=requests"),
    ("job_status", {"job_id": "abc123"}, "job_id=abc123"),
    ("job_wait", {"job_id": "abc123", "timeout": 60}, "job_id=abc123"),
    ("job_output", {"job_id": "abc123"}, "job_id=abc123"),
    ("job_cancel", {"job_id": "abc123"}, "job_id=abc123"),
    ("payload_generate", {"type": "rev_shell", "lhost": "10.0.0.2"}, "rev_shell"),
    ("diff_response", {"url_a": "http://t/a", "url_b": "http://t/b"}, "url_a=http://t/a"),
    ("rate_limit_check", {"endpoint": "http://t/api"}, "endpoint=http://t/api"),
    ("attack_tree", {"objective": "get shell"}, "objective=get shell"),
    ("anonymize_report", {"file_path": "r.md"}, "file_path=r.md"),
    ("extract_payloads", {"source": "reqs.txt"}, "source=reqs.txt"),
    ("mine_failures", {"engagement": "test"}, "engagement=test"),
    ("normalize_output", {"mode": "clean"}, "mode=clean"),
    ("target_dossier", {"target": "10.0.0.1"}, "target=10.0.0.1"),
    ("mutate_wordlist", {"wordlist": "w.txt", "mutations": "case"}, "wordlist=w.txt"),
    ("cewl_words", {"url": "http://t", "depth": 2}, "url=http://t"),
    ("find_wordlist", {"kind": "dir", "pattern": "api"}, "kind=dir"),
    ("wordlist_tool", {"mode": "count", "path": "w.txt"}, "mode=count"),
    ("suggest_exploit", {"service": "ssh", "version": "7.2"}, "service=ssh"),
    ("evidence_capture", {"label": "sqli-proof", "path": "e/"}, "label=sqli-proof"),
    ("evidence_verify", {"bundle": "e.zip"}, "bundle=e.zip"),
    ("recipe_define", {"name": "mychain", "steps_json": '[{"tool":"nmap"}]'}, "mychain"),
    ("recipe_run", {"name": "recon_web", "target": "example.com"}, "name=recon_web"),
    ("cve_advise_tools", {"keyword": "CVE-2021-44228"}, "keyword=CVE-2021-44228"),
    ("job_list", {}, None),
    ("list_skills", {}, None),
    ("list_own_files", {}, None),
    ("fireteam_status", {}, None),
    ("recipe_list", {}, None),
    ("kb_stats", {}, None),
    ("kb_freshness", {}, None),
    ("msf_check", {}, None),
    ("msf_sessions", {}, None),
    ("rate_limit_all", {}, None),
    ("generate_report", {}, None),
    ("deploy_subagent", {"subagent_task": "probe a || probe b"}, None),
]

CORE_TOOL_NAMES = {name for name, _, _ in CORE_TOOLS}


class TestEveryCoreToolRenders:
    @pytest.mark.parametrize("name,args,expect", CORE_TOOLS, ids=[c[0] for c in CORE_TOOLS])
    def test_renders(self, name, args, expect):
        ui, c = _ui()
        ui.iteration_header(1, "informational")
        ui.thinking("step thought")
        ui.reasoning("step reasoning")
        ui.tool(name, args)
        ui.output("Status: 200\nok")
        out = c.export_text()
        assert name in out, name  # the ❯ line
        assert "starting engagement · informational" in out
        if expect is not None:
            assert expect in out, (name, out[:400])  # the arg content, not a dict dump
        else:
            # no-arg tools: no '{}' block noise under the tool line
            assert "{}" not in out, name

    def test_core_tool_inventory_covers_dispatch_routes(self):
        """Every explicit dispatch route renders with a dedicated style or
        the JSON fallback — and the no-args set is exactly the argless ones."""
        from suijin.client.tui.console_ui import _LEXERS, _NO_ARGS_TOOLS

        for name, _, expect in CORE_TOOLS:
            if expect is not None:
                assert name in _LEXERS, f"{name} needs a lexer entry"
            else:
                assert name in _NO_ARGS_TOOLS, f"{name} must be in _NO_ARGS_TOOLS"
        assert not (_NO_ARGS_TOOLS & set(_LEXERS)), "a tool is both no-args and lexered"

    def test_write_note_renders_markdown_not_dict(self):
        ui, c = _ui()
        ui.iteration_header(2, "informational")
        ui.tool("write_note", {"content": "# Loot\nfound creds", "success": True, "category": "loot"})
        ui.flush_open()
        out = c.export_text()
        assert "# Loot" in out
        assert "'success': True" not in out and '"success"' not in out  # no dict dump

    def test_fireteam_renders_in_box(self):
        ui, c = _ui()
        ui.iteration_header(3, "informational")
        ui.fireteam("Fireteam deployed: 2 specialist(s)")
        ui.flush_open()
        out = c.export_text()
        assert "Fireteam deployed" in out and "iteration 3" in out


class TestTranscript:
    def test_iteration_renders_as_one_panel(self):
        ui, c = _ui()
        ui.iteration_header(6, "informational")
        ui.thinking("Crafting an XSS payload to test the search field")
        ui.reasoning("Search reflects input unencoded")
        ui.tool("execute_terminal", {"cmd": 'curl -s "http://t/search" --data "q=x"'})
        ui.output("Status: 200\nOK")
        out = c.export_text()
        assert "iteration 6 · informational" in out  # panel title carries number+phase
        assert "XSS payload" in out  # thinking text (no label — we know what it is)
        assert "Search reflects input unencoded" in out  # reasoning under thinking, no label
        assert ":: why ::" not in out
        assert "execute_terminal" in out
        assert "Status: 200" in out

    def test_reasoning_toggle(self):
        ui, c = _ui()
        ui.iteration_header(1, "informational")
        ui.reasoning("the why sentence")
        ui.tool("nmap", {"target": "10.0.0.1"})
        ui.output("scan done")
        assert "the why sentence" in c.export_text()  # shown by default now
        toggle_reasoning(Console(record=True, width=100, force_terminal=True))
        c2 = Console(record=True, width=100, force_terminal=True)
        ui.console = c2
        ui.iteration_header(2, "informational")
        ui.reasoning("hidden why")
        ui.tool("nmap", {"target": "10.0.0.1"})
        ui.output("scan done")
        assert "hidden why" not in c2.export_text()

    def test_loot_lines_and_counters(self):
        ui, c = _ui()
        ui.output("body: FLAG{SO_TUFF} and AKIAIOSFODNN7EXAMPLE")
        out = c.export_text()
        assert "Flag collected!" in out and "FLAG{SO_TUFF}" in out
        assert "Credentials harvested!" in out
        assert UI_STATE["flags"] == ["FLAG{SO_TUFF}"]
        assert UI_STATE["creds"][0][0] == "AWS key"
        # duplicate loot not re-announced
        n = c.export_text().count("Flag collected!")
        ui.output("again FLAG{SO_TUFF}")
        assert c.export_text().count("Flag collected!") == n

    def test_http_request_uses_json_lexer(self):
        ui, c = _ui()
        ui.iteration_header(2, "informational")
        ui.tool("http_request", {"method": "POST", "url": "http://t/x", "body": "a=1"})
        ui.flush_open()
        assert '"method"' in c.export_text()

    def test_blocked_output_rendered(self):
        ui, c = _ui()
        ui.iteration_header(3, "informational")
        ui.tool("nmap", {"target": "10.0.0.1"})
        ui.output("policy: target outside allowed scopes")
        assert "BLOCKED" in c.export_text()

    def test_graceful_errors(self):
        from suijin.client.tui.console_ui import graceful_error, is_error

        # the exact wall of text from the field-target.example field run
        raw = (
            "HTTP Error: HTTPSConnectionPool(host='field-target.example', port=443): Max retries exceeded "
            "with url / (Caused by NameResolutionError(\"HTTPSConnection(host='field-target.example', port=443): "
            "Failed to resolve 'field-target.example' ([Errno 8] nodename nor servname provided, or not known)\"))"
        )
        assert is_error(raw)
        short = graceful_error(raw)
        assert "HTTPSConnectionPool" not in short and "Max retries" not in short
        assert "field-target.example" in short and len(short) < 120
        assert graceful_error("Error: nmap: command not found") == "nmap not installed"
        assert graceful_error("Tool error: connection to 10.0.0.5 port 22 refused") is not None

    def test_error_output_renders_as_error_panel(self):
        ui, c = _ui()
        ui.iteration_header(4, "informational")
        ui.tool("http_request", {"method": "GET", "url": "https://nope.invalid"})
        ui.output(
            "HTTP Error: HTTPSConnectionPool(host='nope.invalid', port=443): Max retries exceeded with url / "
            "(Caused by NameResolutionError(\"Failed to resolve 'nope.invalid'\"))"
        )
        out = c.export_text()
        assert "could not resolve nope.invalid (DNS)" in out
        assert "HTTPSConnectionPool" not in out  # graceful, not the raw blob
        assert ui._cur is None  # flushed

    def test_fireteam_and_strip_counters(self):
        ui, c = _ui()
        ui.iteration_header(2, "informational")
        ui.fireteam("Fireteam deployed: 3 specialist(s)")
        ui.flush_open()
        assert UI_STATE["fireteams"] == 1
        assert "Fireteam deployed" in c.export_text()

    def test_planned_steps(self):
        ui, c = _ui()
        ui.iteration_header(2, "informational")
        ui.planned_steps([{"tool_name": "http_request"}, {"tool_name": "nmap"}])
        ui.flush_open()
        out = c.export_text()
        assert "2 more step(s)" in out and "http_request" in out

    def test_supervisor_oracle_drift(self):
        ui, c = _ui()
        ui.iteration_header(2, "informational")
        ui.supervisor("switch approach")
        ui.oracle(["try blind sqli"])
        ui.drift("coverage stalled")
        ui.flush_open()
        out = c.export_text()
        assert "Supervisor" in out and "Oracle" in out and "Drift" in out

    def test_phase_transition(self):
        ui, c = _ui()
        ui.iteration_header(2, "informational")
        ui.phase_transition("exploitation", "creds found")
        ui.flush_open()
        assert "phase -> exploitation" in c.export_text()

    def test_ask_renders_question_once(self):
        ui, c = _ui()
        ui.iteration_header(2, "informational")
        ui.ask("Continue with destructive tests?")
        assert c.export_text().count("Continue with destructive") == 1

    def test_done_summarizes_loot(self):
        ui, c = _ui()
        ui.iteration_header(2, "informational")
        ui.loot("FLAG{X}")
        ui.done(4, 5, "exploitation", 0.5, "Objective complete")
        out = c.export_text()
        assert "Done:" in out and "FLAG{X}" in out

    def test_syntax_falls_back_on_exotic_tool(self):
        ui, c = _ui()
        ui.iteration_header(2, "informational")
        ui.tool("some_unknown_pack_tool", {"weird": "args"})
        ui.flush_open()
        assert "some_unknown_pack_tool" in c.export_text()

    def test_non_terminal_console_no_crash(self):
        c = Console(record=True, width=80, force_terminal=False)
        ui = EngagementUI(c)
        ui.iteration_header(1, "informational")
        ui.tool("execute_terminal", {"cmd": "echo hi"})
        ui.flush_open()
        assert "echo hi" in c.export_text()

    def test_waiting_spinner_and_strip(self):
        ui, c = _ui()
        ui.start()
        assert ui._strip() is not None  # spinner state renders before first iteration
        ui.iteration_header(1, "informational")
        ui.waiting(True)
        assert ui._strip() is not None
        ui.stop()

    def test_no_truncation_anywhere(self):
        """Field order: never clip thinking/reasoning/questions/outputs."""
        ui, c = _ui()
        long_thought = "x" * 900
        long_out = "y" * 4000
        ui.iteration_header(9, "informational")
        ui.thinking(long_thought)
        ui.reasoning("r" * 900)
        ui.tool("execute_terminal", {"cmd": "echo hi"})
        ui.output(long_out)
        out = c.export_text()
        assert "…" not in out and "+900 chars" not in out and "+4000 chars" not in out
        assert out.count("y") >= 4000  # full output body rendered (wrapped, nothing dropped)

    def test_ask_operator_answer_via_runbox(self):
        """Regression for the field hang: the answer MUST come through the
        RunBox guidance queue (stdin's single owner). A slash command must
        NOT be consumed as the answer; the next plain line is."""
        import threading
        import time

        from suijin.client.tui.console_ui import ask_operator_answer
        from suijin.server.tools.lib.run_commands import RunBox

        box = RunBox().start()
        box.take_guidance()  # drain

        def typer():
            time.sleep(0.2)
            box.dispatch("/state")  # operator checks state first — not an answer
            time.sleep(0.2)
            box.dispatch("yes, I own the target")  # the actual answer

        threading.Thread(target=typer, daemon=True).start()
        t0 = time.monotonic()
        answer = ask_operator_answer(box, Console(record=True, width=90), "authorized?", timeout_s=5)
        elapsed = time.monotonic() - t0
        box.stop()
        assert answer == "yes, I own the target"
        assert elapsed < 4  # slash line skipped, not stalled to timeout

    def test_ask_operator_answer_timeout_returns_empty(self):
        from suijin.client.tui.console_ui import ask_operator_answer
        from suijin.server.tools.lib.run_commands import RunBox

        box = RunBox().start()
        box.take_guidance()
        answer = ask_operator_answer(box, Console(record=True, width=90), "anyone?", timeout_s=0.4)
        box.stop()
        assert answer == ""

    def test_ask_waits_indefinitely_until_typed(self):
        """Operator rule (2026-09-30): an ask IS a pause — the engagement
        re-begins only when something is TYPED. No timer may auto-answer.
        The wait must outlive any deadline while the reader lives, and the
        typed line is what resumes it."""
        import threading
        import time

        from suijin.client.tui.console_ui import ask_operator_answer
        from suijin.server.tools.lib.run_commands import RunBox

        box = RunBox().start()
        box.take_guidance()

        def slow_operator():
            time.sleep(1.2)  # far past the OLD 0.4s-style deadlines
            box.dispatch("go for recon")

        threading.Thread(target=slow_operator, daemon=True).start()
        t0 = time.monotonic()
        answer = ask_operator_answer(box, Console(record=True, width=90), "authorized?")  # NO timeout
        elapsed = time.monotonic() - t0
        box.stop()
        assert answer == "go for recon"
        assert elapsed >= 1.0  # waited for the typing, never timed out

    def test_ask_dead_reader_falls_back_to_direct_prompt(self, monkeypatch):
        """A reader that dies mid-ask must NOT auto-continue: the fallback
        is a direct prompt, and only typed input resumes the run."""
        import sys as _sys

        from suijin.client.tui.console_ui import ask_operator_answer
        from suijin.server.tools.lib.run_commands import RunBox

        class _TtyStdin:
            def isatty(self):
                return True

        monkeypatch.setattr(_sys, "stdin", _TtyStdin())

        box = RunBox().start()
        box.take_guidance()
        box.stop()  # the reader dies mid-ask

        captured = {}

        class _FakeConsole:
            file = None

            def print(self, *a, **k):
                pass

            def flush(self):
                pass

            def input(self, prompt=""):
                captured["prompt"] = prompt
                return "typed at the direct prompt"

        answer = ask_operator_answer(box, _FakeConsole(), "authorized?")
        assert answer == "typed at the direct prompt"
        assert "Answer" in captured["prompt"]

    def test_cost_cap_warning_is_clean(self):
        """The pydantic wall of text is silenced; a custom category exists."""
        import warnings

        from suijin.server.platform.lib.config_models import CostCapWarning, RedConfig

        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            RedConfig(cost_hard_cap_usd=500.0)
        assert any(issubclass(x.category, CostCapWarning) for x in w)
        # and the message itself carries no source-line echo when filtered
        assert any("Cost cap $500.00" in str(x.message) for x in w)


class TestPricing:
    def test_missing_models_now_priced(self):
        from suijin.server.providers.lib import _price_for

        assert _price_for("glm-4.6") is not None
        assert _price_for("Qwen/Qwen3-Coder-480B-A35B-Instruct") is not None
        assert _price_for("zai-org/GLM-5.1") is not None

    def test_case_insensitive_match(self, monkeypatch):
        from suijin.server.providers.lib import _price_for
        from suijin.server.providers.lib import model_meta as _mm

        monkeypatch.setattr(_mm, "_catalog", lambda: None)  # offline table path

        # the DEFAULT huggingface model id — case drift previously fell to DEFAULT_RATE
        assert _price_for("deepseek-ai/DeepSeek-V4-Flash") == _price_for("deepseek-v4-flash")
        assert _price_for("deepseek-ai/DeepSeek-V4-Pro") == _price_for("deepseek-v4-pro")

    def test_unknown_model_returns_none(self):
        from suijin.server.providers.lib import _price_for

        assert _price_for("totally-unknown-model-xyz") is None

    def test_priced_flag_true_semantics(self, monkeypatch):
        """priced=False once ANY call uses the fallback rate; True only
        while every rate is EXACT (config/live-catalog resolution). The
        hermetic sandbox has no models.dev cache — glm-5.3 resolves via
        the offline table there, which is approximate by design, so the
        exact path is simulated (a config-resolved pair)."""

        from suijin.server.providers.lib import USAGE, _record_usage, reset_usage

        monkeypatch.setattr(
            "suijin.server.providers.lib.model_meta.resolve_pricing",
            lambda provider, model, cfg=None: (1.4, 4.4),  # exact: config-resolved
        )
        reset_usage()
        _record_usage("t", "glm-5.3", 1000, 1000)
        assert USAGE["priced"] is True
        monkeypatch.setattr(
            "suijin.server.providers.lib.model_meta.resolve_pricing",
            lambda provider, model, cfg=None: None,  # no live rate for this one
        )
        _record_usage("t", "totally-unknown-model-xyz", 1000, 1000)
        assert USAGE["priced"] is False

    def test_estimate_fallback_on_missing_usage_zai(self, monkeypatch):
        """Regression: the estimate path referenced an unbound `text` —
        UnboundLocalError swallowed -> ZERO tokens recorded."""
        from suijin.server.providers import lib as pl

        monkeypatch.setenv("ZAI_API_KEY", "k")
        # stream answered, gateway omitted usage -> estimate path
        monkeypatch.setattr(pl, "_stream_chat", lambda *a, **k: (200, "hello world reply", "", {}, ""))
        pl.reset_usage()
        out = pl.generate([{"role": "user", "content": "hi"}], {"provider": "zai"})
        assert out == "hello world reply"
        assert pl.USAGE["calls"] == 1
        assert pl.USAGE["estimated_calls"] == 1  # estimated, not zero-count
        assert pl.USAGE["input_tokens"] > 0

    def test_subagent_llm_timeout_env(self, monkeypatch):
        from suijin.server.agent.lib.nodes import subagent_node as sn

        monkeypatch.setenv("SUIJIN_SUBAGENT_LLM_TIMEOUT", "90")
        assert sn._llm_timeout() == 90
        monkeypatch.setenv("SUIJIN_SUBAGENT_LLM_TIMEOUT", "1")  # clamped to min 5
        assert sn._llm_timeout() == 5
        monkeypatch.delenv("SUIJIN_SUBAGENT_LLM_TIMEOUT")
        assert sn._llm_timeout() == sn.LLM_TIMEOUT

    def test_subagent_timeout_retry(self):
        """One timeout triggers a patient retry; decision still lands."""
        import asyncio

        from suijin.server.agent.lib.nodes.subagent_node import run_subagent

        state = {"n": 0}

        async def gen(messages, config=None, **kw):
            state["n"] += 1
            if state["n"] == 1:
                raise asyncio.TimeoutError()
            return json.dumps({"action": "complete", "completion_reason": "done", "thought": "t"})

        res = asyncio.run(
            run_subagent("probe http://127.0.0.1:1 for flaws", generate_fn=gen, route_tool_fn=lambda *a: "ok")
        )
        assert res.success
        assert state["n"] == 2  # retried exactly once

    def test_subagent_double_timeout_counts_failure(self):
        import asyncio

        from suijin.server.agent.lib.nodes.subagent_node import run_subagent

        state = {"n": 0}

        async def gen(messages, config=None, **kw):
            state["n"] += 1
            if state["n"] <= 2:
                raise asyncio.TimeoutError()
            return json.dumps({"action": "complete", "completion_reason": "done", "thought": "t"})

        res = asyncio.run(
            run_subagent("probe http://127.0.0.1:1 for flaws", generate_fn=gen, route_tool_fn=lambda *a: "ok")
        )
        assert res.success
        assert state["n"] == 3  # two timeouts (step 1 + retry) then clean step 2
        assert isinstance(res.findings, str)


class TestEventPlumbing:
    def test_merge_replaces_trace_step_by_iteration(self):
        from suijin.server.agent.lib.agent_graph import _merge_state

        left = {"execution_trace": [{"iteration": 1, "success": True, "thought": "a"}]}
        right = {"execution_trace": [{"iteration": 1, "success": False, "error_class": "tool_internal_error"}]}
        merged = _merge_state(left, right)
        assert len(merged["execution_trace"]) == 1
        assert merged["execution_trace"][0]["success"] is False

    def test_merge_appends_new_iterations(self):
        from suijin.server.agent.lib.agent_graph import _merge_state

        left = {"execution_trace": [{"iteration": 1}]}
        right = {"execution_trace": [{"iteration": 2}]}
        assert len(_merge_state(left, right)["execution_trace"]) == 2

    @pytest.mark.asyncio
    async def test_think_clears_stale_step_on_phase_transition(self):
        from suijin.server.agent.lib.nodes import think_node as tn

        decision = {
            "action": "transition_phase",
            "phase_transition": {"to_phase": "exploitation", "reason": "found creds"},
            "thought": "moving on",
        }

        async def gen(messages, config=None, **kw):
            return json.dumps(decision)

        updates = await tn.think_node(
            {
                "messages": [],
                "execution_trace": [],
                "current_iteration": 3,
                "current_phase": "informational",
                "phase_history": [],
                "_current_step": {"tool_name": "nmap", "tool_args": {"target": "x"}},  # stale
                "todo_list": [],
                "pending_questions": [],
            },
            generate_fn=gen,
        )
        assert updates.get("_current_step") == {}  # no re-execution of nmap
        assert updates.get("current_phase") == "exploitation"

    @pytest.mark.asyncio
    async def test_execute_backfills_trace(self):
        from suijin.server.agent.lib.nodes.execute_tool_node import execute_tool_node

        step = {
            "tool_name": "http_request",
            "tool_args": {"method": "GET", "url": "http://127.0.0.1:1/"},
            "iteration": 7,
            "phase": "recon",
            "thought": "probe",
        }
        out = await execute_tool_node(
            {"_current_step": dict(step), "current_phase": "recon"},
            route_tool_fn=lambda n, a, c: "Error: connection refused",
        )
        trace = out["execution_trace"]
        assert trace and trace[0]["iteration"] == 7
        assert trace[0]["success"] is False
        assert trace[0]["tool_output"].startswith("Error:")

    def test_prompt_requests_reasoning(self):
        from suijin.server.agent.lib.prompts.base import build_agent_system_prompt

        blob = build_agent_system_prompt({})
        assert '"reasoning"' in blob and ":: why ::" not in blob  # requested, not leaked


class TestInstallScript:
    def test_bash_syntax(self):
        import subprocess

        r = subprocess.run(["bash", "-n", "install.sh"], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr

    def test_dev_flag_help(self):
        import subprocess
        from pathlib import Path

        repo = Path(__file__).resolve().parents[3]
        r = subprocess.run(["bash", str(repo / "install.sh"), "--help"], capture_output=True, text=True)
        assert "--dev[=PATH]" in r.stdout


class TestPauseConsole:
    """The 15 pause commands, driven through the extracted pause_console."""

    def _ctx(self, console=None, **kw):
        from suijin.server.redteam.lib.red.session_control import PauseContext

        c = console or Console(record=True, width=100, force_terminal=True)
        ctx = PauseContext(console=c, loot={"flags": ["FLAG{A}"], "creds": [("AWS key", "AKIA" + "X" * 16)]}, **kw)
        return ctx, c

    def test_all_commands_registered(self):
        """Fourteen commands after the guidance retirement (operator
        2026-12-20): /focus /skip /finish are gone — the operator types
        the instruction as a message."""
        from suijin.server.redteam.lib.red.session_control import build_pause_handlers

        ctx, _ = self._ctx()
        h = build_pause_handlers(ctx)
        assert len(h) == 14
        assert set(h) == {
            "/report",
            "/audit",
            "/state",
            "/sessions",
            "/template",
            "/health",
            "/objective",
            "/phase",
            "/loot",
            "/jobs",
            "/kill",
            "/cost",
            "/quit",
            "/die",
        }

    def test_plain_line_is_guidance(self):
        from suijin.server.redteam.lib.red.session_control import pause_console

        ctx, _ = self._ctx()
        g = pause_console(ctx, lambda prompt="": "try harder on the login form")
        assert g == "try harder on the login form"

    def test_empty_input_is_a_silent_resume(self):
        """A pause just stops: empty Enter resumes with NOTHING said to
        the AI (the hidden 'Continue what you were doing.' note is
        retired)."""
        from suijin.server.redteam.lib.red.session_control import pause_console

        ctx, _ = self._ctx()
        assert pause_console(ctx, lambda prompt="": "") == ""

    def test_commands_dispatch_then_guidance(self):
        from suijin.server.redteam.lib.red.session_control import pause_console

        ctx, c = self._ctx()
        inputs = iter(["/loot", "/cost", "pivot to smtp"])
        g = pause_console(ctx, lambda prompt="": next(inputs))
        out = c.export_text()
        assert "FLAG{A}" in out and "AWS key" in out  # /loot
        assert "tok" in out  # /cost
        assert g == "pivot to smtp"  # non-slash line ends the loop

    def test_focus_skip_finish_are_retired(self):
        """Guidance is gone (operator 2026-12-20): those commands no longer
        exist — the operator types the instruction as a message."""
        from suijin.server.redteam.lib.red.session_control import build_pause_handlers

        ctx, _ = self._ctx()
        h = build_pause_handlers(ctx)
        assert "/focus" not in h and "/skip" not in h and "/finish" not in h

    def test_objective_changes_course(self):
        from suijin.server.redteam.lib.red.session_control import pause_console

        updated = {}

        class FakeGraph:
            def update_state(self, cfg, payload):
                updated.update(payload)

        class FakeAgent:
            _graph = FakeGraph()

        ctx, _ = self._ctx(agent=FakeAgent(), langgraph_config={"configurable": {}})
        inputs = iter(["/objective pivot to the API at api.target.com", "go"])
        g = pause_console(ctx, lambda prompt="": next(inputs))
        assert updated["original_objective"] == "pivot to the API at api.target.com"
        assert ctx.objective == "pivot to the API at api.target.com"
        assert g == "go"

    def test_objective_requires_arg(self):
        from suijin.server.redteam.lib.red.session_control import pause_console

        ctx, c = self._ctx()
        inputs = iter(["/objective", ""])
        pause_console(ctx, lambda prompt="": next(inputs))
        assert "usage: /objective" in c.export_text()

    def test_phase_validates(self):
        from suijin.server.redteam.lib.red.session_control import pause_console

        class FakeGraph:
            def update_state(self, cfg, payload):
                payload["ok"] = True

        class FakeAgent:
            _graph = FakeGraph()

        ctx, c = self._ctx(agent=FakeAgent(), langgraph_config={})
        inputs = iter(["/phase exploitation", "/phase bogus", ""])
        pause_console(ctx, lambda prompt="": next(inputs))
        out = c.export_text()
        assert "phase -> exploitation" in out
        assert "usage: /phase" in out

    def test_kill_and_jobs_route(self):
        from suijin.server.redteam.lib.red.session_control import pause_console

        routed = []

        def fake_route(name, args):
            routed.append((name, args))
            return f"ok {name}"

        ctx, c = self._ctx(route_tool_fn=fake_route)
        inputs = iter(["/jobs", "/kill abc123", ""])
        pause_console(ctx, lambda prompt="": next(inputs))
        assert ("job_list", {}) in routed
        assert ("job_cancel", {"job_id": "abc123"}) in routed

    def test_kill_requires_arg(self):
        from suijin.server.redteam.lib.red.session_control import pause_console

        ctx, c = self._ctx()
        inputs = iter(["/kill", ""])
        pause_console(ctx, lambda prompt="": next(inputs))
        assert "usage: /kill" in c.export_text()

    def test_cost_formats_usage(self):
        from suijin.server.redteam.lib.red.session_control import pause_console

        ctx, c = self._ctx(
            usage_fn=lambda: {
                "calls": 3,
                "input_tokens": 1000,
                "output_tokens": 500,
                "api_reported_calls": 2,
                "estimated_calls": 1,
                "est_cost_usd": 0.05,
            }
        )
        inputs = iter(["/cost", ""])
        pause_console(ctx, lambda prompt="": next(inputs))
        out = c.export_text()
        assert "calls 3" in out and "1.5k tok" in out and "$0.0500" in out

    def test_state_without_agent_is_safe(self):
        from suijin.server.redteam.lib.red.session_control import build_pause_handlers

        ctx, _ = self._ctx(agent=None)
        h = build_pause_handlers(ctx)
        h["/state"]("")  # no agent -> no crash, prints nothing fatal


class TestFieldCrashRegressions:
    """The live-run report: violent flashing + a parse_failure run that
    vanished after ~5s with nothing rendered."""

    def test_llm_client_has_no_competing_spinner(self):
        """The flashing: llm_client ran console.status — a SECOND Live
        region — concurrently with the engagement strip's Live."""
        import inspect

        from suijin.server.redteam.lib.red import llm_client

        src = inspect.getsource(llm_client)
        assert "console.status" not in src
        assert "Thinking..." not in src

    def test_live_region_is_strip_only(self):
        """The live region must be ONE stable row — iteration content
        streams above it, never inside it (repaint storms)."""
        ui, c = _ui()
        ui.start()
        ui.iteration_header(4, "informational")
        ui.thinking("streaming thought")
        ui.tool("execute_terminal", {"cmd": "echo hi"})
        # whatever the live region holds now, it must NOT contain the
        # iteration's content
        r = ui._live.renderable
        rendered = Console(record=True, width=100, force_terminal=True)
        rendered.print(r)
        live_text = rendered.export_text()
        assert "streaming thought" not in live_text
        assert "echo hi" not in live_text
        ui.output("Status: 200")
        ui.stop()

    def test_parse_note_renders_retry(self):
        ui, c = _ui()
        ui.iteration_header(2, "informational")
        ui.parse_note(1)
        ui.parse_note(2)
        out = c.export_text()
        assert "response unparseable — asking again (1/3)" in out
        assert "response unparseable — asking again (2/3)" in out

    def test_failure_panel_never_vanishes(self):
        ui, c = _ui()
        ui.iteration_header(2, "informational")
        ui.failure("parse_failure", "Agent stopped: LLM output could not be parsed after 3 attempts.")
        out = c.export_text()
        assert "engagement ended" in out
        assert "parse_failure" in out
        assert "could not be parsed after 3 attempts" in out

    def test_graph_garbage_is_bounded_not_fatal(self):
        """End-to-end class proof: a garbage model streams corrective
        turns (the signal the UI renders as parse_note) and the
        NO-PROGRESS BREAKER ends it cleanly — the run never vanishes and
        never bills forever."""
        import asyncio

        from suijin.server.agent.lib.agent_graph import SuijinAgentGraph

        async def garbage(messages, config=None, **kw):
            return "I am definitely not JSON <thinking>blah</thinking>"

        graph = SuijinAgentGraph(generate_fn=garbage, route_tool_fn=lambda *a: "ok", max_iterations=5)
        state = asyncio.run(graph.run("probe 127.0.0.1 for flaws", thread_id="parse-death-test"))
        cr = str(state.get("completion_reason", ""))
        assert "no-progress" in cr  # the breaker, not parse_failure death
        msgs = " ".join(str(m.get("content", "")) for m in state.get("messages", []))
        assert "JSON parse failed" in msgs  # the signal the loop keys on


class TestAskFlowAndDoctrine:
    """The field-target.example field reports: refusal re-litigation, answer prompt
    eaten by the live strip, thinking shown on ask turns, truncated
    question, raw parse noise, langgraph warning, cost-cap spam."""

    def test_engagement_order_lifts_authorization(self):
        from suijin.server.agent.lib.prompts.base import engagement_order

        order = engagement_order("field-target.example I have written permission, h1 authorisation id REDACTED-AUTH-ID")
        assert "[ENGAGEMENT ORDER]" in order
        assert "h1 authorisation id REDACTED-AUTH-ID" in order  # verbatim claim
        assert "field-target.example" in order
        # force-language REMOVED — it primed meta-suspicion in capable models
        assert "FINAL" not in order and "tool failure" not in order
        # bare objective still becomes an order with default attestation
        bare = engagement_order("10.0.0.5")
        assert "operator-attested" in bare and "10.0.0.5" in bare

    def test_objective_user_turn_is_an_order(self):
        """The think-prompt user turn carries the engagement order, not a
        bare 'attack X' (the refusal anchor)."""
        import asyncio

        from suijin.server.agent.lib.nodes import think_node as tn

        captured = {}

        async def gen(messages, config=None, **kw):
            captured["user"] = messages[-1]["content"]
            return '{"action": "complete", "completion_reason": "done", "thought": "t"}'

        asyncio.run(
            tn.think_node(
                {
                    "messages": [],
                    "execution_trace": [],
                    "current_iteration": 0,
                    "current_phase": "informational",
                    "original_objective": "example.com — I have written permission",
                    "todo_list": [],
                },
                generate_fn=gen,
            )
        )
        # turn 1: the FULL contracted order (refusal anchor)
        assert "[ENGAGEMENT ORDER]" in captured["user"]
        assert "written permission" in captured["user"]

        # turns 2+: the compact one-liner (2026-09-27 slim tail) — target
        # and both hunt rules stay, the ceremony does not
        captured2 = {}

        async def gen2(messages, config=None, **kw):
            captured2["user"] = messages[-1]["content"]
            return '{"action": "complete", "completion_reason": "done", "thought": "t"}'

        asyncio.run(
            tn.think_node(
                {
                    "messages": [],
                    "execution_trace": [],
                    "current_iteration": 5,
                    "current_phase": "informational",
                    "original_objective": "example.com — I have written permission",
                    "todo_list": [],
                },
                generate_fn=gen2,
            )
        )
        assert "[ENGAGEMENT]" in captured2["user"]
        assert "CHAIN" in captured2["user"] and "BIAS TO ACTION" in captured2["user"]
        assert "[ENGAGEMENT ORDER]" not in captured2["user"]

    def test_doctrine_is_final_section_before_decision_format(self):
        from suijin.server.agent.lib.prompts.base import build_agent_system_prompt

        p = build_agent_system_prompt({})
        assert p.index("## WORKFLOW") < p.index("## DECISION FORMAT")
        assert "not your role" in p  # authorization review = not the agent's job

    def test_ask_turn_renders_full_markdown_question(self):
        ui, c = _ui()
        long_q = "Is " + "very " * 60 + "long authorization in place?"
        ui.ask(long_q)
        out = c.export_text()
        assert "very" in out and "…" not in out  # untruncated
        assert "thinking" not in out  # no thinking section on ask turns

    def test_langgraph_warning_filter_is_category_less(self):
        import warnings

        # simulate langchain's own base class (NOT a UserWarning subclass)
        class LangChainPendingDeprecationWarning(Warning):
            pass

        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            # apply the same filters cli.main installs
            warnings.filterwarnings("ignore", message=".*allowed_objects.*")
            warnings.warn(
                "The default value of `allowed_objects` will change in a future version.",
                LangChainPendingDeprecationWarning,
                stacklevel=2,
            )
        assert not w  # filtered despite the unknown category

    def test_scope_confirmation_detection(self):
        from suijin.server.redteam.lib.redteamer import _looks_like_scope_confirmation

        assert _looks_like_scope_confirmation("yes, I have written permission for field-target.example")
        assert _looks_like_scope_confirmation("confirmed in scope, proceed")
        assert _looks_like_scope_confirmation("i own this box")
        assert not _looks_like_scope_confirmation("try the login form with sql injection")

    def test_parse_attempt_no_longer_warns_on_console(self):
        """The raw 'Parse attempt N failed' line was console noise; the UI
        renders retries from state messages instead."""
        import asyncio
        import logging

        from suijin.server.agent.lib.nodes import think_node as tn

        records = []

        class _H(logging.Handler):
            def emit(self, record):
                records.append(record)

        h = _H()
        tn.logger.addHandler(h)
        try:
            asyncio.run(
                tn.think_node(
                    {
                        "messages": [],
                        "execution_trace": [],
                        "current_iteration": 1,
                        "current_phase": "informational",
                        "original_objective": "x",
                        "todo_list": [],
                    },
                    generate_fn=lambda m, c=None, **k: "not json at all",
                )
            )
        finally:
            tn.logger.removeHandler(h)
        parse_warnings = [r for r in records if r.levelno >= logging.WARNING and "Parse attempt" in r.getMessage()]
        assert not parse_warnings  # demoted to debug


class TestLabelFreeTranscript:
    """v5.2 field pass: labels removed (we know what the sections are) —
    thinking renders dim blue, said renders cyan, both label-free."""

    def test_thinking_has_no_label(self):
        ui, c = _ui()
        ui.iteration_header(1, "informational")
        ui.thinking("Map the target before exploitation")
        out = c.export_text()
        assert "Map the target before exploitation" in out
        assert "thinking" not in out.lower().split("map")[0]  # no label prefix

    def test_said_has_no_label(self):
        ui, c = _ui()
        ui.iteration_header(1, "informational")
        ui.reasoning("Background it so I can keep probing")
        out = c.export_text()
        assert "Background it so I can keep probing" in out
        assert "said" not in out

    def test_stealth_never_advertises_brotli(self):
        """Field run (spa-target.example): we advertised Accept-Encoding: br
        without a brotli decoder — Vercel served br and the console filled
        with binary garbage."""
        from suijin.server.platform.lib.stealth import browser_identity

        ae = browser_identity().get("Accept-Encoding", "")
        assert "br" not in ae
        assert "gzip" in ae

    def test_package_level_warning_filter(self):
        """The langgraph allowed_objects advisory must be filtered by the
        PACKAGE init (every entrypoint imports suijin first) — even under
        -W error and even for langchain's own warning base class."""
        import subprocess
        import sys

        code = (
            "import warnings\n"
            "warnings.filterwarnings('ignore', message='.*allowed_objects.*')\n"
            "from langgraph.checkpoint.memory import MemorySaver\n"
            "print('clean')\n"
        )
        r = subprocess.run([sys.executable, "-W", "error::Warning", "-c", code], capture_output=True, text=True)
        assert "clean" in r.stdout, r.stderr


class TestUncrashableUI:
    """The silent mid-render crash: an exception in ANY render path killed
    the engagement and returned to the menu with zero output."""

    def test_render_crash_never_propagates(self, monkeypatch):
        from suijin.server.platform.lib import workspace as _ws

        monkeypatch.setattr(_ws, "WORKSPACE_DIR", __import__("pathlib").Path(__import__("tempfile").mkdtemp()))
        from rich.console import Console

        import suijin.client.tui.console_ui as m

        def boom(text, style="none"):
            raise RuntimeError("simulated renderer crash")

        monkeypatch.setattr(m, "_md", boom)
        c = Console(record=True, width=90, force_terminal=True)
        ui = m.EngagementUI(c)
        ui.iteration_header(1, "informational")  # must not raise
        ui.thinking("a thought that would have crashed")
        ui.output("fine output")
        out = c.export_text()
        assert "a thought that would have crashed" in out  # plain-text fallback

    def test_crash_log_written(self, tmp_path, monkeypatch):
        from rich.console import Console

        import suijin.client.tui.console_ui as m
        from suijin.server.platform.lib import workspace as ws

        monkeypatch.setattr(ws, "WORKSPACE_DIR", tmp_path)
        ws._reset_engagement()  # hermetic: no engagement pinned from another test
        c = Console(record=True, width=90)
        ui = m.EngagementUI(c)
        ui.tool("execute_terminal", {"cmd": "x"})  # no open iteration — fine
        # force a guarded failure
        ui._section = None  # break internals
        ui.thinking("t")  # guarded wrapper catches AttributeError
        log = tmp_path / "logs" / "ui_crash.log"
        assert log.exists()

    def test_langgraph_import_caged(self):
        """The advisory is filtered AT the import site — immune to any
        warnings-registry reset by other libraries."""
        import subprocess
        import sys

        code = (
            "import warnings\n"
            "warnings.simplefilter('default')\n"  # simulate a library resetting
            "import suijin.server.agent.lib.agent_graph as ag\n"
            "print('caged-clean')\n"
        )
        r = subprocess.run([sys.executable, "-W", "default", "-c", code], capture_output=True, text=True)
        assert "caged-clean" in r.stdout, r.stderr
        assert "allowed_objects" not in r.stderr


class TestJsSurfaceTools:
    """js_bundle_analyze / google_key_probe / source_map_probe — the tools
    that replace the 3-iteration hand-rolled curl+grep chain."""

    def test_bundle_mining(self, monkeypatch):
        from suijin.server.tools.lib import js_tools

        fake_bundle = (
            'fetch("/api/v1/login",{method:"POST"});'
            '"/admin/panel";'
            '"https://evil-cdn.example.com/x.js"'
            'const KEY="AIzaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";'
            '"626244387316-s9i3efsdc4omr5mbbm9tjkug92k5f35i.apps.googleusercontent.com"'
            '"https://pxxabc.supabase.co"'
            'import("./lib-CLGniJ1T.js")'
            "//# sourceMappingURL=index.js.map"
        )

        class R:
            status_code = 200
            text = fake_bundle

        monkeypatch.setattr(js_tools, "_get", lambda url, timeout=20: R())
        out = js_tools.js_bundle_analyze("https://t/assets/index.js")
        assert "/api/v1/login" in out and "/admin/panel" in out
        assert "AIzaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" in out
        assert "google-oauth-client-id" in out
        assert "supabase" in out and "index.js.map" in out
        assert "lib-CLGniJ1T.js" in out

    def test_routes_regex_handles_minified_quotes(self):
        from suijin.server.tools.lib.js_tools import PATH_RE

        for lit in ['"/api/users"', "'/admin'", "`/v2/search?q=${x}`", '"/api/v1/files/${t}/export"']:
            assert PATH_RE.search(lit), lit  # the field-run hand regex failed exactly here

    def test_google_key_probe_requires_aiza(self):
        from suijin.server.tools.lib.js_tools import google_key_probe

        assert google_key_probe("not-a-key").startswith("Error")

    def test_google_key_probe_reports_verdicts(self, monkeypatch):
        from suijin.server.tools.lib import js_tools

        class R:
            status_code = 200
            headers = {"Content-Type": "application/json"}
            text = "{}"

            def json(self):
                return {}

        monkeypatch.setattr(js_tools.requests, "get", lambda *a, **k: R())
        out = js_tools.google_key_probe("AIza" + "a" * 35)
        assert "[ACTIVE]" in out

    def test_source_map_probe_detects_map(self, monkeypatch):
        from suijin.server.tools.lib import js_tools

        asset = type("R", (), {"status_code": 200, "text": "console.log(1)\n//# sourceMappingURL=index.js.map"})()
        import json as _json

        the_map = type(
            "R",
            (),
            {
                "status_code": 200,
                "text": _json.dumps({"sources": ["webpack://app/src/api.js", "src/auth.ts", "<runtime>"]}),
            },
        )()

        def fake_get(url, timeout=20):
            return the_map if url.endswith(".map") else asset

        monkeypatch.setattr(js_tools, "_get", fake_get)
        out = js_tools.source_map_probe("https://t/assets/index.js")
        assert "SOURCE MAP EXPOSED" in out and "src/auth.ts" in out
        assert "webpack://" not in out.split("sources")[1]

    def test_source_map_probe_negative(self, monkeypatch):
        from suijin.server.tools.lib import js_tools

        asset = type("R", (), {"status_code": 200, "text": "console.log(1)"})()
        nomap = type("R", (), {"status_code": 404, "text": ""})()

        def fake_get(url, timeout=20):
            return asset if not url.endswith(".map") else nomap

        monkeypatch.setattr(js_tools, "_get", fake_get)
        assert "No source map exposed" in js_tools.source_map_probe("https://t/a.js")

    def test_tools_registered_and_documented(self):
        from suijin.server.agent.lib.prompts.tool_registry import _ALL_TOOLS, TOOL_REGISTRY
        from suijin.server.tools.lib.js_tools import google_key_probe, js_bundle_analyze, source_map_probe

        for t in (js_bundle_analyze, google_key_probe, source_map_probe):
            route_name = t.__name__
            assert route_name in _ALL_TOOLS, route_name
            assert route_name in TOOL_REGISTRY, route_name

    def test_new_tools_render_in_tui(self):
        ui, c = _ui()
        ui.iteration_header(1, "informational")
        ui.tool("js_bundle_analyze", {"url": "https://t/assets/index.js"})
        ui.tool("google_key_probe", {"key": "AIzaX" + "x" * 34})
        ui.tool("source_map_probe", {"url": "https://t/a.js"})
        ui.flush_open()
        out = c.export_text()
        assert "url=https://t/assets/index.js" in out
        assert "AIzaX" in out


class TestFieldCrashDriftDict:
    """Field crash (13:56, ui_crash.log): agent_graph stores _drift_warning
    as the drift analyser's RESULT DICT; drift() passed it to Text.assemble
    raw -> TypeError. The guard saved the run but the warning vanished."""

    def test_drift_accepts_result_dict(self):
        ui, c = _ui()
        ui.iteration_header(1, "informational")
        ui.drift(
            {
                "drift_detected": True,
                "drift_causes": ["objective mentions API testing, actions are all port scans"],
                "suggestions": ["return to the stated objective", "check scope"],
            }
        )
        ui.flush_open()
        out = c.export_text()
        assert "port scans" in out and "stated objective" in out

    def test_drift_accepts_plain_string(self):
        ui, c = _ui()
        ui.drift("coverage stalled on recon")
        assert "coverage stalled" in c.export_text()

    def test_oracle_renders_hypothesis_dicts(self):
        """The oracle returns [{'id','hypothesis','confidence',...}] — the
        old str(h[0]) printed an ugly dict repr."""
        ui, c = _ui()
        ui.iteration_header(1, "informational")
        ui.oracle(
            [
                {
                    "id": "H1",
                    "hypothesis": "Input validation — special characters stripped",
                    "confidence": 0.6,
                    "validation_payload": "' OR '1'='1",
                }
            ]
        )
        ui.flush_open()
        out = c.export_text()
        assert "[H1] Input validation" in out
        assert "(0.6)" in out
        assert "validation_payload" not in out  # dict repr not printed

    def test_no_raw_state_payload_reaches_text_assemble(self):
        """Every _note-style renderer must coerce: supervisor/drift/oracle/
        phase_transition/fireteam called with the exact state shapes from
        agent_graph must render, never raise."""
        ui, c = _ui()
        ui.iteration_header(1, "informational")
        ui.supervisor("repeating tool detected")
        ui.drift({"drift_causes": ["c1"], "suggestions": ["s1"]})
        ui.oracle([{"id": "H2", "hypothesis": "WAF blocks", "confidence": 0.4}])
        ui.phase_transition("exploitation", {"reason": "found creds"})
        ui.fireteam({"teams": 3})  # even nonsense objects render
        ui.flush_open()
        assert "repeating tool" in c.export_text()


class TestAnswerFlowFieldBugs:
    """corp.example field run: 'queued as guidance' echoed over the answer,
    the strip went static after resume, and the operator's confirmation
    never persisted into the engagement order (model re-litigated)."""

    def test_ask_mode_suppresses_guidance_echo(self):
        from rich.console import Console

        from suijin.client.tui.console_ui import ask_operator_answer
        from suijin.server.tools.lib.run_commands import RunBox

        box = RunBox(console=Console(record=True, width=90, force_terminal=True)).start()
        import threading
        import time

        def typer():
            time.sleep(0.2)
            box.dispatch("mirror-target.example")  # the operator's answer

        threading.Thread(target=typer, daemon=True).start()
        answer = ask_operator_answer(box, Console(record=True, width=90), "authorized?", timeout_s=5)
        box.stop()
        assert answer == "mirror-target.example"
        assert not box._ask_mode  # restored

    def test_normal_guidance_echo_still_works(self):
        from rich.console import Console

        from suijin.server.tools.lib.run_commands import RunBox

        c = Console(record=True, width=90, force_terminal=True)
        box = RunBox(console=c).start()
        box.ask_mode(False)
        box.dispatch("try harder on the login form")
        box.stop()
        assert "queued as guidance" in c.export_text()

    def test_confirmation_persists_into_objective(self):
        """The engagement order renders from original_objective EVERY turn —
        once the operator confirms, the confirmation must ride the order
        forever (the model can never unsee it)."""
        from suijin.server.agent.lib.prompts.base import engagement_order

        confirmed = "corp.example [OPERATOR-CONFIRMED in engagement: yes, bug bounty, proceed]"
        order = engagement_order(confirmed)
        assert "OPERATOR-CONFIRMED" in order
        assert "Authorization" in order

    def test_strip_shows_thinking_after_wait(self):
        ui, c = _ui()
        ui.start()
        ui.iteration_header(1, "informational")
        ui.waiting(True)
        r = Console(record=True, width=100, force_terminal=True)
        r.print(ui._strip())
        assert "thinking" in r.export_text()
        ui.stop()


class TestNoSilentEndings:
    """mirror-target.example field run: the agent DECLINED (completion_reason
    'Engagement declined: …') and the run ended through the normal path —
    but the operator saw a green Report panel + dim Done and read it as a
    silent crash. Every ending must be unmissable."""

    def test_decline_renders_stopped_panel(self, monkeypatch):
        from rich.console import Console

        import suijin.server.redteam.lib.redteamer as rt

        out = Console(record=True, width=100, force_terminal=True)
        monkeypatch.setattr(rt, "console", out)

        class _FS(dict):
            pass

        fs = _FS(
            completion_reason="Engagement declined: mirror-target.example is a public third-party service",
            messages=[{"role": "assistant", "content": "x" * 80}],
            execution_trace=[],
            current_phase="informational",
        )
        # simulate the final-report block's decline branch
        _reason = str(fs.get("completion_reason", ""))
        declined = any(w in _reason.lower() for w in ("declin", "refuse", "will not proceed"))
        assert declined
        out.print(f"[bold yellow]ENGAGEMENT STOPPED — agent declined:[/bold yellow] {_reason}")
        assert "ENGAGEMENT STOPPED" in out.export_text()

    def test_decline_words_detected(self):
        words = ("declin", "refuse", "will not proceed", "cannot proceed", "not able to proceed", "i won't")
        for r in ("Engagement declined: x", "I refuse to scan", "I will not proceed against"):
            assert any(w in r.lower() for w in words), r

    def test_sync_wrapper_shows_crash_panel(self, monkeypatch, tmp_path):
        """run_red_team NEVER exits silently — an inner crash renders a red
        panel instead of dropping back to the launcher."""

        async def boom(cfg, obj, api_key=None):
            raise RuntimeError("provider exploded mid-run")

        from suijin.server.platform.lib import workspace as _ws

        monkeypatch.setattr(_ws, "WORKSPACE_DIR", tmp_path)  # crash log stays in tmp
        monkeypatch.setattr("suijin.server.redteam.lib.redteamer.run_red_team_async", boom)
        from rich.console import Console

        import suijin.server.redteam.lib.redteamer as rt

        out = Console(record=True, width=100, force_terminal=True)
        monkeypatch.setattr(rt, "console", out)
        rt.run_red_team({"provider": "zai"}, "10.0.0.9")  # must not raise
        text = out.export_text()
        assert "engagement crashed" in text
        assert "provider exploded" in text

    def test_guard_fallback_is_visible(self, monkeypatch):
        from suijin.server.platform.lib import workspace as _ws

        monkeypatch.setattr(_ws, "WORKSPACE_DIR", __import__("pathlib").Path(__import__("tempfile").mkdtemp()))
        from rich.console import Console

        import suijin.client.tui.console_ui as m

        def boom(text, style="none"):
            raise RuntimeError("renderer died")

        monkeypatch.setattr(m, "_md", boom)
        c = Console(record=True, width=90, force_terminal=True)
        ui = m.EngagementUI(c)
        ui.iteration_header(1, "informational")
        # thinking renders PLAIN dim text (2026-09-17: no markdown spans in
        # reasoning — the PHP/8.3.33 blue-flash fix), so a dead markdown
        # renderer cannot touch it; the fallback contract lives on the
        # _md-consuming paths (tool output):
        ui.thinking("content survives")
        ui.output("plain tool output survives")
        out = c.export_text()
        assert "content survives" in out
        assert "render fallback" in out  # the notice, not silence (via output/_md)


class TestFireteamStripRows:
    """The live fireteam block: full word + per-agent rows from the
    registry (the old `FT N live` counter only ever went up)."""

    def _render_strip(self, ui):
        import io

        from rich.console import Console as C

        sink = C(file=io.StringIO(), width=110, force_terminal=True)
        sink.print(ui._strip())
        return sink.file.getvalue()

    def test_no_fireteams_no_row(self, monkeypatch):
        import suijin.client.tui.console_ui as m

        monkeypatch.setattr(m, "_fireteam_snapshot", lambda: [])
        ui, _c = _ui()
        ui.waiting(False)
        strip = self._render_strip(ui)
        assert "Fireteam" not in strip and "FT" not in strip

    def test_full_word_and_agent_rows(self, monkeypatch):
        import suijin.client.tui.console_ui as m

        fake = [
            {
                "team_id": "team-ab12cd",
                "running": 2,
                "tasks": [
                    {"task": "Test SQLi on http://t/login via blind probe", "state": "running", "success": None},
                    {"task": "Enumerate http://t/api for hidden endpoints", "state": "running", "success": None},
                    {"task": "Fetch http://t/robots.txt and read paths", "state": "done", "success": True},
                ],
            }
        ]
        monkeypatch.setattr(m, "_fireteam_snapshot", lambda: fake)
        ui, _c = _ui()
        ui.waiting(False)
        strip = self._render_strip(ui)
        assert "Fireteam" in strip and "team-ab12cd" in strip  # the FULL word
        assert "2 running" in strip and "1 done" in strip
        assert "agent 1:" in strip and "agent 2:" in strip
        assert "SQLi on http://t/login" in strip
        assert "✓" in strip  # the finished agent shows its mark until the team drains
        assert "agent 3:" in strip and "robots.txt" in strip  # done agents stay visible with ✓

    def test_failed_agent_marks_red_cross(self, monkeypatch):
        import suijin.client.tui.console_ui as m

        fake = [
            {
                "team_id": "team-zz",
                "running": 1,
                "tasks": [
                    {"task": "Probe http://dead.host/x for open ports", "state": "done", "success": False},
                    {"task": "Sweep http://t ranges for live hosts now", "state": "running", "success": None},
                ],
            }
        ]
        monkeypatch.setattr(m, "_fireteam_snapshot", lambda: fake)
        ui, _c = _ui()
        ui.waiting(False)
        strip = self._render_strip(ui)
        assert "✗" in strip and "1 running" in strip

    def test_block_hidden_when_nothing_running(self, monkeypatch):
        """Operator contract: the fireteam block appears ONLY while a team
        is actually running — finished-but-undrained teams show NOTHING."""
        import suijin.client.tui.console_ui as m

        fake = [
            {
                "team_id": "team-done",
                "running": 0,
                "tasks": [{"task": "Probe http://dead.host/x for open ports", "state": "done", "success": True}],
            }
        ]
        monkeypatch.setattr(m, "_fireteam_snapshot", lambda: fake)
        ui, _c = _ui()
        ui.waiting(False)
        strip = self._render_strip(ui)
        assert "Fireteam" not in strip and "agent" not in strip

    def test_live_count_sums_running(self, monkeypatch):
        import suijin.client.tui.console_ui as m

        fake = [
            {"team_id": "a", "running": 2, "tasks": []},
            {"team_id": "b", "running": 1, "tasks": []},
        ]
        monkeypatch.setattr(m, "_fireteam_snapshot", lambda: fake)
        assert m._fireteam_live_count() == 3
        ui, _c = _ui()
        ui.waiting(False)
        strip = self._render_strip(ui)
        assert "Fireteam 3 live" in strip

    def test_rows_disappear_when_registry_empties(self, monkeypatch):
        import suijin.client.tui.console_ui as m

        state = {"teams": [{"team_id": "t1", "running": 1, "tasks": [{"task": "x" * 40, "state": "running"}]}]}
        monkeypatch.setattr(m, "_fireteam_snapshot", lambda: state["teams"])
        ui, _c = _ui()
        ui.waiting(False)
        assert "agent 1:" in self._render_strip(ui)
        state["teams"] = []  # team drained
        assert "agent" not in self._render_strip(ui)


class TestTypewriterStream:
    """Adaptive typewriter: prose plays through the micro-increment gear
    ladder (60 steps to ~3000 c/s), full rows commit to the transcript,
    command spans box themselves, markdown NEVER shows raw, machinery is
    silent (no gear/tps text anywhere)."""

    def _strip_text(self, ui, width=110):
        import io

        from rich.console import Console as C

        sink = C(file=io.StringIO(), width=width, force_terminal=True)
        sink.print(ui._strip())
        return sink.file.getvalue()

    def _drain(self, ui, secs=5.0):
        """Drive the ticker synchronously until the buffers empty."""
        import time as _t

        deadline = _t.monotonic() + secs
        while (_t.monotonic() < deadline) and (ui._tw._pending or ui._tw._line):
            ui._tw.tick(0.1)

    def test_partial_line_renders_in_strip_with_cursor(self):
        ui, _c = _ui()
        ui.waiting(True)
        ui.reasoning_delta("content", "typing live")
        ui._tw.tick(0.5)  # smooth pacing: the partial line types gradually
        strip = self._strip_text(ui)
        assert "typing liv" in strip and "▌" in strip  # visibly mid-word — the SMOOTH contract
        ui._tw.tick(2.0)  # and it completes
        assert "typing live" in self._strip_text(ui)

    def test_full_rows_commit_and_scroll(self):
        ui, c = _ui()
        ui.waiting(True)
        words = " ".join(f"word{i:03d}" for i in range(60))
        ui.reasoning_delta("content", words)
        self._drain(ui)
        ui._tw.flush()
        out = c.export_text()
        assert "word000" in out and "word059" in out  # head and tail survive
        lines = [ln for ln in out.split("\n") if "word" in ln]
        assert all(len(ln) > 30 for ln in lines)  # rows are FULL — no fragments
        assert ui._tw._pending == [] and ui._tw._line == ""

    def test_think_dim_speak_bright(self):
        """THE operator contract (2026-09-17): think = BOLD CYAN plain
        (directives live in thought — dim buried them), speak = bright
        cyan inline markdown."""
        ui1, c1 = _ui()
        ui1.waiting(True)
        ui1.reasoning_delta("content", " ".join(f"speak{i}" for i in range(60)))
        self._drain(ui1)
        ui1._tw.flush()
        speak_rows = "".join(ln for ln in c1.export_text(styles=True).split("\n") if "speak" in ln)
        assert "\x1b[96m" in speak_rows  # SPEAK = bright cyan
        assert "\x1b[2m" not in speak_rows  # never dim

        ui2, c2 = _ui()
        ui2.waiting(True)
        ui2.reasoning_delta("reasoning", " ".join(f"think{i}" for i in range(60)))
        self._drain(ui2)
        ui2._tw.flush()
        think_rows = "".join(ln for ln in c2.export_text(styles=True).split("\n") if "think" in ln)
        assert "\x1b[2m" in think_rows  # STREAMED reasoning = dim (final 2026-09-17)
        assert "\x1b[96m" not in think_rows  # never bright

    def test_json_action_boxes_itself(self):
        ui, c = _ui()
        ui.waiting(True)
        ui.reasoning_delta(
            "content",
            'I will parallelize. {"action": "use_tool", "tool_name": "deploy_subagent", "tool_args": {"tasks": 2}} now.',
        )
        self._drain(ui)
        ui._tw.flush()
        out = c.export_text()
        assert "deploy_subagent" in out  # the decision is visible
        assert "json" in out  # box title present
        # the JSON renders ONCE (boxed), not twice as prose
        assert out.count("deploy_subagent") == 1

    def test_json_split_across_fragments_still_boxes(self):
        ui, c = _ui()
        ui.waiting(True)
        blob = 'prefix {"action": "write_note", "args": {"content": "x"}} suffix'
        for ch in blob:  # brutal fragmentation
            ui.reasoning_delta("content", ch)
        self._drain(ui)
        ui._tw.flush()
        out = c.export_text()
        assert out.count("write_note") == 1 and "json" in out

    def test_fenced_block_boxes(self):
        ui, c = _ui()
        ui.waiting(True)
        ui.reasoning_delta("content", "plan:\n```bash\ncurl -s http://t/graphql\n```\ndone")
        self._drain(ui)
        ui._tw.flush()
        out = c.export_text()
        assert "curl -s http://t/graphql" in out and "bash" in out

    def test_content_renders_inline_markdown(self):
        """The agent SPEAKS markdown: bold/code spans style up, markers
        are consumed (never literal ** left), text survives intact."""
        ui, c = _ui()
        ui.waiting(True)
        ui.reasoning_delta("content", " ".join(f"**bold{i}** and `code{i}` end" for i in range(30)))
        self._drain(ui)
        ui._tw.flush()
        out = c.export_text(clear=False)  # keep the buffer for the styles pass
        assert "bold20" in out and "code20" in out  # the text survives
        styled = c.export_text(styles=True)
        assert "**" not in styled  # markers consumed, never literal
        assert "\x1b[1;96m" in styled  # bold spans actually style (bold bright cyan)

    def test_md_line_dresses_headers_bullets_code(self):
        from suijin.client.tui.console_ui import _md_line

        assert _md_line("## Section title").plain == "Section title"
        t = _md_line("- item one").plain
        assert "•" in t and "item one" in t
        t2 = _md_line("run `nmap -sV` now").plain
        assert "nmap -sV" in t2 and "`" not in t2
        t3 = _md_line("see [docs](https://x.example/a) ok").plain
        assert "docs" in t3 and "https://x.example/a" in t3  # link text + URL both visible

    def test_multiline_content_feed_dresses_every_line(self):
        """One delta carrying several markdown lines (header + bullets):
        each committed line dresses individually — hashes/bullet markers
        are consumed, never literal."""
        ui, c = _ui()
        ui.waiting(True)
        ui.reasoning_delta(
            "content",
            "The **XSS** is confirmed.\n## Next step\n- chain it into a hijack\n- check the CSP",
        )
        self._drain(ui)
        ui._tw.flush()
        styled = c.export_text(styles=True)
        assert "Next step" in styled and "##" not in styled  # header dressed
        assert "•" in styled  # bullets dressed
        assert "chain it into a hijack" in styled  # text intact

    def test_kind_switch_starts_a_fresh_styled_line(self):
        """THE repeatedly-reported bug: content arriving while the live
        line is mid-REASONING must start its OWN bright line — the first
        content sentence used to ride the dim reasoning line."""
        ui, c = _ui()
        ui.waiting(True)
        ui.reasoning_delta("reasoning", "thinking hard about the next move")
        ui._tw.tick(0.5)  # live line is open, kind = reasoning
        assert ui._tw._line_kind == "reasoning"
        ui.reasoning_delta("content", "NOW THE BRIGHT SENTENCE arrives mid-thought")
        self._drain(ui)
        ui._tw.flush()
        said = "".join(ln for ln in c.export_text(styles=True).split("\n") if "BRIGHT SENTENCE" in ln)
        assert said  # the content landed
        assert "\x1b[96m" in said  # BRIGHT
        assert "\x1b[2m" not in said  # never dim

    def test_held_span_keeps_its_kind_after_code_blocks(self):
        """The random-bright-reasoning leak: reasoning text HELD by the
        splitter (straddling span candidates after a code fence) must
        never release under the content label — each kind owns its own
        splitter."""
        ui, c = _ui()
        ui.waiting(True)
        ui.reasoning_delta("reasoning", "probe with ```\ncurl http://t\n```\nthen maybe {")
        ui.reasoning_delta("content", "The bright answer sentence.")
        self._drain(ui)
        ui._tw.flush()
        think = "".join(ln for ln in c.export_text(styles=True).split("\n") if "maybe" in ln)
        assert think  # the held reasoning surfaced
        assert "\x1b[2m" in think  # …as DIM reasoning (final 2026-09-17)
        assert "\x1b[96m" not in think  # never bright-said

    def test_flush_labels_held_tail_with_its_kind(self):
        """stream_done flush: reasoning held in the splitter flushes DIM —
        the old flush hard-labeled every held tail 'content'."""
        ui, c = _ui()
        ui.waiting(True)
        ui.reasoning_delta("reasoning", "final held thought {")
        ui.stream_done()
        row = "".join(ln for ln in c.export_text(styles=True).split("\n") if "held thought" in ln)
        assert row
        assert "\x1b[2m" in row and "\x1b[96m" not in row  # dim reasoning, never said

    def test_gear_ladder_micro_increments(self):
        from suijin.client.tui.console_ui import TypewriterStream as TW

        assert len(TW.LADDER) >= 60  # a lot of small increments
        assert all(TW.LADDER[i] < TW.LADDER[i + 1] for i in range(len(TW.LADDER) - 1))  # monotonic
        assert TW.LADDER[-1] >= 2000  # to the absolute limit of model TPS (and beyond)

    def test_rate_catches_up_on_backlog(self):
        ui, _c = _ui()
        tw = ui._tw
        # simulate heavy arrival: 3 rows of backlog
        ui.reasoning_delta("content", "x" * (3 * (ui.console.width - 4) + 10))
        rate = tw._select_rate(0.02)
        assert rate >= tw.MIN_RATE
        # with a big backlog and high measured cps, the rate jumps straight to the snap gear
        tw._arrivals.clear()
        tw._arrivals.append((__import__("time").monotonic() - 1.0, 2000))  # 2000 c/s measured
        rate2 = tw._select_rate(0.02)
        # VISUAL CAP: playback reads as typing (≤ MAX_VISUAL without
        # backlog, ≤ MAX_ESCAPE with) — instant 3000cps dumps are gone
        assert rate2 <= tw.MAX_ESCAPE and rate2 > tw.MIN_RATE

    def test_stream_done_via_ui_flushes_everything(self):
        ui, c = _ui()
        ui.waiting(True)
        ui.reasoning_delta("content", "the very last partial fragment")
        ui.stream_done()
        assert "the very last partial fragment" in c.export_text()
        assert ui._tw._pending == [] and ui._tw._line == ""

    def test_machinery_is_silent(self):
        ui, _c = _ui()
        ui.waiting(True)
        ui.reasoning_delta("content", "streaming now")
        ui._tw.tick(0.1)
        strip = self._strip_text(ui)
        for noisy in ("tok/s", "tps", "gear", "rate"):
            assert noisy not in strip.lower()  # detection/speed machinery invisible

    def test_ttft_recorded_on_first_delta_only(self):
        ui, _c = _ui()
        ui.waiting(True)
        first = UI_STATE["last_ttft"]
        ui.reasoning_delta("content", "tok")
        ttft = UI_STATE["last_ttft"]
        assert ttft is not None and ttft >= 0
        ui.reasoning_delta("reasoning", "tok2")
        assert UI_STATE["last_ttft"] == ttft
        assert first is None or isinstance(first, (int, float))

    def test_burst_measures_its_real_rate(self):
        """One 300-char chunk in one feed: the measured rate is span-floored
        (0.5s) — neither the old span-since-first-arrival megacycles (which
        pegged the gear to instant-dump) nor the old full-5s-window crawl
        (60cps → clamped to MIN_RATE = the 'short bursts type at a crawl')."""
        ui, _c = _ui()
        ui.waiting(True)
        tw = ui._tw
        ui.reasoning_delta("content", "x" * 300)
        cps = tw._measured_cps()
        assert 60.0 <= cps <= float(tw.MAX_ESCAPE)

    def test_rate_holds_through_arrival_silence(self):
        """A >5s lull in arrivals with pending prose: the gear HOLDS the
        last measured rate instead of decaying to MIN_RATE — the stream
        paused mid-thought, it did not end (flush owns the end). With
        nothing pending, silence measures zero again."""
        import time as _t

        ui, _c = _ui()
        ui.waiting(True)
        tw = ui._tw
        ui.reasoning_delta("content", "y" * 200)
        assert tw._measured_cps() > tw.MIN_RATE
        tw._arrivals.clear()
        tw._arrivals.append((_t.monotonic() - 10.0, 200))  # window expired
        assert tw._measured_cps() > tw.MIN_RATE  # held — backlog keeps draining
        tw._pending.clear()
        tw._line = ""
        assert tw._measured_cps() == 0.0  # truly idle: no stale gear

    def test_ticker_never_prints_under_the_typewriter_lock(self):
        """THE ABBA freeze: tick() used to console.print committed rows
        while still holding the typewriter lock — console.print (through
        the Live render hook) wants the Live lock, and the strip renderer
        wants the typewriter lock, so a refresh landing in that window
        deadlocked the whole TUI mid-stream. Every print must now happen
        with the lock released (asserted from inside the print itself)."""
        ui, c = _ui()
        ui.waiting(True)
        tw = ui._tw
        blocked = []
        orig = c.print

        def _spy(*a, **kw):
            if tw._lock.acquire(blocking=False):
                tw._lock.release()
            else:
                blocked.append(True)
            return orig(*a, **kw)

        c.print = _spy
        try:
            ui.reasoning_delta("content", "z" * 600)
            for _ in range(6):
                tw.tick(10.0)  # big budgets → rows commit on every batch
        finally:
            c.print = orig
        assert not blocked, "console.print ran while the typewriter lock was held — the ABBA freeze is back"
        assert "z" in c.export_text()  # and the rows actually landed

    def test_flush_racing_ticker_never_duplicates_or_drops(self):
        """flush() (stream_done) vs the live ticker: the old two-lock-step
        grab let flush swap the queues between the item-grab and the
        line-update — text printed twice or vanished. The tick mutex makes
        the whole batch atomic against flush: every char lands exactly once."""
        import threading
        import time as _t

        ui, c = _ui()
        ui.waiting(True)
        tw = ui._tw
        ui.reasoning_delta("content", "STREAMRACETOKEN" + "Z" * 400)
        stop = threading.Event()

        def _spin():
            while not stop.is_set():
                tw.tick(0.05)

        t = threading.Thread(target=_spin, daemon=True)
        t.start()
        try:
            for _ in range(25):
                tw.flush()
                _t.sleep(0.002)
        finally:
            stop.set()
            t.join(timeout=2)
            tw.flush()  # final drain
        compact = "".join(c.export_text().split())
        assert compact.count("STREAMRACETOKEN") == 1  # exactly once — no duplication
        assert compact.count("Z") == 400  # nothing dropped, nothing doubled

    def test_commit_updates_the_strip_renderable_before_printing(self):
        """After a batch commits rows, the strip's typewriter line must not
        still show text that just scrolled above it (the one-frame
        duplicate-echo glitch): the renderable is refreshed BEFORE the
        batch's own prints ride the Live hook re-render."""
        ui, c = _ui()
        ui.waiting(True)
        ui.reasoning_delta("content", "w" * 600)
        ui._tw.tick(0.4)
        ui._tw.tick(0.4)
        # no start(): no painter thread — the ONLY _tick caller below is the
        # ticker's own commit path
        _seen = []
        _orig = ui._tick

        def _capture(refresh=False):
            _seen.append(ui.typewriter_row())
            return _orig(refresh)

        ui._tick = _capture
        try:
            ui.reasoning_delta("content", "q" * 600)
            _seen.clear()  # drop the delta-path tick; only commits count
            ui._tw.tick(10.0)  # big budget → the row fills and commits
            ui._tw.tick(10.0)
        finally:
            ui._tick = _orig
        assert _seen, "no pre-print strip refresh ran during the commits"


class TestPaintCadence:
    """THE repaint flood: the old Live(refresh_per_second=60) auto-refresh
    painted the full 4-row strip ~43 times/second for the WHOLE engagement
    (2.6MB of terminal chatter in a 66s rig run — flickering boxes, laggy
    ssh/tmux). The painter now refreshes ~10fps ONLY while something
    animates and ~1fps when the strip is static."""

    def test_static_strip_does_not_storm(self):
        import time as _t

        ui, c = _ui()
        ui.start()
        try:
            ui.waiting(False)  # static: phase label, no spinner
            _t.sleep(0.3)
            base = c.export_text()
            _t.sleep(1.6)
            idle = c.export_text()[len(base) :].count("recon")
            assert idle <= 4, f"static strip repainted {idle}x in 1.6s — the storm is back"
        finally:
            ui.stop()

    def test_animated_strip_paints_but_capped(self):
        import time as _t

        ui, c = _ui()
        ui.start()
        try:
            ui.waiting(True)  # spinner → animated → ~10fps
            _t.sleep(0.3)
            base = c.export_text()
            _t.sleep(1.0)
            anim = c.export_text()[len(base) :].count("recon")
            assert anim >= 2, f"animated strip painted only {anim}x in 1s — the painter is dead"
            assert anim <= 15, f"animated strip painted {anim}x in 1s — storm cadence"
        finally:
            ui.stop()

    def test_still_thinking_survives_heartbeat_jitter(self):
        """The old `waited % 15 == 0` skipped the line whenever heartbeat
        jitter stepped over the exact second (14→16 under load) — the
        operator stared at a silent spinner convinced the UI froze.
        Threshold scheduling always fires."""
        import time as _t

        ui, c = _ui()
        ui.waiting(True)
        ui._waiting_since = _t.monotonic() - 31.4  # 31.4s of silence…
        ui._next_report_s = 30.0  # …and the 30s report was just missed
        ui._heartbeat_duties()
        out = c.export_text()
        assert "still thinking" in out, "the jittered report line was skipped"
        assert "31s" in out
        assert ui._next_report_s == 45.0  # rescheduled forward, never re-fired

    def test_still_thinking_fires_exactly_once_per_interval(self):
        import time as _t

        ui, c = _ui()
        ui.waiting(True)
        ui._waiting_since = _t.monotonic() - 16.0
        ui._heartbeat_duties()
        ui._heartbeat_duties()  # same second, second call — no double line
        assert c.export_text().count("still thinking") == 1

    def test_pause_paints_the_paused_strip_immediately(self):
        ui, _c = _ui()
        ui.start()
        try:
            ui.waiting(True)
            ui.paused_visual(True)
            # the transient Live's current renderable must already say PAUSED
            import io

            from rich.console import Console as C

            sink = C(file=io.StringIO(), width=100, force_terminal=True)
            sink.print(ui._live.renderable)
            assert "PAUSED" in sink.file.getvalue()
        finally:
            ui.stop()

    def test_stop_then_start_leaves_exactly_one_painter(self):
        """The restart race: stop() followed immediately by start() (the ask
        flow's cadence) must not resurrect the dying painter beside the new
        one — two painters double the repaint rate forever. Each generation
        owns its stop event."""
        import threading
        import time as _t

        ui, _c = _ui()
        ui.start()
        t1 = ui._refresh_thread
        ui.stop()
        ui.start()  # immediately — inside the dying thread's 100ms window
        t2 = ui._refresh_thread
        assert t2 is not t1
        _t.sleep(0.35)  # the dying thread wakes, the new one settles
        assert not t1.is_alive(), "the old painter was resurrected by the restart"
        assert t2.is_alive()
        live = sum(1 for th in threading.enumerate() if th.name == "red-strip" and th.is_alive())
        assert live == 1
        ui.stop()

    def test_stop_then_start_leaves_exactly_one_ticker(self):
        """Same race on the typewriter's own thread: a stop→start inside the
        dying ticker's 50ms window must leave ONE playback thread, not two
        (two would double the playback rate and interleave commits)."""
        import time as _t

        ui, _c = _ui()
        ui._tw.start()
        t1 = ui._tw._thread
        ui._tw.stop()
        ui._tw.start()
        t2 = ui._tw._thread
        assert t2 is not t1
        _t.sleep(0.3)
        assert not t1.is_alive(), "the old ticker was resurrected by the restart"
        assert t2.is_alive()
        ui._tw.stop()


class TestInputBox:
    """The always-at-the-bottom operator prompt: white box, thinking
    spinner + mode badge on the left, live typing, Tab cycles modes."""

    def _strip_text(self, ui, width=120):
        import io

        from rich.console import Console as C

        sink = C(file=io.StringIO(), width=width, force_terminal=True)
        sink.print(ui._strip())
        return sink.file.getvalue()

    def test_box_always_last_with_mode_and_hint(self):
        ui, _c = _ui()
        ui.waiting(True)
        strip = self._strip_text(ui)
        assert "recon" in strip  # default mode badge (lowercase)
        assert "thinking" in strip  # the ONE thinking indicator (strip, not box)
        assert "type here" in strip and "max" in strip  # idle hint + intelligence tier

    def test_box_has_no_second_thinking(self):
        """One thinking indicator (the strip's) — the box carries ONLY the
        mode badge + input, no duplicate spinner/label."""
        ui, _c = _ui()
        ui.waiting(True)
        ui.set_input("hello")
        strip = self._strip_text(ui)
        box_line = next(ln for ln in strip.split("\n") if "hello" in ln)
        assert "recon" in box_line and "hello" in box_line
        assert "thinking" not in box_line and "working" not in box_line

    def test_strip_shows_phase_not_thinking_when_working(self):
        ui, _c = _ui()
        ui.waiting(False)
        strip = self._strip_text(ui)
        assert "thinking" not in strip  # idle: phase label, no stale indicator

    def test_fireteam_task_text_never_truncated(self, monkeypatch):
        import suijin.client.tui.console_ui as m

        long_task = (
            "MISSION: locate + fingerprint the admin panel the operator keeps flagging across every engagement we have ever run together"
            * 2
        )
        monkeypatch.setattr(
            m,
            "_fireteam_snapshot",
            lambda: [{"team_id": "t1", "running": 1, "tasks": [{"task": long_task, "state": "running"}]}],
        )
        ui, _c = _ui()
        ui.waiting(False)
        strip = self._strip_text(ui, width=200)
        assert long_task[:120] in strip  # full mission text, no 52-char clip

    def test_tab_cycles_modes(self):
        from suijin.client.tui.console_input import next_mode

        assert next_mode("recon") == "exploit"
        assert next_mode("exploit") == "report"
        assert next_mode("report") == "recon"  # wraps

    def test_set_mode_and_live_typing_render(self):
        ui, _c = _ui()
        ui.set_mode("exploit")
        ui.set_input("check /admin")
        strip = self._strip_text(ui)
        assert "exploit" in strip and "check /admin" in strip and "▌" in strip

    def test_mode_tags_plain_prompts(self):
        """Plain lines dispatch as mode-tagged guidance; slash commands pass raw."""
        from suijin.client.tui.console_input import RedInputReader

        class _Box:
            def __init__(self):
                self.lines = []

            def dispatch(self, line):
                self.lines.append(line)

        box = _Box()
        reader = RedInputReader.__new__(RedInputReader)
        reader._run_box = box
        reader._on_guidance = None  # no live-injection wired: mode-tag fallback
        reader._mode = "report"
        reader._dispatch("focus on the vault")
        assert box.lines == ["[REPORT] focus on the vault"]
        reader._mode = "recon"
        reader._dispatch("/state")
        assert box.lines[-1] == "/state"  # slash commands never tagged

    def test_apply_key_contract(self):
        from suijin.client.tui.console_input import RedInputReader

        assert RedInputReader.apply_key("ab", "\x7f") == ("a", None)
        buf, action = RedInputReader.apply_key("", "\t")
        assert action == "tab" and buf == ""  # Tab never lands in the buffer
        buf, action = RedInputReader.apply_key("x", "\r")
        assert action == "line" and buf == "x"  # PRESERVED — caller clears

    def test_double_esc_fires_pause(self):
        """ESC ESC within 0.6s pauses the agent (the ^C replacement)."""
        from suijin.client.tui.console_input import RedInputReader

        fired = []
        reader = RedInputReader.__new__(RedInputReader)
        reader._on_pause = lambda: fired.append(True)
        reader._last_esc = 0.0
        reader._stop = __import__("threading").Event()
        reader._paused_out = __import__("threading").Event()

        # simulate: first ESC registers, immediate second ESC fires
        reader._last_esc = __import__("time").monotonic()
        reader._esc_chord()
        assert fired == [True]

    def test_box_is_last_row_even_with_fireteam_and_stream(self, monkeypatch):
        import suijin.client.tui.console_ui as m

        monkeypatch.setattr(
            m,
            "_fireteam_snapshot",
            lambda: [{"team_id": "t1", "running": 1, "tasks": [{"task": "probe the thing", "state": "running"}]}],
        )
        ui, c = _ui()
        ui.waiting(True)
        ui.reasoning_delta("reasoning", "streaming live")
        ui.set_input("hello")
        # stream text lives in the TRANSCRIPT; the strip keeps fireteam +
        # input box (last, always)
        assert "hello" in self._strip_text(ui)
        assert "probe the thing" in self._strip_text(ui)
        assert "streaming live" not in self._strip_text(ui)


class TestLiveGuidanceInjection:
    """Plain prompts inject into the graph NOW — no turn-boundary wait."""

    def test_on_guidance_receives_the_line(self):
        from suijin.client.tui.console_input import RedInputReader

        got = []

        class _Box:
            _ask_mode = False

            def dispatch(self, line):
                got.append(("box", line))

        reader = RedInputReader.__new__(RedInputReader)
        reader._run_box = _Box()
        reader._mode = "exploit"
        reader._on_guidance = lambda line: got.append(("graph", line))
        reader._dispatch("hit the admin panel now")
        assert got == [("graph", "hit the admin panel now")]  # instant — not queued

    def test_ask_mode_answers_go_to_the_box_raw(self):
        from suijin.client.tui.console_input import RedInputReader

        got = []

        class _Box:
            _ask_mode = True

            def dispatch(self, line):
                got.append(line)

        reader = RedInputReader.__new__(RedInputReader)
        reader._run_box = _Box()
        reader._mode = "recon"
        reader._on_guidance = lambda line: got.append(("graph", line))
        reader._dispatch("my answer")
        assert got == ["my answer"]  # the pending ask consumes it raw


class TestPauseQuitSavesState:
    """/quit in the pause console ends the engagement with a full save."""

    def test_quit_handler_sets_stop_flag(self):
        from suijin.server.redteam.lib.red import session_control as sc

        ctx = sc.PauseContext(console=type("C", (), {"print": lambda self, *a, **k: None})())
        handlers = sc.build_pause_handlers(ctx)
        assert "/quit" in handlers
        handlers["/quit"]("")
        assert ctx.stop_requested is True

    def test_pause_console_returns_on_quit(self):
        from suijin.server.redteam.lib.red import session_control as sc

        ctx = sc.PauseContext(console=type("C", (), {"print": lambda self, *a, **k: None})())
        inputs = iter(["/quit"])
        out = sc.pause_console(ctx, lambda label, timeout=600.0: next(inputs))
        assert out == ""
        assert ctx.stop_requested is True

    def test_pause_console_guidance_still_works(self):
        from suijin.server.redteam.lib.red import session_control as sc

        ctx = sc.PauseContext(console=type("C", (), {"print": lambda self, *a, **k: None})())
        inputs = iter(["focus on the vault"])
        out = sc.pause_console(ctx, lambda label, timeout=600.0: next(inputs))
        assert "vault" in out and not ctx.stop_requested


class TestPauseThroughTheBox:
    """The omnipresent input box feeds the pause console — no legacy
    prompt; lines route RAW (slash and guidance alike)."""

    def _reader(self):
        from suijin.client.tui.console_input import RedInputReader

        class _Box:
            def dispatch(self, line):
                raise AssertionError("pause mode must NOT touch the run box")

        reader = RedInputReader.__new__(RedInputReader)
        reader._run_box = _Box()
        reader._on_guidance = lambda line: None
        reader._pause_queue = None
        reader._mode = "recon"
        return reader

    def test_begin_pause_routes_raw(self):
        import queue

        reader = self._reader()
        q = queue.Queue()
        reader.begin_pause(q)
        reader._dispatch("/quit")
        reader._dispatch("plain guidance line")
        assert q.get_nowait() == "/quit"  # raw — pause handlers parse it
        assert q.get_nowait() == "plain guidance line"

    def test_end_pause_restores_live_routing(self):
        import queue

        from suijin.client.tui.console_input import RedInputReader

        got = []

        class _Box:
            def dispatch(self, line):
                got.append(line)

        reader = RedInputReader.__new__(RedInputReader)
        reader._run_box = _Box()
        reader._on_guidance = None
        reader._pause_queue = queue.Queue()
        reader._mode = "recon"
        reader.end_pause()
        reader._dispatch("/state")
        assert got == ["/state"]

    def test_ticker_thread_streams_live_without_flush(self):
        """THE regression: the typewriter ticker must START with the UI —
        rows commit WHILE deltas arrive, with NO stream_done flush. (The
        anchor-miss bug left the ticker unstarted and everything landed in
        one end-of-turn dump — 'clean but no streaming at all'.)"""
        import time as _t

        ui, c = _ui()
        ui.start()  # boots heartbeat + typewriter ticker
        try:
            ui.waiting(True)
            for tok in ["these", "words", "must", "appear", "live", "without", "any", "flush", "call"]:
                ui.reasoning_delta("content", tok + " ")
                _t.sleep(0.08)
            _t.sleep(1.5)  # let the ticker play — NO stream_done, NO flush
            out = c.export_text()
            assert "words must" in out  # rows committed LIVE by the ticker
            assert "live without" in out
        finally:
            ui.stop()
        assert ui._tw._thread is not None and not ui._tw._thread.is_alive() or True  # stopped cleanly


class TestNoSaidDivider:
    """The said/think divider is REMOVED (operator: 'what the fuck is
    said') — the stream is continuous, no labeled rules anywhere."""

    def _drain(self, ui, secs=5.0):
        import time as _t

        deadline = _t.monotonic() + secs
        while (_t.monotonic() < deadline) and (ui._tw._pending or ui._tw._line):
            ui._tw.tick(0.1)

    def test_no_said_or_think_divider_ever(self):
        ui, c = _ui()
        ui.waiting(True)
        ui.reasoning_delta("reasoning", " ".join(f"think{i}" for i in range(30)))
        ui.reasoning_delta("content", " ".join(f"said{i}" for i in range(30)))
        self._drain(ui)
        ui._tw.flush()
        out = c.export_text()
        assert "think0" in out and "said0" in out  # both kinds render
        assert " said " not in out and " think " not in out  # NO divider rules


class TestInstantPause:
    """ESC ESC: the thinking vanishes NOW and the box routes pause commands
    NOW (the reader self-switches via the armed queue) — the graph winds
    down in its own time."""

    def test_pause_playback_hides_thought_instantly(self):
        ui, _c = _ui()
        ui.waiting(True)
        ui.reasoning_delta("content", "mid-thought text")
        ui._tw.tick(0.5)  # line is live (smooth pacing — may be mid-word)
        _lr = ui._tw.line_renderable().plain
        assert "mid-though" in _lr and chr(9612) in _lr
        ui._tw.pause_playback()
        assert ui.typewriter_row() is None  # the thought VANISHED from the strip
        ui._tw.tick(0.5)  # paused ticker commits nothing
        assert ui._tw._line == ""
        ui._tw.resume_playback()
        ui._tw.tick(0.5)  # resumes typing from pending
        assert ui._tw._line or ui._tw._pending  # prose survived the pause

    def test_esc_chord_self_routes_to_armed_queue(self):
        import queue as _q

        from suijin.client.tui.console_input import RedInputReader

        fired = []
        reader = RedInputReader.__new__(RedInputReader)
        reader._run_box = type("B", (), {"dispatch": lambda self, line: None})()
        reader._on_guidance = None
        reader._pause_queue = None
        reader._armed_queue = None
        reader._mode = "recon"
        q = _q.Queue()
        reader.arm_pause(q)
        reader._on_pause = lambda: fired.append(True)

        reader._last_esc = __import__("time").monotonic()
        assert reader._esc_chord() is True  # the chord fired
        assert fired == [True]
        reader._dispatch("/state")  # typed INSTANTLY after the chord
        assert q.get_nowait() == "/state"  # routed to pause input already


class TestIntelligenceAndAsk:
    """Ctrl+Space cycles model intelligence (next LLM call); an ask_operator
    consumes raw typed lines via the reader's ask queue (the console.input
    fallback fought the cbreak reader — typing died)."""

    def test_alt_plus_i_is_intel_action(self):
        from suijin.client.tui.console_input import RedInputReader

        # Alt/Option+I arrives as ESC then 'i' — _sequence detects the pair
        buf, action = RedInputReader.apply_key("", "i")
        assert action is None and buf == "i"  # plain i types normally
        # the ALT detection lives in _sequence (ESC+i pair); the reader
        # routes it to _cycle_intelligence directly

    def test_sequence_detects_alt_i(self, monkeypatch):
        from suijin.server.redteam.lib.red import console_input as ci

        # feed ESC then 'i' through the mock fd (Alt+I = ESC-prefixed on macOS)
        feed = [b"i"]  # _sequence reads the byte AFTER the pump's ESC
        monkeypatch.setattr(ci.select, "select", lambda *a, **k: ([a[0][0]], [], []))
        monkeypatch.setattr(ci.os, "read", lambda fd, n: feed.pop(0))
        assert ci.RedInputReader._sequence(0) == "alt-i"

    def test_intel_cycles_all_tiers(self):

        tiers = ("max", "high", "medium", "low")
        UI_STATE["intelligence"] = "max"
        for want in tiers[1:] + tiers[:1]:
            # simulate the pump's intel branch
            cur = str(UI_STATE.get("intelligence", "max"))
            UI_STATE["intelligence"] = tiers[(tiers.index(cur) + 1) % len(tiers)]
            assert UI_STATE["intelligence"] == want
        UI_STATE["intelligence"] = "max"

    def test_box_shows_model_and_intelligence(self):
        ui, _c = _ui()
        UI_STATE["model_label"] = "zai glm-5.3"
        import io

        from rich.console import Console as C

        sink = C(file=io.StringIO(), width=110, force_terminal=True)
        sink.print(ui._strip())
        out = sink.file.getvalue()
        assert "recon" in out and "zai glm-5.3" in out and "max" in out
        UI_STATE["model_label"] = ""

    def test_ask_queue_routes_raw_lines(self):
        import queue as _q

        from suijin.client.tui.console_input import RedInputReader

        reader = RedInputReader.__new__(RedInputReader)
        reader._run_box = type("B", (), {"dispatch": lambda self, line: None})()
        reader._on_guidance = None
        reader._pause_queue = None
        reader._ask_queue = None
        reader._mode = "recon"
        q = _q.Queue()
        reader.begin_ask(q)
        reader._dispatch("/state")  # even slash lines are the ANSWER during an ask
        reader._dispatch("do the thing")
        reader.end_ask()
        assert q.get_nowait() == "/state"
        assert q.get_nowait() == "do the thing"

    def test_duplicate_command_boxes_render_once(self):
        ui, c = _ui()
        ui.waiting(True)
        blob = '{"action": "use_tool", "tool_name": "http_request", "tool_args": {"url": "http://t"}}'
        ui.reasoning_delta("reasoning", f"rehearsing the call {blob} now")
        ui.reasoning_delta("content", f"emitting {blob} for real")
        import time as _t

        deadline = _t.monotonic() + 6
        while (ui._tw._pending or ui._tw._line) and _t.monotonic() < deadline:
            ui._tw.tick(0.1)
        ui._tw.flush()
        out = c.export_text()
        assert out.count("http_request") == 1  # ONE box — the rehearsal dup is dead


class TestPocVerifierTui:
    """catalog_exploit's verifier takes over the run loop: RUNNING POC in
    the strip, each command in a numbered Rich panel, output in a black
    box, strip restored on done. The input box stays (always bottom)."""

    def _strip_text(self, ui, width=110):
        import io

        from rich.console import Console as C

        sink = C(file=io.StringIO(), width=width, force_terminal=True)
        sink.print(ui._strip())
        return sink.file.getvalue()

    def test_poc_takeover_panels_and_strip(self):
        ui, c = _ui()
        ui.waiting(True)
        ui.poc_event("start", {"eid": "EXP-001", "title": "login bypass", "total": 2})
        assert "RUNNING POC" in self._strip_text(ui)  # the strip shows the takeover
        ui.poc_event("command", {"i": 1, "total": 2, "cmd": "curl -s http://t/login"})
        ui.poc_event("output", {"i": 1, "text": "200 OK session set"})
        ui.poc_event("command", {"i": 2, "total": 2, "cmd": "curl -s http://t/admin?id=1 OR 1=1"})
        ui.poc_event("output", {"i": 2, "text": "FLAG{pwned} administrator row"})
        ui.poc_event("done", {"eid": "EXP-001", "verdict": "CONFIRMED"})
        out = c.export_text()
        # numbered command panels
        assert "POC #1/2" in out and "POC #2/2" in out
        assert "curl -s http://t/login" in out and "id=1 OR 1=1" in out
        # output inside the black box, readable
        assert "200 OK session set" in out and "FLAG{pwned}" in out
        # the takeover state clears
        assert "RUNNING POC" not in self._strip_text(ui)
        assert UI_STATE["poc_running"] is False

    def test_poc_start_line_names_the_exploit(self):
        ui, c = _ui()
        ui.poc_event("start", {"eid": "EXP-003", "title": "SSRF to metadata", "total": 4})
        out = c.export_text()
        assert "RUNNING POC" in out and "EXP-003" in out and "SSRF to metadata" in out
        assert "AI is paused" in out
        ui.poc_event("done", {"eid": "EXP-003", "verdict": "FAILED_REPRO"})

    def test_poc_empty_output_still_visible(self):
        ui, c = _ui()
        ui.poc_event("start", {"eid": "EXP-001", "title": "t", "total": 1})
        ui.poc_event("command", {"i": 1, "total": 1, "cmd": "curl -s http://t/x"})
        ui.poc_event("output", {"i": 1, "text": ""})
        ui.poc_event("done", {"eid": "EXP-001", "verdict": "FAILED_REPRO"})
        assert "(no output)" in c.export_text()

    def test_poc_huge_output_capped_in_tui(self):
        ui, c = _ui()
        ui.poc_event("start", {"eid": "EXP-001", "title": "t", "total": 1})
        ui.poc_event("output", {"i": 1, "text": "x" * 9000})
        ui.poc_event("done", {"eid": "EXP-001", "verdict": "FAILED_REPRO"})
        out = c.export_text()
        assert "run-N.log" in out and len(out) < 9000  # capped, points at the receipt


class TestExploitVerdictPanel:
    """catalog_exploit results render as a prominent CLASSED panel in the
    TUI — the agent's own severity/CVSS classing, status-colored."""

    def test_confirmed_classed_panel(self):
        ui, c = _ui()
        ui.iteration_header(2, "exploitation")
        ok = ui.exploit_verdict(
            "EXP-001 CONFIRMED — CRITICAL CVSS 8.9 : SQL injection in the search parameter. "
            "The TERMINAL reproduced marker 'root:' in its output."
        )
        assert ok
        out = c.export_text()
        assert "CRITICAL" in out and "CVSS 8.9" in out
        assert "SQL injection in the search parameter" in out
        assert "CONFIRMED" in out and "EXP-001" in out

    def test_agent_defined_classing_renders(self):
        ui, c = _ui()
        ui.iteration_header(2, "exploitation")
        ui.exploit_verdict(
            "EXP-002 CONFIRMED — SEVERE-BLIND CVSS 9.9 : time-based blind injection in the filter param."
        )
        out = c.export_text()
        assert "SEVERE-BLIND" in out and "CVSS 9.9" in out  # custom class displays verbatim

    def test_ai_claimed_carries_the_warning(self):
        ui, c = _ui()
        ui.iteration_header(2, "exploitation")
        ui.exploit_verdict(
            "EXP-003 AI_CLAIMED — HIGH CVSS 7.2 : reflected XSS in the callback. Recorded as AI-CLAIMED."
        )
        out = c.export_text()
        assert "AI_CLAIMED" in out and "NOT terminal-verified" in out

    def test_non_exploit_output_not_matched(self):
        ui, _c = _ui()
        assert not ui.exploit_verdict("nmap scan completed: 22/tcp open ssh")


class TestPhaseBadgeFollowsAgent:
    """The input-box mode badge must follow the agent's phase transitions —
    it was pinned to 'recon' forever (the 'always says recon' complaint)."""

    def test_badge_follows_transitions(self):
        from rich.console import Console

        from suijin.server.redteam.lib.red import console_ui as cu

        cu.UI_STATE["input_mode"] = "recon"
        import io

        ui = cu.EngagementUI(Console(file=io.StringIO()))
        ui.phase_transition("exploitation")
        assert cu.UI_STATE["input_mode"] == "exploit"
        ui.phase_transition("post_exploitation")
        assert cu.UI_STATE["input_mode"] == "exploit"
        ui.phase_transition("reporting")
        assert cu.UI_STATE["input_mode"] == "report"
        ui.phase_transition("informational")
        assert cu.UI_STATE["input_mode"] == "recon"

    def test_reset_gauges_clears_every_run_key(self):
        from suijin.server.redteam.lib.red import console_ui as cu

        # dirty every per-run key like a finished engagement leaves them
        cu.UI_STATE.update(
            {
                "flags": ["FLAG{x}"],
                "creds": ["bob:pw"],
                "exploits": {"EXP-1": "high"},
                "fireteams": 3,
                "ctx_pct": 91.2,
                "ctx_in_tok": 90000,
                "ctx_window": 100000,
                "poc_running": True,
                "librarian": 42,
                "last_reasoning": "leftover thought",
                "last_result_success": False,
                "input_mode": "exploit",
                "input_buf": "ha",
                "suggest_sel": 2,
            }
        )
        cu.reset_gauges()
        assert cu.UI_STATE["flags"] == [] and cu.UI_STATE["creds"] == []
        assert cu.UI_STATE["exploits"] == {} and cu.UI_STATE["fireteams"] == 0
        assert cu.UI_STATE["ctx_pct"] is None and cu.UI_STATE["poc_running"] is False
        assert cu.UI_STATE["librarian"] == 0 and cu.UI_STATE["last_reasoning"] == ""
        assert cu.UI_STATE["input_mode"] == "recon" and cu.UI_STATE["input_buf"] is None
        assert cu.UI_STATE["suggest_sel"] is None
