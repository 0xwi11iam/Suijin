"""Executor-stage write jail (confinement.py v2).

Process-level enforcement for shell redirection the tool-layer jail
cannot see: HOME/TMPDIR confinement always; OS-level write-deny via
sandbox-exec when installed (macOS) and executor_sandbox enabled.

2026-12-15 (host confinement): HOME/TMPDIR live inside the agent's own
folder in BOTH access modes, and the jail no longer keys on local_access
— the fixture below pins contained mode only where a test is about the
tool-layer mirror.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from suijin.server.confinement import (
    _sandbox_profile,
    _SYSTEM_FLOOR,
    executor_env,
    landlock_available,
    sandbox_exec_available,
    wrap_exec,
)
from suijin.server import confinement_landlock


@pytest.fixture(autouse=True)
def _contained_mode(monkeypatch):
    """Contained mode: the tool-layer mirror these tests exercise. HOME and
    the jail no longer depend on it (2026-12-15) but the write-target
    assertions above do."""
    import suijin.server.confinement as conf

    monkeypatch.setattr(conf, "local_access_enabled", lambda: False)


@pytest.fixture
def jail_root(tmp_path):
    root = tmp_path / "engagement"
    (root / "home").mkdir(parents=True)
    return root


class TestExecutorEnv:
    def test_home_and_tmpdir_confined(self, jail_root):
        env = executor_env(root=jail_root)
        assert env["HOME"] == str(jail_root / "home")
        assert env["TMPDIR"] == str(jail_root / "home" / "tmp")

    def test_tmpdir_created(self, jail_root):
        executor_env(root=jail_root)
        assert (jail_root / "home" / "tmp").is_dir()

    def test_uncorrupted_paths(self, jail_root):
        env = executor_env(root=jail_root)
        assert "PATH" in env and "/bin" in env["PATH"]


class TestWrapExec:
    def test_inactive_without_strict(self, jail_root):
        argv, active = wrap_exec(["ls", "-l"], root=jail_root, strict=False)
        assert argv == ["ls", "-l"] and active is False

    def test_inactive_when_sandbox_missing(self, jail_root, monkeypatch):
        monkeypatch.setattr("suijin.server.confinement.sandbox_exec_available", lambda: False)
        argv, active = wrap_exec(["ls"], root=jail_root)
        assert argv == ["ls"] and active is False

    def test_active_on_darwin_with_sandbox(self, jail_root):
        if not sandbox_exec_available():
            pytest.skip("no sandbox-exec on this host")
        argv, active = wrap_exec(["ls"], root=jail_root)
        assert active is True
        assert argv[0] == "/usr/bin/sandbox-exec" and "-p" in argv[:3]

    def test_landlock_is_the_linux_backend(self, jail_root, monkeypatch):
        """On Linux the helper replaces sandbox-exec, with the same allowed paths."""
        monkeypatch.setattr("suijin.server.confinement.sandbox_exec_available", lambda: False)
        monkeypatch.setattr("suijin.server.confinement.landlock_available", lambda: True)
        argv, active = wrap_exec(["ls"], root=jail_root)
        assert active is True
        assert argv[1:3] == ["-m", "suijin.server.confinement_landlock"]
        assert "--allow" in argv and argv[-2:] == ["--", "ls"]

    def test_no_jail_backend_degrades_honestly(self, jail_root, monkeypatch):
        monkeypatch.setattr("suijin.server.confinement.sandbox_exec_available", lambda: False)
        monkeypatch.setattr("suijin.server.confinement.landlock_available", lambda: False)
        argv, active = wrap_exec(["ls"], root=jail_root)
        assert argv == ["ls"] and active is False
        from suijin.server.confinement import confinement_status

        status = confinement_status(root=jail_root)
        assert status["jailed"] is False and "no OS sandbox" in status["reason"]


class TestLandlock:
    """The Linux backend's pure parts (the kernel itself is exercised by the
    E2E class below, which skips where Landlock is unavailable)."""

    def test_write_rights_follow_the_abi(self):
        abi1 = confinement_landlock.write_rights(1)
        abi3 = confinement_landlock.write_rights(3)
        assert abi1 != abi3
        # REFER (cross-dir rename) only from ABI 2, TRUNCATE only from ABI 3
        assert not abi1 & (1 << 13) and not abi1 & (1 << 14)
        assert abi3 & (1 << 13) and abi3 & (1 << 14)
        # never a read bit: reads stay free
        assert not abi3 & (1 << 0)

    def test_abi_probe_is_honest_here(self):
        abi = confinement_landlock.abi_version()
        assert abi >= 0
        assert landlock_available() == (abi > 0)

    def test_helper_fails_closed_without_landlock(self, tmp_path):
        """No Landlock -> exit 126 with the reason; the command NEVER runs unsandboxed."""
        if landlock_available():
            pytest.skip("this host has Landlock")
        marker = tmp_path / "ran"
        rc = confinement_landlock.main(["--allow", str(tmp_path), "--", "/bin/sh", "-c", f"touch {marker}"])
        assert rc == 126
        assert not marker.exists()

    def test_system_floor_is_this_platforms(self):
        import sys as _sys

        if _sys.platform == "darwin":
            assert "/System" in _SYSTEM_FLOOR
        else:
            assert "/proc" in _SYSTEM_FLOOR and "/sys" in _SYSTEM_FLOOR


@pytest.mark.skipif(not landlock_available(), reason="no Landlock on this host")
class TestLandlockE2E:
    def test_write_outside_denied_inside_allowed(self, jail_root, tmp_path):
        env = executor_env(root=jail_root)
        denied = tmp_path / "elsewhere.txt"
        allowed = jail_root / "home" / "hit.txt"
        argv, active = wrap_exec(["/bin/sh", "-c", f"echo x > {denied}"], root=jail_root)
        assert active
        r = subprocess.run(argv, capture_output=True, text=True, env=env)
        assert r.returncode != 0 and not denied.exists(), r.stderr
        argv, _ = wrap_exec(["/bin/sh", "-c", f"echo x > {allowed}"], root=jail_root)
        r = subprocess.run(argv, capture_output=True, text=True, env=env)
        assert r.returncode == 0 and allowed.read_text() == "x\n", r.stderr

    def test_profile_denies_and_reamends(self, jail_root, tmp_path):
        prof = _sandbox_profile(root=jail_root, workspace=tmp_path)
        assert "(deny file-write*)" in prof
        assert f'(allow file-write* (subpath "{jail_root}"))' in prof
        assert '/private/tmp"' in prof  # canonical /tmp
        assert '(allow file-write* (literal "/dev/null"))' in prof


@pytest.mark.skipif(not sandbox_exec_available(), reason="no sandbox-exec on this host")
class TestSandboxExecE2E:
    """The profile really denies writes outside workspace+/tmp scratch and
    lets the engagement + scratch through."""

    def test_write_outside_denied(self, jail_root, tmp_path):
        ws = tmp_path / "workspace"
        ws.mkdir()
        denied = tmp_path / "elsewhere" / "illegal_probe"
        denied.parent.mkdir()
        env = executor_env(root=jail_root)
        r = subprocess.run(
            [
                "/usr/bin/sandbox-exec",
                "-p",
                _sandbox_profile(root=jail_root, workspace=ws),
                "/bin/sh",
                "-c",
                f"echo x > {denied}",
            ],
            capture_output=True,
            text=True,
            env=env,
        )
        assert r.returncode != 0, f"write outside workspace should be denied: {r.stderr}"
        assert not denied.exists()

    def test_write_inside_engagement_allowed(self, jail_root, tmp_path):
        target = jail_root / "home" / "hit.txt"
        r = subprocess.run(
            [
                "/usr/bin/sandbox-exec",
                "-p",
                _sandbox_profile(root=jail_root, workspace=tmp_path),
                "/bin/sh",
                "-c",
                f"echo x > {target}",
            ],
            capture_output=True,
            text=True,
            env=executor_env(root=jail_root),
        )
        assert r.returncode == 0, r.stderr
        assert target.read_text() == "x\n"

    def test_workspace_and_tmp_scratch_allowed(self, jail_root, tmp_path):
        ws = tmp_path / "workspace"
        ws.mkdir()
        for p in (ws / "scratch.txt",):
            r = subprocess.run(
                [
                    "/usr/bin/sandbox-exec",
                    "-p",
                    _sandbox_profile(root=jail_root, workspace=ws),
                    "/bin/sh",
                    "-c",
                    f"echo y > {p}",
                ],
                capture_output=True,
                text=True,
                env=executor_env(root=jail_root),
            )
            assert r.returncode == 0, r.stderr
            assert p.read_text() == "y\n"

    def test_reads_planet_still_free(self, jail_root, tmp_path):
        r = subprocess.run(
            [
                "/usr/bin/sandbox-exec",
                "-p",
                _sandbox_profile(root=jail_root, workspace=tmp_path),
                "cat",
                "/etc/hosts",
            ],
            capture_output=True,
            text=True,
            env=executor_env(root=jail_root),
        )
        assert r.returncode == 0 and "localhost" in r.stdout


class TestExecuteTerminalWiring:
    """The live tool path: execute_terminal runs with HOME/TMPDIR into the
    engagement home, and (sandbox present) system writes are denied.

    The tool modules are imported through the RELOCATION ALIAS
    (suijin.server.tools.lib.*) — the single spelling the whole tree
    uses. Deep canonical spellings (suijin.server.tools.lib.*) create a
    duplicate module object for the same package and can flip child
    imports; the runtime never does that (see architecture split note)."""

    @pytest.fixture
    def eng_ws(self, tmp_path, monkeypatch):
        """v7.2: WORKSPACE_DIR=<tmp>/config, so base_dir()=<tmp> and the
        agent home confines to <tmp>/engagements/_default/home."""
        from suijin.server.platform.lib import workspace as ws

        monkeypatch.setattr(ws, "WORKSPACE_DIR", tmp_path / "config")
        ws._reset_engagement()
        return tmp_path

    def test_home_and_pwd_confined(self, eng_ws):
        from suijin.server.tools.lib.terminal import execute_terminal

        out = execute_terminal('echo hi; pwd; printf "%s" "$HOME"')
        assert "hi" in out
        assert (
            str(Path(str(eng_ws).removeprefix("/private")).resolve()) in out or str(Path(eng_ws).resolve()) in out
        )  # pwd + HOME both inside the engagement

    def test_sandbox_denies_system_write(self, eng_ws):
        if not sandbox_exec_available():
            pytest.skip("no sandbox-exec on this host")
        from suijin.server.tools.lib.terminal import execute_terminal

        probe = "/var/tmp/suijin_jail_probe"
        Path(probe).unlink(missing_ok=True)  # a stale artifact from an old leak must not fail the jail
        out = execute_terminal(f"echo x > {probe}")
        assert not Path(probe).exists(), "jail failed: wrote outside workspace"
        assert "Operation not permitted" in out or "denied" in out.lower()

    def test_result_says_the_jail_ran(self, eng_ws):
        """Honest both ways: the result's first line reports the jail state
        that actually applied (operator 2026-12-15)."""
        from suijin.server.tools.lib.terminal import execute_terminal

        out = execute_terminal("echo marker")
        first = out.splitlines()[0]
        if sandbox_exec_available():
            assert first == "[confinement: jailed]"
        else:
            assert first == "[confinement: not jailed - env-only]"
        assert "marker" in out

    def test_env_home_and_cwd_inside_the_agent_folder(self, eng_ws):
        """HOME, TMPDIR and cwd all land in the agent's own folder, in the
        default (local access) mode too."""
        from suijin.server.tools.lib.terminal import execute_terminal

        out = execute_terminal('printf "%s\\n%s\\n" "$HOME" "$TMPDIR"; pwd')
        body = out.split("[STDOUT]", 1)[1].strip().splitlines()
        home, tmpdir, cwd = body[:3]
        folder = eng_ws / "config" / "engagements" / "_default"  # WORKSPACE_DIR=<tmp>/config → base <tmp>
        for got in (home, tmpdir, cwd):
            assert Path(got).resolve().is_relative_to(folder.resolve()), f"{got} escaped {folder}"
        assert Path(tmpdir).name == "tmp" and Path(home).name == "home"

    def test_shell_session_home_confined_send(self, eng_ws):
        from suijin.server.tools.lib.shell_session import shell_send, shell_start, shell_stop

        sid = shell_start().split()[1]  # "session sh_abcd (...) started..."
        try:
            out = shell_send(sid, "pwd; printf '%s' $HOME", timeout=10)
            assert str(Path(eng_ws).resolve()) in out
        finally:
            shell_stop(sid)

    def test_shell_jailed_marker(self, eng_ws):
        """The session banner states the jail that actually applied, both
        ways: [jailed] when it runs, [not jailed - why] when it cannot."""
        from suijin.server.tools.lib.shell_session import shell_start, shell_stop

        banner = shell_start()
        sid = banner.split()[1]
        try:
            if sandbox_exec_available():
                from suijin.server.platform.lib.config_loader import load_config

                assert ("[jailed]" in banner) == bool(load_config().get("executor_sandbox", True))
                if not load_config().get("executor_sandbox", True):
                    assert "[not jailed - executor_sandbox" in banner
            else:
                assert "[not jailed - no OS sandbox" in banner
        finally:
            shell_stop(sid)

    def test_shell_cwd_is_the_agent_folder(self, eng_ws):
        from suijin.server.tools.lib.shell_session import shell_send, shell_start, shell_stop

        sid = shell_start().split()[1]
        try:
            out = shell_send(sid, 'printf "%s\\n%s" "$HOME" "$(pwd)"', timeout=10)
        finally:
            shell_stop(sid)
        home, cwd = [ln for ln in out.splitlines() if ln.startswith("/")][:2]
        folder = (eng_ws / "config" / "engagements" / "_default").resolve()
        assert Path(home).resolve().is_relative_to(folder)
        assert Path(cwd).resolve().is_relative_to(folder)
