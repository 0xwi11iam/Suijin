"""box system tests — engine detection, sync drift, provision lines,
cli routing, and the tui's pure render helpers. No container runtime
is required: the engine layer is patched to a fake for every test.
"""

import json

import pytest

from suijin.server.box import engine as bx
from suijin.server.box import sync as bsync


class FakeEngine:
    """In-memory box: exists/running + a file store for manifests."""

    def __init__(self):
        self.exists = False
        self.running = False
        self.files: dict[str, str] = {}
        self.cmds: list[str] = []

    # patch targets
    def box_exists(self, eng=None):
        return self.exists

    def box_running(self, eng=None):
        return self.running

    def run_in_box(self, cmd, timeout=600, engine=None):
        self.cmds.append(cmd)
        if cmd.startswith("cat /opt/suijin-ws/"):
            key = cmd.split("/opt/suijin-ws/")[-1].split(" ")[0]
            return (0, self.files.get(key, "")) if key in self.files else (1, "")
        if cmd.startswith("printf"):
            import re

            m = re.search(r"> /opt/suijin-ws/(\S+)", cmd)
            body = re.search(r"printf '%s' '([^']*)'", cmd)
            if m and body:
                self.files[m.group(1)] = body.group(1)
                return 0, ""
        return 0, ""


@pytest.fixture()
def fake(monkeypatch):
    f = FakeEngine()
    monkeypatch.setattr(bx, "box_exists", f.box_exists)
    monkeypatch.setattr(bx, "box_running", f.box_running)
    monkeypatch.setattr(bx, "run_in_box", f.run_in_box)
    monkeypatch.setattr(bsync, "read_box_file", lambda p: f.files.get(p, ""))
    return f


class TestEngineDetect:
    def test_env_override_wins(self, monkeypatch):
        monkeypatch.setenv("SUIJIN_CONTAINER_ENGINE", "docker")
        assert bx.detect_engine() == "docker"

    def test_autodetect_orb_first(self, monkeypatch):
        monkeypatch.delenv("SUIJIN_CONTAINER_ENGINE", raising=False)
        import shutil
        import sys

        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(shutil, "which", lambda n: n == "orb")
        assert bx.detect_engine() == "orb"

    def test_none_when_nothing(self, monkeypatch):
        monkeypatch.delenv("SUIJIN_CONTAINER_ENGINE", raising=False)
        import shutil
        import sys

        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(shutil, "which", lambda n: False)
        assert bx.detect_engine() == ""

    def test_linux_never_sees_orb_and_is_never_asked(self, monkeypatch):
        """Full-compatibility rule (2026-10-24): orbstack is mac-only.
        A linux user with docker gets docker SILENTLY — no prompt, even
        with both binaries oddly on PATH and a TTY."""
        import shutil
        import sys

        monkeypatch.delenv("SUIJIN_CONTAINER_ENGINE", raising=False)
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(shutil, "which", lambda n: n in ("orb", "docker"))
        monkeypatch.setattr(bx, "_configured_engine", lambda: "")
        prompted: list[str] = []
        monkeypatch.setattr(bx, "_prompt_engine", lambda: (prompted.append("x"), "")[1])
        monkeypatch.setattr(bx, "_stdin_is_tty", lambda: True)
        assert bx.detect_engine(interactive=True) == "docker"
        assert not prompted

    def test_docker_exec_gets_minus_i_for_stdin_streams(self, monkeypatch):
        monkeypatch.setattr(bx, "detect_engine", lambda interactive=True: "docker")
        monkeypatch.setattr(bx, "docker_cli", lambda *a: ["docker", *a])
        argv = bx.box_cmd_argv("tar xzf - -C /opt", stdin_attached=True)
        assert argv[:4] == ["docker", "exec", "-i", "suijin-box"]
        plain = bx.box_cmd_argv("true")
        assert "-i" not in plain

    def test_docker_calls_are_pinned_to_the_live_daemon(self, monkeypatch):
        """A bare `docker build` resolves its builder through $HOME/.docker; a sandboxed
        HOME sent it to a stale socket and the build died in `start VM: timed out`
        (2026-12-15). The daemon URL is pinned on every docker call."""
        monkeypatch.delenv("SUIJIN_DOCKER_HOST", raising=False)
        monkeypatch.setattr(bx, "docker_context_pin", lambda: "")
        monkeypatch.setattr(bx, "docker_host_pin", lambda: "unix:///run/engine.sock")
        assert bx.docker_argv("build", ".") == ["docker", "--host", "unix:///run/engine.sock", "build", "."]
        # an explicit context pin wins over the host pin
        monkeypatch.setattr(bx, "docker_context_pin", lambda: "desktop-linux")
        assert bx.docker_argv("ps") == ["docker", "--context", "desktop-linux", "ps"]

    def test_no_host_pin_means_plain_docker(self, monkeypatch):
        monkeypatch.setattr(bx, "docker_context_pin", lambda: "")
        monkeypatch.setattr(bx, "docker_host_pin", lambda: "")
        assert bx.docker_argv("ps") == ["docker", "ps"]

    def test_host_pin_env_wins_and_config_is_next(self, monkeypatch):
        monkeypatch.setenv("SUIJIN_DOCKER_HOST", "unix:///env.sock")
        assert bx.docker_host_pin() == "unix:///env.sock"
        monkeypatch.delenv("SUIJIN_DOCKER_HOST")
        monkeypatch.setattr(bx, "_DAEMON_CACHE", {})
        monkeypatch.setattr(
            bx, "_run", lambda cmd, timeout=600: (0, "unix:///ctx.sock\n") if "context" in cmd else (1, "")
        )
        assert bx.docker_host_pin() == "unix:///ctx.sock"

    def test_docker_create_caps_resources_and_mounts_conditionally(self, monkeypatch):
        captured: dict[str, list] = {}

        def fake_run(cmd, timeout=600):
            captured["argv"] = cmd
            return 0, "container-id"

        monkeypatch.setattr(bx, "detect_engine", lambda interactive=True: "docker")
        monkeypatch.setattr(bx, "_run", fake_run)
        monkeypatch.setattr(bx, "repo_root", lambda: "/home/user/src/suijin")
        ok, _ = bx.box_create()
        assert ok and "--memory" in captured["argv"] and "--cpus" in captured["argv"]
        assert "-v" in captured["argv"]
        monkeypatch.setattr(bx, "repo_root", lambda: "")  # pip-installed: no tree
        ok, _ = bx.box_create()
        assert ok and "-v" not in captured["argv"]


class TestDrift:
    def test_no_drift_when_manifests_match(self, fake, tmp_path, monkeypatch):
        monkeypatch.setattr(bsync, "_ws_dir", lambda: tmp_path)
        (tmp_path / "prompt.md").write_text("v1")
        host = bsync.host_manifest()
        fake.files[".sync-manifest.json"] = json.dumps({"synced": host})
        fake.exists = fake.running = True
        monkeypatch.setattr(bsync, "tool_list", lambda: [])
        d = bsync.drift()
        assert d["changed"] == [] and d["missing_tools"] == []

    def test_changed_item_detected(self, fake, tmp_path, monkeypatch):
        monkeypatch.setattr(bsync, "_ws_dir", lambda: tmp_path)
        (tmp_path / "prompt.md").write_text("v1")
        fake.files[".sync-manifest.json"] = json.dumps({"synced": {"prompt.md": "oldhash"}})
        fake.exists = fake.running = True
        monkeypatch.setattr(bsync, "tool_list", lambda: [])
        d = bsync.drift()
        assert "prompt.md" in d["changed"]

    def test_missing_tools_use_declared_presence(self, fake, tmp_path, monkeypatch):
        """command -v falsely reports python-module deps (requests) as
        missing; drift must use the declared checks."""
        monkeypatch.setattr(bsync, "_ws_dir", lambda: tmp_path)
        (tmp_path / "prompt.md").write_text("v1")
        fake.files[".sync-manifest.json"] = json.dumps({"synced": bsync.host_manifest()})
        fake.exists = fake.running = True
        monkeypatch.setattr(bsync, "tool_list", lambda: ["requests", "testssl.sh"])
        seen: dict[str, str] = {}

        def fake_run(cmd, timeout=600, engine=None):
            seen["cmd"] = cmd
            return 0, "requests ok\ntestssl.sh missing"

        monkeypatch.setattr(bx, "run_in_box", fake_run)
        d = bsync.drift()
        assert "import requests" in seen["cmd"]
        assert "command -v testssl" in seen["cmd"]
        assert d["missing_tools"] == ["testssl.sh"]


class TestConfigSync:
    def test_env_is_a_sync_item(self):
        assert ".env" in bsync._SYNC_ITEMS

    def test_env_source_is_the_workspace_env(self, tmp_path, monkeypatch):
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / ".env").write_text("OPENCODE_API_KEY=x\n")
        monkeypatch.delenv("SUIJIN_ENV", raising=False)
        monkeypatch.setattr(bsync, "_ws_dir", lambda: ws)
        assert bsync._env_source() == ws / ".env"

    def test_profile_points_the_loader_at_the_workspace(self, fake, monkeypatch):
        from suijin.server.box import engine as bx2
        from suijin.server.box import provision as prov

        seen: dict[str, str] = {}

        def fake_run(cmd, timeout=600, engine=None):
            seen[cmd] = cmd
            return 0, ""

        monkeypatch.setattr(bx2, "run_in_box", fake_run)
        assert prov.stage_profile(lambda _m: None)
        profile_cmd = next(c for c in seen if "profile.d" in c)
        assert "SUIJIN_CONFIG=/opt/suijin-ws/config.json" in profile_cmd
        assert "SUIJIN_ENV=/opt/suijin-ws/.env" in profile_cmd


class TestToolLines:
    def test_apt_line_from_doctor_table(self):
        from suijin.server.box.provision import _tool_apt_line

        line = _tool_apt_line("nmap")
        assert "nmap" in line and ("apt" in line or "install" in line)

    def test_unknown_tool_falls_back(self):
        from suijin.server.box.provision import _tool_apt_line

        assert "warpdrive" in _tool_apt_line("warpdrive")

    def test_default_tool_list_from_doctor(self):
        tools = bsync.tool_list()
        assert "nmap" in tools and "nuclei" in tools


class TestCliRouting:
    def test_unknown_verb(self, capsys):
        from suijin.server.box.cli import run_box_cli

        rc = run_box_cli(["warp"])
        assert rc == 2
        assert "unknown box command" in capsys.readouterr().out

    def test_status_without_engine(self, monkeypatch, capsys):
        monkeypatch.setattr(bx, "detect_engine", lambda: "")
        from suijin.server.box.cli import run_box_cli

        assert run_box_cli(["status"]) == 1
        assert "no container engine" in capsys.readouterr().out

    def test_verbs_registered(self):
        from suijin.server.box.cli import VERBS

        assert set(VERBS) == {
            "build",
            "image",
            "start",
            "stop",
            "enter",
            "shell",
            "adopt",
            "unadopt",
            "status",
            "refresh",
            "update",
            "destroy",
        }


class TestProvisionResume:
    def test_tool_state_resumable(self, fake):
        from suijin.server.box import provision

        fake.files[".box-state.json"] = json.dumps({"stages": {"base": {"ok": True}}, "tools": {"nmap": {"ok": True}}})
        state = provision._state_read()
        assert state["stages"]["base"]["ok"] and state["tools"]["nmap"]["ok"]

    def test_build_stage_map(self):
        from suijin.server.box.provision import STAGES

        assert STAGES == ("base", "suijin", "profile", "config", "tools", "verify")

    def test_profile_and_config_never_resume_skip(self):
        from suijin.server.box.provision import _stage_resumable

        assert not _stage_resumable("profile")
        assert not _stage_resumable("config")
        assert _stage_resumable("base")


class TestTuiRender:
    def test_bar_blocks_and_ascii(self):
        from suijin.server.box.tui import _bar

        b = _bar(0.5, 10)
        assert len(b) == 10 and "█" in b and "░" in b
        a = _bar(0.5, 10, ascii_only=True)
        assert a == "#####-----"

    def test_bar_clamps(self):
        from suijin.server.box.tui import _bar

        assert _bar(-1, 6).startswith("░")
        assert _bar(2, 6).endswith("█")


class TestAdopt:
    """Bring-your-own-container (2026-10-24): suijin points at an
    operator-owned container, provisions into it, and NEVER deletes
    it — destroy removes only suijin's footprint inside."""

    def test_box_name_default_and_config(self, monkeypatch):
        import shutil
        import sys

        import suijin.server.box.engine as eng

        monkeypatch.delenv("SUIJIN_CONTAINER_ENGINE", raising=False)
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(shutil, "which", lambda n: True)
        monkeypatch.setattr(eng, "_configured_engine", lambda: "")
        monkeypatch.setattr(eng, "_configured_container_name", lambda: "", raising=False)
        monkeypatch.setattr(eng, "load_config", lambda: {}, raising=False)
        # fresh module state: patch box_name's config read via its lazy import
        monkeypatch.setattr(eng, "box_name", eng.box_name)  # no-op keep
        assert eng.box_name() == "suijin-box"
        assert not eng.is_adopted()

    def test_run_in_box_uses_adopted_name(self, monkeypatch):
        import suijin.server.box.engine as eng

        captured: dict[str, list] = {}
        monkeypatch.setattr(eng, "detect_engine", lambda interactive=True: "docker")
        monkeypatch.setattr(eng, "box_name", lambda: "ops-container")
        monkeypatch.setattr(eng, "docker_argv", lambda *a: ["docker", *a])
        monkeypatch.setattr(eng, "_run", lambda cmd, timeout=600: (captured.setdefault("argv", cmd), (0, ""))[1])
        eng.run_in_box("true")
        assert captured["argv"] == ["docker", "exec", "ops-container", "bash", "-lc", "true"]

    def test_adopted_delete_never_removes_the_container(self, monkeypatch):
        import suijin.server.box.engine as eng

        argvs: list[list] = []
        inbox: list[str] = []

        def fake_run(cmd, timeout=600):
            argvs.append(cmd)
            return 0, ""

        def fake_inbox(cmd, timeout=3600, engine=None):
            inbox.append(cmd)
            return 0, ""

        monkeypatch.setattr(eng, "detect_engine", lambda interactive=True: "docker")
        monkeypatch.setattr(eng, "box_name", lambda: "ops-container")
        monkeypatch.setattr(eng, "is_adopted", lambda: True)
        monkeypatch.setattr(eng, "_run", fake_run)
        monkeypatch.setattr(eng, "run_in_box", fake_inbox)
        ok, note = eng.box_delete()
        assert ok
        assert "kept" in note
        # no docker rm / orb delete ANYWHERE — the container survives
        flat = " ".join(" ".join(a) for a in argvs)
        assert "rm" not in flat and "delete" not in flat
        # the footprint removal runs INSIDE the container, /opt paths only
        assert any("rm -rf /opt/suijin-ws" in c and "/etc/profile.d/suijin-box.sh" in c for c in inbox)

    def test_adopted_box_create_refuses(self, monkeypatch):
        import suijin.server.box.engine as eng

        monkeypatch.setattr(eng, "detect_engine", lambda interactive=True: "docker")
        monkeypatch.setattr(eng, "box_name", lambda: "ops-container")
        monkeypatch.setattr(eng, "is_adopted", lambda: True)
        ok, msg = eng.box_create()
        assert not ok and "adopted" in msg

    def test_stage_suijin_streams_repo_when_unmounted(self, monkeypatch):
        """Adopted containers have no live mount — the source tree must
        tar-stream to /opt/suijin (agent-vault/.venv EXCLUDED: secrets
        and 170MB never cross the boundary)."""
        import suijin.server.box.provision as prov
        from suijin.server.box import engine as bx2

        monkeypatch.setattr(bx2, "repo_root", lambda: "/home/user/src/suijin")
        monkeypatch.setattr(bx2, "detect_engine", lambda interactive=True: "docker")
        monkeypatch.setattr(
            bx2, "run_in_box", lambda cmd, timeout=600, engine=None: (1, "") if "pyproject" in cmd else (0, "")
        )
        streamed: dict[str, object] = {}

        class FakeTar:
            returncode = 0
            stdout = b"tree"
            stderr = b""

        import subprocess as real_sp

        def fake_run(argv, **kw):
            if argv[0] == "tar":
                streamed["host_tar"] = argv
                return FakeTar()
            streamed["box_argv"] = argv
            streamed["input"] = kw.get("input")
            return FakeTar()

        monkeypatch.setattr(real_sp, "run", fake_run)
        logs: list[str] = []
        assert prov._stream_repo_into_box(lambda m: logs.append(m))
        assert "--exclude=agent-vault" in streamed["host_tar"]
        assert "--exclude=.venv" in streamed["host_tar"]
        assert "-i" in streamed["box_argv"]  # stdin stream through docker
        assert any("streamed the source tree" in m for m in logs)


class TestVerbRegistered:
    def test_box_in_known_verbs(self):
        from suijin.modules.console.lib.cli import _KNOWN_VERBS, is_known_verb

        assert "box" in _KNOWN_VERBS and is_known_verb("box")
        assert "container" in _KNOWN_VERBS

    def test_shell_verb_registered(self):
        from suijin.server.box.cli import VERBS

        assert "shell" in VERBS


class TestCleanRowsAndCompat:
    """Field 2026-10-24: apt's pty progress redraws shredded the live
    build stream into diagonal scattered rows; and docker/root boxes
    ship without sudo. Both fixed for every engine."""

    def test_apt_becomes_quiet_pipe_mode_apt_get(self):
        from suijin.server.box.provision import _box_line

        out = _box_line("sudo apt install --no-install-recommends -y nmap")
        assert out.startswith("sudo apt-get install")
        assert "-q" in out and "Dpkg::Use-Pty=0" in out
        assert "nmap" in out

    def test_clean_stream_line_collapses_redraws(self):
        from suijin.server.box.provision import _clean_stream_line

        assert _clean_stream_line("Progress: [ 5%]\rProgress: [ 55%]\rProgress: [100%]") == "Progress: [100%]"
        assert _clean_stream_line("(Reading database ... 5%\x08\x08\x08 10%)") == "(Reading database ... 5% 10%)"
        assert "    " not in _clean_stream_line("a    b        c")

    def test_docker_create_retries_bare_when_mount_denied(self, monkeypatch):
        """BOXING FROM INSIDE A CONTAINER: the daemon resolves -v mounts
        against ITS host, where the inner repo path doesn't exist
        ('mounts denied') — create must retry WITHOUT the mount (the
        tar-stream fallback carries the source)."""
        import suijin.server.box.engine as eng

        runs: list[list] = []

        def fake_run(cmd, timeout=600):
            runs.append(cmd)
            if "-v" in cmd:
                return 1, "mounts denied: The path /opt/suijin/repo is not shared from the host"
            return 0, "container-id"

        monkeypatch.setattr(eng, "detect_engine", lambda interactive=True: "docker")
        monkeypatch.setattr(eng, "box_name", lambda: "suijin-box")
        monkeypatch.setattr(eng, "repo_root", lambda: "/opt/suijin/repo")
        monkeypatch.setattr(eng, "_run", fake_run)
        ok, out = eng.box_create()
        assert ok
        assert any("-v" in a for a in runs)  # attempt 1: mounted
        assert runs[-1].count("-v") == 0  # attempt 2: bare
        assert any("rm" in " ".join(map(str, a)) for a in runs[1:])  # cleaned the corpse

    def test_docker_box_exists_exact_name_match(self, monkeypatch):
        """Substring matching made 'suijin-box' match 'suijin-box-old' —
        exists must be an EXACT container-name line match."""
        import suijin.server.box.engine as eng

        monkeypatch.setattr(eng, "detect_engine", lambda interactive=True: "docker")
        monkeypatch.setattr(eng, "box_name", lambda: "suijin-box")
        monkeypatch.setattr(eng, "_run", lambda cmd, timeout=600: (0, "suijin-box-old\nother\n"))
        assert not eng.box_exists()
        monkeypatch.setattr(eng, "_run", lambda cmd, timeout=600: (0, "suijin-box-old\nsuijin-box\n"))
        assert eng.box_exists()

    def test_docker_enter_suijin_goes_through_login_shell(self, monkeypatch):
        """`docker exec -it X suijin` resolves against the IMAGE PATH,
        which lacks ~/.local/bin (pipx) — the menu action needs bash -lc
        so the profile dropin puts suijin on PATH (shell action is a real
        interactive bash and reads .bashrc, so it stays direct)."""
        import suijin.server.box.engine as eng

        monkeypatch.setattr(eng, "box_name", lambda: "suijin-box")
        monkeypatch.setattr(eng, "docker_argv", lambda *a: ["docker", *a])
        assert eng._enter_argv("suijin", eng.ENGINE_DOCKER) == [
            "docker",
            "exec",
            "-it",
            "suijin-box",
            "bash",
            "-lc",
            "suijin",
        ]
        assert eng._enter_argv("shell", eng.ENGINE_DOCKER) == ["docker", "exec", "-it", "suijin-box", "bash"]
        assert eng._enter_argv("suijin", eng.ENGINE_ORB) == ["orb", "-m", "suijin-box", "suijin"]

    def test_docker_context_pin_is_opt_in_only(self, monkeypatch):
        """Unpinned = PLAIN docker for everyone (no flags); the pin is
        the escape hatch for hijacked setups (orbstack's context)."""
        import suijin.server.box.engine as eng

        monkeypatch.setattr(eng, "docker_context_pin", lambda: "")
        monkeypatch.setattr(eng, "docker_host_pin", lambda: "")
        assert eng.docker_argv("ps") == ["docker", "ps"]
        monkeypatch.setattr(eng, "docker_context_pin", lambda: "desktop-linux")
        assert eng.docker_argv("ps") == ["docker", "--context", "desktop-linux", "ps"]

    def test_run_in_box_carries_the_pinned_context(self, monkeypatch):
        import suijin.server.box.engine as eng

        captured: dict[str, list] = {}
        monkeypatch.setattr(eng, "detect_engine", lambda interactive=True: "docker")
        monkeypatch.setattr(eng, "box_name", lambda: "suijin-box")
        monkeypatch.setattr(eng, "docker_context_pin", lambda: "desktop-linux")
        monkeypatch.setattr(eng, "_run", lambda cmd, timeout=600: (captured.setdefault("argv", cmd), (0, ""))[1])
        eng.run_in_box("true")
        assert captured["argv"][:3] == ["docker", "--context", "desktop-linux"]

    def test_docker_daemon_reports_the_pin_first(self, monkeypatch):
        import suijin.server.box.engine as eng

        monkeypatch.setattr(eng, "docker_context_pin", lambda: "desktop-linux")
        assert eng.docker_daemon() == "desktop-linux"
        monkeypatch.setattr(eng, "docker_context_pin", lambda: "")
        monkeypatch.setenv("DOCKER_HOST", "unix:///x/orbstack")
        assert eng.docker_daemon() == "orbstack"
        monkeypatch.delenv("DOCKER_HOST")
        monkeypatch.setattr(eng, "_run", lambda cmd, timeout=600: (0, "orbstack\n"))
        assert eng.docker_daemon() == "orbstack"

    def test_host_ca_sync_installs_anchors_on_filtered_networks(self, monkeypatch):
        """Intercepting networks (school/corp TLS filters) MITM the VM's
        HTTPS: the host trusts the filter root, the container doesn't —
        pip/curl died with CERTIFICATE_VERIFY_FAILED on docker-desktop.
        _sync_host_cas streams the host anchors in and refreshes the
        store; no anchors on plain networks is a quiet no-op."""
        import suijin.server.box.provision as prov

        monkeypatch.setattr(prov, "_host_ca_pem", lambda: "-----BEGIN CERT-----\nxyz\n-----END CERT-----\n")
        inbox: list[str] = []
        monkeypatch.setattr(
            prov.bx, "run_in_box", lambda cmd, timeout=600, engine=None: (inbox.append(cmd), (0, ""))[1]
        )

        import subprocess as real_sp

        class P:
            returncode = 0

        monkeypatch.setattr(real_sp, "run", lambda argv, **kw: P())
        logs: list[str] = []
        assert prov._sync_host_cas(lambda m: logs.append(m))
        assert any("update-ca-certificates" in c for c in inbox)
        assert any("anchors installed" in m for m in logs)

    def test_no_anchors_is_a_quiet_noop(self, monkeypatch):
        import suijin.server.box.provision as prov

        monkeypatch.setattr(prov, "_host_ca_pem", lambda: "")
        import subprocess as real_sp

        monkeypatch.setattr(real_sp, "run", lambda argv, **kw: (_ for _ in ()).throw(AssertionError("must not stream")))
        assert prov._sync_host_cas(lambda m: None)

    def test_absent_stage_is_dim_not_running(self):
        """st.get('ok') is None matched BOTH 'started' and ABSENT stages —
        not-started rows rendered white (the operator's exact complaint).
        The renderer must distinguish via key presence."""
        import inspect

        from suijin.server.box import tui as btui

        src = inspect.getsource(btui.Tui.build_screen)
        assert src.count('"ok" in st') >= 2  # tools style + the running branch
        assert 'st.get("ok") is None' not in src

    def test_confirm_phrase_is_forgiving(self):
        """The typed echo ate spaces for weeks — the destroy phrase was
        IMPOSSIBLE to confirm. The matcher now ignores separators and
        accepts 'delete' as a synonym; garbage bytes never land."""
        from suijin.server.box.tui import _confirm_phrase_ok as ok

        assert ok("destroy suijin-box", "destroy", "suijin-box")
        assert ok("destroysuijinbox", "destroy", "suijin-box")  # spaces eaten
        assert ok("DELETE SUIJIN-BOX", "destroy", "suijin-box")
        assert ok("delete suijinbox", "destroy", "suijin-box")
        assert ok("clean mine", "clean", "mine")
        assert not ok("destroy other-box", "destroy", "suijin-box")
        assert not ok("destroy", "destroy", "suijin-box")

    def test_stage_events_start_before_done(self):
        """The white 'running' row must come from a REAL start event —
        the first-not-done heuristic painted verify white before it ran
        (operator 2026-10-24: not-done = dim gray, always)."""
        import inspect

        from suijin.server.box import provision

        src = inspect.getsource(provision.build)
        # every runner call is preceded by a started event
        assert "_stage_evt(stage, None)" in src
        assert '_stage_evt("tools", None)' in src
        assert '_stage_evt("verify", None)' in src
        # and no first-not-done guessing remains in the tui renderer
        from suijin.server.box import tui as btui

        tsrc = inspect.getsource(btui.Tui.build_screen)
        assert "active_assigned" not in tsrc
        assert "a missing key is not a None start event" in tsrc

    def test_base_bootstrap_survives_root_without_sudo(self):
        """docker's kali image runs as root with no sudo binary — the
        bootstrap must adapt with $S instead of dying on `sudo:`."""
        import inspect

        from suijin.server.box import provision

        src = inspect.getsource(provision.stage_base)
        assert "command -v sudo" in src and "$S apt-get" in src

    def test_profile_writes_bashrc_too(self, fake, monkeypatch):
        """Tools must be on PATH in EVERY shell: profile.d covers login
        shells (our exec paths), .bashrc covers the interactive `box
        shell` session (operator ruling 2026-10-24)."""
        from suijin.server.box import engine as bx2
        from suijin.server.box import provision as prov

        cmds: list[str] = []

        def fake_run(cmd, timeout=600, engine=None):
            cmds.append(cmd)
            return 0, ""

        monkeypatch.setattr(bx2, "run_in_box", fake_run)
        assert prov.stage_profile(lambda _m: None)
        assert any("profile.d" in c for c in cmds)
        assert any(".bashrc" in c and "suijin-box path" in c for c in cmds)

    def test_a_broken_output_stream_is_reported_in_the_install_log(self, monkeypatch):
        """The pump thread used to end quietly on a stream error: the install
        looked finished with a short log. The error now lands in the log."""
        from suijin.server.box import provision

        class _Out:
            def __iter__(self):
                yield "line one\n"
                raise OSError("pipe broke")

        class _Proc:
            returncode = 0
            stdout = _Out()

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        monkeypatch.setattr(provision.bx, "box_cmd_argv", lambda cmd: ["sh", "-c", cmd])
        import subprocess as _sp

        monkeypatch.setattr(_sp, "Popen", lambda *a, **k: _Proc())
        logged = []
        ok, tail = provision._stream_install("apt-get install -y nmap", "nmap", logged.append)
        import time as _t

        for _ in range(100):
            if any("stream error" in str(x) for x in logged):
                break
            _t.sleep(0.02)
        assert any("stream error" in str(x) and "pipe broke" in str(x) for x in logged)
        assert ok is True and "line one" in tail
