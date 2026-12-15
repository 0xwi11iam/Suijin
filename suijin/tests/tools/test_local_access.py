"""Local access (2026-10-30 operator ruling) — real paths, hard floor.

The old blanket mirror made every outside write land in a fake engagement
copy ('the directorying is a mess'). Now: absolute non-system paths pass
through REAL by default; the system floor never opens; contained mode is
one config key away.

Local access is a TOOL-layer ruling: it never moves HOME/TMPDIR out of the
agent's own folder (operator 2026-12-15, host confinement) and never turns
the OS jail off by itself.
"""

from pathlib import Path

import pytest

from suijin.server.confinement import confinement_status, is_system_path, jail_path


@pytest.fixture()
def _eng(tmp_path, monkeypatch):
    (tmp_path / "eng").mkdir()
    monkeypatch.setattr("suijin.server.confinement._engagement_root", lambda root=None: tmp_path / "eng")
    return tmp_path


class TestLocalAccess:
    def test_real_paths_pass_through_by_default(self, _eng, monkeypatch, tmp_path):
        monkeypatch.setattr("suijin.server.confinement.local_access_enabled", lambda: True)
        target = tmp_path / "projects" / "tool.go"
        p = jail_path(str(target))
        assert p.resolve() == target.resolve()  # REAL path (macOS /var symlink-safe), not mirrored

    def test_system_floor_never_opens(self, _eng, monkeypatch):
        monkeypatch.setattr("suijin.server.confinement.local_access_enabled", lambda: True)
        for sysp in ("/etc/passwd", "/System/Library/x", "/usr/bin/x", "/bin/sh", "/Library/Preferences/x"):
            jailed = jail_path(sysp)
            assert str(jailed).startswith(str(_eng / "eng" / "home")), f"{sysp} must stay mirrored"

    def test_is_system_path(self, tmp_path):
        assert is_system_path("/etc/hosts")
        assert is_system_path("/usr/local/bin/x")
        assert not is_system_path(str(tmp_path / "mine.txt"))
        assert not is_system_path(str(Path.home() / "whoever/projects/x"))

    def test_contained_mode_mirrors(self, _eng, monkeypatch):
        monkeypatch.setattr("suijin.server.confinement.local_access_enabled", lambda: False)
        p = jail_path(str(_eng / "outside" / "x.txt"))
        assert str(p).startswith(str(_eng / "eng" / "home"))

    def test_inside_engagement_always_unchanged(self, _eng, monkeypatch):
        monkeypatch.setattr("suijin.server.confinement.local_access_enabled", lambda: True)
        inside = _eng / "eng" / "home" / "notes.md"
        assert jail_path(str(inside)) == inside

    def test_relative_paths_stay_in_userland(self, _eng, monkeypatch):
        monkeypatch.setattr("suijin.server.confinement.local_access_enabled", lambda: True)
        p = jail_path("scratch/x.txt")
        assert str(p).startswith(str(_eng / "eng" / "home"))


class TestExecutorEnv:
    """HOME/TMPDIR are the agent's own folder in BOTH access modes."""

    def test_local_access_still_confines_home(self, _eng, monkeypatch):
        from suijin.server.confinement import executor_env

        monkeypatch.setattr("suijin.server.confinement.local_access_enabled", lambda: True)
        env = executor_env()
        assert env["HOME"] == str(_eng / "eng" / "home")
        assert env["TMPDIR"] == str(_eng / "eng" / "home" / "tmp")

    def test_contained_mode_confines_home(self, _eng, monkeypatch):
        from suijin.server.confinement import executor_env

        monkeypatch.setattr("suijin.server.confinement.local_access_enabled", lambda: False)
        env = executor_env()
        assert env["HOME"] == str(_eng / "eng" / "home")

    def test_both_modes_agree_on_home(self, _eng, monkeypatch):
        """The ruling changes tool-layer targets, never the process env."""
        from suijin.server.confinement import executor_env

        monkeypatch.setattr("suijin.server.confinement.local_access_enabled", lambda: True)
        local = executor_env()["HOME"]
        monkeypatch.setattr("suijin.server.confinement.local_access_enabled", lambda: False)
        contained = executor_env()["HOME"]
        assert local == contained


class TestConfinementStatus:
    """One honest opinion about what is in force, both ways."""

    def test_jailed_when_sandbox_available_and_enabled(self, _eng, monkeypatch):
        monkeypatch.setattr("suijin.server.confinement.sandbox_exec_available", lambda: True)
        monkeypatch.setattr("suijin.server.confinement._strict", lambda: True)
        st = confinement_status()
        assert st["jailed"] is True and st["reason"] == ""
        assert st["env_home"].endswith("/eng/home") and st["env_tmpdir"].endswith("/eng/home/tmp")

    def test_not_jailed_says_why_when_sandbox_missing(self, _eng, monkeypatch):
        monkeypatch.setattr("suijin.server.confinement.sandbox_exec_available", lambda: False)
        monkeypatch.setattr("suijin.server.confinement._strict", lambda: True)
        st = confinement_status()
        assert st["jailed"] is False and "no OS sandbox" in st["reason"]

    def test_not_jailed_says_why_when_disabled(self, _eng, monkeypatch):
        monkeypatch.setattr("suijin.server.confinement.sandbox_exec_available", lambda: True)
        monkeypatch.setattr("suijin.server.confinement._strict", lambda: False)
        st = confinement_status()
        assert st["jailed"] is False and "executor_sandbox" in st["reason"]

    def test_local_access_does_not_decide_the_jail(self, _eng, monkeypatch):
        """The 2026-10-30 ruling once skipped the jail; the 2026-12-15 task
        says the jail runs whenever available and the policy allows."""
        from suijin.server.confinement import wrap_exec

        monkeypatch.setattr("suijin.server.confinement.sandbox_exec_available", lambda: True)
        monkeypatch.setattr("suijin.server.confinement._strict", lambda: True)
        monkeypatch.setattr("suijin.server.confinement.local_access_enabled", lambda: True)
        argv, jailed = wrap_exec(["ls"])
        assert jailed is True and argv[0] == "/usr/bin/sandbox-exec"
