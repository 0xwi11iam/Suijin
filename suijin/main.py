import contextlib
import os
import sys
import time
import warnings

# Make sure the parent dir is on sys.path BEFORE any `from suijin import …`
# (this file lives at /app/suijin/main.py in the container; WORKDIR is
# /app/suijin, so the package root /app is NOT on the path at startup —
# the import below detonated with ModuleNotFoundError in docker run)
_pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _pkg_parent not in sys.path:
    sys.path.insert(0, _pkg_parent)

from suijin.server.platform.lib.config_models import CostCapWarning  # noqa: E402

warnings.filterwarnings("ignore", category=CostCapWarning)  # shown as ONE red line instead
# third-party deprecation noise (langgraph serializer advisory) — never actionable for the operator
warnings.filterwarnings("ignore", message=".*allowed_objects.*")  # any category — langchain uses its own base class

from rich.console import Console
from rich.panel import Panel

from suijin.server.redteam.lib.redteamer import main as redteamer_main

console = Console()


def main():
    # container verb support: `docker run image version` etc. — a KNOWN
    # CLI verb dispatches straight to the CLI instead of the interactive
    # TUI (unknown argv like pytest's is ignored — it's not for us)
    _argv = sys.argv[1:]
    if _argv and not _argv[0].startswith("-") and not _argv[0].endswith(".py"):
        from suijin.modules.console.lib.cli import is_known_verb

        if is_known_verb(_argv[0]):
            from suijin.modules.console.lib.cli import main as cli_main

            raise SystemExit(cli_main(_argv))

    from suijin.server.platform.lib.runtime import init_runtime

    init_runtime()  # explicit one-time init (Phase 0 contract)
    print(chr(27) + "[2J\033[H", end="")

    # Startup availability banner — warn about missing tools before the menu.
    try:
        from suijin.server.tools.lib.availability import startup_banner

        banner = startup_banner()
        if banner:
            console.print(f"[yellow]{banner}[/yellow]")
            print("\n")
    except Exception:
        pass

    try:  # the dragon boot banner — every TUI start
        from suijin.server.platform.lib.banner import render_boot_banner

        render_boot_banner(console)
    except Exception:
        pass
    print("\n")

    # No keypress gate: the menu is right there. The banner and the
    # availability notice are information, not a screen to dismiss —
    # making someone press Enter before every launch was pure friction.
    while True:
        print(chr(27) + "[2J\033[H", end="")
        with contextlib.suppress(Exception):  # the dragon, every redraw of the selector
            from suijin.server.platform.lib.banner import render_boot_banner

            render_boot_banner(console)
        # TWO MODES (operator 2026-12-19): Red Team and Settings. The old
        # advanced/basic spine, the Operator Tools menu, and the Swarm
        # Control row are retired — the CLI verbs behind them (load,
        # replay, clean, swarm …) keep working; only the menu rows died.
        # Resume lives inside Red Team (redteamer's Load Objective menu).
        console.print(Panel.fit("[bold white]Select Mode[/]", border_style="#30363d"))
        console.print("  [bold #ff5555]1.[/] [white]Red Team[/] [dim]— one agent, one engagement, deep[/]")
        console.print("  [bold yellow]2.[/] [white]Settings[/]")
        console.print("  [bold white]3.[/] [dim]Exit[/]")
        console.print("")

        try:
            c = input(" ").strip()
            # discard typeahead BEFORE dispatching: a stale newline from
            # this input() lands in the next screen's first key-read and
            # makes it flash-exit (settings/box-menu flash, field report)
            with contextlib.suppress(Exception):
                import termios as _termios

                _termios.tcdrain(0)
                _termios.tcflush(0, _termios.TCIFLUSH)
            if c == "1":
                redteamer_main()
            elif c == "2":
                from suijin.modules.console.lib import settings_tui

                settings_tui.main()
            elif c == "3":
                sys.exit(0)
        except (KeyboardInterrupt, EOFError):
            # Ctrl+C / Ctrl+D at the menu: leave quietly. Return, don't
            # sys.exit — the console owns this frame and has nothing left
            # to unwind.
            console.print("\n[dim]cancelled[/dim]")
            return
        except Exception as e:  # noqa: BLE001 — the selector is the primary
            # entrypoint: any mode crash gets ONE red panel, never a
            # traceback wall (Ctrl+D covered; corrupt state covered)
            console.print(
                Panel.fit(
                    f"[bold red]mode failed[/bold red] {type(e).__name__}: {e}\n[dim]details: outputs/logs/[/dim]",
                    border_style="red",
                )
            )
            try:
                from suijin.server.platform.lib.workspace import logs_dir

                d = logs_dir()
                d.mkdir(parents=True, exist_ok=True)
                with (d / "selector_crash.log").open("a") as f:
                    import traceback as _tb

                    f.write(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + f" {e!r}\n" + _tb.format_exc() + "\n")
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    main()
