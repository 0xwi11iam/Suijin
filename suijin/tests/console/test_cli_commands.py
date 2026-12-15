"""Tests for the non-interactive CLI verbs: status, version, env, tools,
modules, skills, config show/validate, workspace, reports, sessions, labs.

Every command must be offline, scriptable, and exit 0 on success.
"""

import contextlib
import io
import json
import os

import pytest

from suijin.modules.console.lib import cli


def run_cli(argv):
    """Invoke cli.main and return (exit_code, stdout)."""
    import contextlib
    import io

    buf = io.StringIO()
    with pytest.raises(SystemExit) as ei, contextlib.redirect_stdout(buf):
        cli.main(argv)
    return ei.value.code, buf.getvalue()


class TestSimpleVerbs:
    def test_version(self):
        code, out = run_cli(["version"])
        assert code == 0
        assert "suijin" in out
        assert "python" in out
        assert "package:" in out

    def test_status(self):
        code, out = run_cli(["status"])
        assert code == 0
        assert "knowledge base" in out
        assert "workspace:" in out
        assert "modules:" in out
        assert "lab port" in out

    def test_status_reports_zai_endpoint(self, monkeypatch, tmp_path):
        cfg = tmp_path / "config.json"
        cfg.write_text(json.dumps({"provider": "zai", "zai_endpoint": "paas"}))
        monkeypatch.setattr(cli, "_PKG_DIR", str(tmp_path))
        monkeypatch.setattr(cli, "_has_any_api_key", lambda _p: True)
        code, out = run_cli(["status"])
        assert code == 0
        assert "provider:         zai" in out
        assert "endpoint: paas" in out

    def test_tools_lists_core_and_module_tools(self):
        code, out = run_cli(["tools"])
        assert code == 0
        assert "Core tools (" in out
        assert "search_kb" in out
        assert "execute_terminal" in out
        assert "Module tools:" in out

    def test_modules_lists_packs(self):
        code, out = run_cli(["modules"])
        assert code == 0
        assert "module packs:" in out
        assert "nmap" in out  # v4.1: flat pack keys
        assert "tools total" in out

    def test_skills_lists_skills(self):
        code, out = run_cli(["skills"])
        assert code == 0

    def test_workspace_status(self):
        code, out = run_cli(["workspace"])
        assert code == 0
        assert "workspace:" in out
        assert "layout:" in out  # the layout row replaced the retired symlink row


class TestEnvCommand:
    def test_set_and_unset_keys(self, monkeypatch):
        monkeypatch.setenv("ZAI_API_KEY", "super-secret-value-xyz")
        monkeypatch.delenv("HF_TOKEN", raising=False)
        code, out = run_cli(["env"])
        assert code == 0
        assert "ZAI_API_KEY" in out and "SET" in out
        assert "HF_TOKEN" in out and "not set" in out
        # values are NEVER printed
        assert "super-secret-value-xyz" not in out

    def test_reads_suijin_dotenv(self, monkeypatch, tmp_path):
        (tmp_path / ".env").write_text("DEEPSEEK_API_KEY=sk-file-secret-123\n")
        monkeypatch.setattr(cli, "_PKG_DIR", str(tmp_path))
        monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
        code, out = run_cli(["env"])
        assert code == 0
        assert "DEEPSEEK_API_KEY" in out and "SET" in out and "suijin/.env" in out
        assert "sk-file-secret-123" not in out


class TestConfigCommands:
    def test_show_redacts_secrets(self, monkeypatch):
        monkeypatch.setattr(
            cli,
            "_effective_config",
            lambda: {
                "provider": "zai",
                "api_key": "sk-live-123",
                "nested": {"hf_token": "tok-abc"},
                "temperature": 0.4,
            },
        )
        code, out = run_cli(["config", "show"])
        assert code == 0
        assert "sk-live-123" not in out
        assert "tok-abc" not in out
        assert "***redacted***" in out
        assert '"provider": "zai"' in out

    def test_validate_ok(self, monkeypatch, tmp_path):
        (tmp_path / "config.json").write_text(json.dumps({"provider": "zai", "zai_endpoint": "coding"}))
        monkeypatch.setattr(cli, "_PKG_DIR", str(tmp_path))
        code, out = run_cli(["config", "validate"])
        assert code == 0
        assert "[ok] config.json: valid" in out

    def test_validate_rejects_bad_zai_endpoint(self, monkeypatch, tmp_path):
        (tmp_path / "config.json").write_text(json.dumps({"zai_endpoint": "free-tier"}))
        monkeypatch.setattr(cli, "_PKG_DIR", str(tmp_path))
        code, out = run_cli(["config", "validate"])
        assert code == 1
        assert "INVALID" in out

    def test_validate_rejects_bad_types(self, monkeypatch, tmp_path):
        (tmp_path / "config.json").write_text(json.dumps({"temperature": "hot"}))
        monkeypatch.setattr(cli, "_PKG_DIR", str(tmp_path))
        code, out = run_cli(["config", "validate"])
        assert code == 1

    def test_missing_files_are_skipped_not_errors(self, monkeypatch, tmp_path):
        monkeypatch.setattr(cli, "_PKG_DIR", str(tmp_path))
        code, out = run_cli(["config", "validate"])
        assert code == 0
        assert "not present" in out

    def test_bare_config_shows_help(self):
        with pytest.raises(SystemExit) as ei:
            cli.main(["config"])
        assert ei.value.code == 2


class TestArtifactListings:
    """reports / sessions read the canonical workspace — tmp-backed here."""

    def test_reports_listing(self, monkeypatch, tmp_path):
        import suijin.modules.platform.lib.workspace as ws

        reports = tmp_path / "artifacts" / "reports"
        reports.mkdir(parents=True)
        (reports / "eng_report.md").write_text("# report")
        monkeypatch.setattr(ws, "WORKSPACE_DIR", tmp_path)
        ws._reset_engagement()  # hermetic: no engagement pinned from another test
        code, out = run_cli(["reports"])
        assert code == 0
        assert "eng_report.md" in out

    def test_reports_empty(self, monkeypatch, tmp_path):
        import suijin.modules.platform.lib.workspace as ws

        monkeypatch.setattr(ws, "WORKSPACE_DIR", tmp_path)
        code, out = run_cli(["reports"])
        assert code == 0
        assert "No reports yet" in out

    def test_sessions_listing_shows_objective(self, monkeypatch, tmp_path):
        import suijin.modules.platform.lib.workspace as ws

        sessions = tmp_path / "artifacts" / "sessions"
        sessions.mkdir(parents=True)
        (sessions / "s1.json").write_text(json.dumps({"objective": "own the lab"}))
        monkeypatch.setattr(ws, "WORKSPACE_DIR", tmp_path)
        code, out = run_cli(["sessions"])
        assert code == 0
        assert "s1.json" in out
        assert "own the lab" in out

    def test_sessions_empty(self, monkeypatch, tmp_path):
        import suijin.modules.platform.lib.workspace as ws

        monkeypatch.setattr(ws, "WORKSPACE_DIR", tmp_path)
        code, out = run_cli(["sessions"])
        assert code == 0
        assert "No saved sessions" in out


class TestDoctorWorkspaceRow:
    def test_doctor_includes_workspace_row(self, monkeypatch, capsys):
        import suijin.modules.tools.lib.availability as _av

        monkeypatch.setattr(_av, "which_any", lambda _b: "/bin/true")
        monkeypatch.setattr(cli, "REQUIRED_BINARIES", [])
        monkeypatch.setattr(cli, "_importable", lambda _m: True)
        monkeypatch.setattr(cli, "_port_free", lambda _p: True)
        monkeypatch.setattr(cli, "_has_any_api_key", lambda _p: False)
        code = cli.run_doctor()
        out = capsys.readouterr().out
        assert code == 0
        assert "workspace" in out
        assert "clean layout" in out  # v7.2 row (the symlink row is retired)

    def test_doctor_pack_dep_sweep_shows_hints(self, monkeypatch, capsys):
        """The manifest-driven sweep: every pack dep checked, misses get
        the OS-tailored install command, coverage row summarises."""
        import suijin.modules.tools.lib.availability as _av
        from suijin.modules.tools.lib import availability as av

        monkeypatch.setattr(_av, "which_any", lambda _b: "/bin/true")
        monkeypatch.setattr(cli, "REQUIRED_BINARIES", [])
        monkeypatch.setattr(cli, "_importable", lambda _m: True)
        monkeypatch.setattr(cli, "_port_free", lambda _p: True)
        monkeypatch.setattr(cli, "_has_any_api_key", lambda _p: False)
        monkeypatch.setattr(av, "binary_status", lambda: {"hashcat": False, "made-up-dep": True})
        monkeypatch.setattr(av, "install_hint", lambda b: f"brew install {b}")
        code = cli.run_doctor()
        out = capsys.readouterr().out
        assert code == 0  # pack-dep misses are WARNs, not criticals
        assert "tool/hashcat" in out and "brew install hashcat" in out
        assert "tool/made-up-dep" not in out  # available deps stay silent
        assert "1/2 pack dependencies available" in out
        assert "packs (vendored" in out  # the split is visible
        assert "addons" in out


class TestHelpers:
    def test_redact_nested_and_lists(self):
        red = cli._redact({"api_key": "x", "keep": 1, "l": [{"password": "p"}]})
        assert red["api_key"] == "***redacted***"
        assert red["keep"] == 1
        assert red["l"][0]["password"] == "***redacted***"

    def test_redact_keeps_empty_values(self):
        assert cli._redact({"api_key": ""})["api_key"] == ""


class TestDoctorInstallCheck:
    """The 2026-10-02 incident, pinned: three stale pip copies outranked the
    launcher in PATH; every fix 'verified' against the live tree while the
    operator ran a months-old snapshot. Doctor must answer WHICH suijin
    actually wins and whether it runs THIS tree."""

    def test_honest_probe_passes_on_real_launcher(self):
        import shutil

        winner = shutil.which("suijin")
        if not winner:
            pytest.skip("no suijin on PATH")

        from suijin.modules.console.lib.cli import run_doctor

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_doctor()
        line = next(
            (
                row
                for row in out.getvalue().splitlines()
                if row.strip().startswith(("[ok]", "[XX]", "[!!]")) and "install" in row
            ),
            "",
        )
        assert "[XX] install" not in line, f"doctor claims the winner is stale: {line}"

    def test_honest_probe_flags_fake_winner(self, tmp_path, monkeypatch):
        fake = tmp_path / "bin"
        fake.mkdir()
        # the incident's shape: a console script whose interpreter imports suijin
        # from ELSEWHERE — a stub package dir on its own sys.path
        stale = tmp_path / "stalepkg" / "suijin"
        stale.mkdir(parents=True)
        (stale / "__init__.py").write_text("")
        (fake / "suijin").write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            f"sys.path.insert(0, {str(tmp_path / 'stalepkg')!r})\n"
            "import suijin\n"
            "sys.exit(0)\n"
        )
        (fake / "suijin").chmod(0o755)
        monkeypatch.setenv("PATH", f"{fake}:{os.environ['PATH']}")
        from suijin.modules.console.lib.cli import run_doctor

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_doctor()
        text = out.getvalue()
        assert "does NOT run this tree" in text, "doctor missed a stale winner"
        assert "shadowing" in text  # and it names the runner-up problem


class TestCaptureVerb:
    """`suijin capture start|stop <target>` — the ONE visible browser.

    The browser itself is faked: capture start opens a window (no display
    in a test), capture stop saves the jar.
    """

    @pytest.fixture()
    def fake_capture(self, monkeypatch):
        from suijin.server import browser_service

        seen = []
        monkeypatch.setattr(browser_service, "start_capture", lambda t: seen.append(("start", t)) or f"capture open for {t}")
        monkeypatch.setattr(browser_service, "stop_capture", lambda t: seen.append(("stop", t)) or f"capture saved: {t}")
        return seen

    def test_start_then_stop(self, fake_capture):
        code, out = run_cli(["capture", "start", "example.com"])
        assert code == 0 and "capture open for example.com" in out
        code, out = run_cli(["capture", "stop", "example.com"])
        assert code == 0 and "capture saved: example.com" in out
        assert fake_capture == [("start", "example.com"), ("stop", "example.com")]

    def test_missing_target_says_the_usage(self, fake_capture):
        code, out = run_cli(["capture", "start"])
        assert code == 2  # argparse: target is required

    def test_stop_with_no_running_capture_exits_nonzero(self, fake_capture, monkeypatch):
        from suijin.server import browser_service

        monkeypatch.setattr(browser_service, "stop_capture", lambda t: f"no capture running for {t}")
        code, out = run_cli(["capture", "stop", "example.com"])
        assert code == 1 and "no capture running" in out
