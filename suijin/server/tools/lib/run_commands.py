"""Live run commands — the operator's always-on command box.

During an engagement the agent loop prints a constant stream; the operator
should still be able to steer it without waiting for a pause. RunBox starts
a daemon thread that reads stdin for the whole run: any line starting with
``/`` is dispatched instantly (``/state``, ``/report``, ``/approve 3``,
``/pause`` …), exactly like opencode's command box. Lines that don't start
with ``/`` become queued operator guidance, surfaced when the agent next
pauses.

Failure rules (non-negotiable):
- the box must NEVER break the run — every dispatch is fully guarded
- stdin may be a pipe (CI, tests) — the thread exits silently when it EOFs
- stop() is idempotent and thread-safe

Standalone by design: no imports from the runner (modular-ready).
"""

from __future__ import annotations

import contextlib
import os
import threading

from rich.console import Console

console = Console()


class RunBox:
    """Always-on slash-command listener for a live run."""

    def __init__(self, get_state=None, thread_id=None, config=None, console: Console | None = None):
        self._out = console or Console()
        self._get_state = get_state  # () -> dict, may return {}
        self._set_state = None  # (key, value) — wired by the redteamer for /compact
        self._thread_id = thread_id
        self._config = config or {}
        self._handlers: dict[str, callable] = {}
        self._guidance: list[str] = []  # queued plain-text operator input
        self._lock = threading.Lock()
        self._reader: threading.Thread | None = None
        self._stop = threading.Event()
        self._ask_mode = False  # a pending ask_operator: plain lines are answers
        self._pending_connect: str | None = None  # a pending /connect key prompt
        for name, fn in _default_handlers(self).items():
            self.register(name, fn)
        self.register("connect", self._cmd_connect)

    # ── ask mode ────────────────────────────────────────────────────

    def ask_mode(self, on: bool) -> None:
        """While an ask_operator waits, plain lines are consumed as the
        answer — suppress the guidance echo."""
        with self._lock:
            self._ask_mode = bool(on)

    # ── lifecycle ───────────────────────────────────────────────────

    def start(self) -> "RunBox":
        if self._reader is not None or self._stop.is_set():
            return self
        self._reader = threading.Thread(target=self._read_loop, name="suijin-runbox", daemon=True)
        self._reader.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    @property
    def alive(self) -> bool:
        return bool(self._reader and self._reader.is_alive() and not self._stop.is_set())

    # ── registration ────────────────────────────────────────────────

    def register(self, name: str, fn) -> None:
        """fn(args: str) -> None. Names are stored without the slash."""
        self._handlers[name.lstrip("/").lower()] = fn

    def commands(self) -> list[str]:
        return sorted(self._handlers)

    # ── operator guidance queue ─────────────────────────────────────

    def take_guidance(self) -> list[str]:
        with self._lock:
            out, self._guidance = self._guidance, []
        return out

    def inject_line(self, line: str) -> None:
        """A line from OUTSIDE the keyboard (the switchboard's wire door:
        a GUI say/answer for this run) — the same queue the reader feeds,
        the same lock, one discipline."""
        with self._lock:
            self._guidance.append(str(line or ""))

    # ── dispatch ────────────────────────────────────────────────────

    def dispatch(self, line: str) -> None:
        """Execute one input line. Fully guarded — never raises."""
        line = (line or "").strip()
        if not line:
            return
        if not line.startswith("/"):
            # /connect's key prompt: the NEXT plain line is the KEY —
            # consumed HERE, before guidance, so the key never becomes
            # operator guidance (never reaches the model, journal, .sje)
            pend = self._pending_connect
            if pend is not None:
                self._pending_connect = None
                self._finish_connect(pend, line)
                return
            with self._lock:
                self._guidance.append(line)
                pending = len(self._guidance)
            # ask mode: a pending ask_operator consumes the line as the
            # ANSWER — no guidance echo (it read like the answer was lost)
            if not self._ask_mode:
                self._out.print(
                    f"[dim]  ▸ queued as guidance ({pending} pending) "
                    "— it reaches the agent at the next pause, or use a /command now[/dim]"
                )
            return
        cmd, _, rest = line[1:].partition(" ")
        handler = self._handlers.get(cmd.lower())
        if handler is None:
            self._out.print(f"[yellow]  ▸ unknown /{cmd} — /help lists commands[/yellow]")
            return
        try:
            handler(rest.strip())
        except Exception as e:  # a broken command must never break the run
            self._out.print(f"[red]  ▸ /{cmd} failed: {e}[/red]")

    # ── /connect: join a remote mesh node (two-step key) ────────────

    def _cmd_connect(self, rest: str) -> None:
        """`/connect user@host [key]` — key on the line OR the next plain
        line (never guidance). Runs the join in a worker thread: ssh can
        take seconds and the reader must keep serving."""
        import threading as _th

        parts = rest.split()
        if not parts:
            known = self._known_mesh_hosts()
            self._out.print(
                "[bold cyan]mesh connect[/bold cyan] — join a remote session: /connect user@host"
                + (f"\n  known hosts: {', '.join(known)}" if known else "")
            )
            return
        spec = parts[0]

        # SUIJIN_WORKSPACE set (profiles, multi-install, test sandboxes) →
        # the FAR side's discovery must read the registry we actually wrote
        _rws = os.environ.get("SUIJIN_WORKSPACE") or None

        def _join(key: str):
            try:
                from suijin.server.agent.lib import mesh

                out = mesh.connect_remote(spec, key, remote_workspace=_rws)
                color = "red" if str(out).startswith("Error") else "green"
                self._out.print(f"  ▸ [bold {color}]{out}[/bold {color}]")
            except Exception as e:  # noqa: BLE001 — surfaced, never fatal
                self._out.print(f"  ▸ [bold red]connect failed: {e}[/bold red]")

        if len(parts) > 1:  # inline key (visible in scrollback — operator's choice)
            _th.Thread(target=_join, args=(parts[1],), daemon=True).start()
            return
        from suijin.server.agent.lib import mesh

        stored = mesh.host_key(spec)
        if stored:
            _th.Thread(target=_join, args=(stored,), daemon=True).start()
            return
        self._pending_connect = spec
        self._out.print(
            f"[bold cyan]mesh key for {spec}?[/bold cyan] type it as the next line "
            "(it is consumed here — it never reaches the agent) — Esc-line cancels"
        )

    def _finish_connect(self, spec: str, key: str) -> None:
        import threading as _th

        if not key.strip():
            self._out.print("  ▸ [yellow]connect cancelled[/yellow]")
            return

        _rws = os.environ.get("SUIJIN_WORKSPACE") or None

        def _join():
            try:
                from suijin.server.agent.lib import mesh

                out = mesh.connect_remote(spec.strip(), key.strip(), remote_workspace=_rws)
                color = "red" if str(out).startswith("Error") else "green"
                self._out.print(f"  ▸ [bold {color}]{out}[/bold {color}]")
            except Exception as e:  # noqa: BLE001
                self._out.print(f"  ▸ [bold red]connect failed: {e}[/bold red]")

        _th.Thread(target=_join, daemon=True).start()

    @staticmethod
    def _known_mesh_hosts() -> list[str]:
        with contextlib.suppress(Exception):
            from suijin.server.agent.lib import mesh

            return list({p.get("peer_id") for p in mesh.peers(refresh_now=True) if p.get("remote")})
        return []

    # ── reader thread ───────────────────────────────────────────────

    def _read_loop(self) -> None:
        import sys

        try:
            for line in sys.stdin:
                if self._stop.is_set():
                    break
                self.dispatch(line)
        except Exception:
            # stdin closed / not readable (piped CI, no TTY) — box goes quiet,
            # the run continues unaffected.
            return


# ── default command set ────────────────────────────────────────────


def _default_handlers(box: RunBox) -> dict:
    def help_(_args):
        box._out.print(
            "[bold]  run commands[/bold] [dim](live — agent keeps working)[/dim]\n"
            "    /state       agent state (phase, iterations)\n"
            "    /audit       audit trail summary\n"
            "    /note <text> write an engagement note now\n"
            "    /kb <query>  quick knowledge-base search\n"
            "    /report      force report generation\n"
            "    /sessions    saved sessions\n"
            "    /cost        token + cost tally\n"
            "    /approvals   HITL queue  ->  /approve <id> | /deny <id>\n"
            "    /scope       current target scopes\n"
            "    /pause       pause agent into guidance mode\n"
            "    /panic       kill everything now (suijin panic)\n"
            "    plain text   queued as guidance for the next pause"
        )

    def state(_args):
        st = (box._get_state or (lambda: {}))() or {}
        if not st:
            box._out.print("[dim]  ▸ no state yet[/dim]")
            return
        box._out.print(
            f"  ▸ phase={st.get('current_phase', '?')} "
            f"iters={st.get('current_iteration', '?')} "
            f"msgs={len(st.get('messages', []))}"
        )

    def audit(_args):
        from suijin.server.tools.lib.services import get as _service

        _service("red_audit_printer")()

    def note(args):
        from suijin.server.tools.lib.intel import write_note

        if not args:
            box._out.print("[yellow]  ▸ /note <text> — text required[/yellow]")
            return
        out = write_note(args, success=True, category="operator")
        box._out.print(f"[dim]  ▸ {out}[/dim]" if isinstance(out, str) else "[dim]  ▸ noted[/dim]")

    def kb(args):
        from rich.markup import escape

        from suijin.server.tools.lib.intel import search_kb

        if not args:
            box._out.print("[yellow]  ▸ /kb <query> — query required[/yellow]")
            return
        res = search_kb(args, limit=3)
        first = escape("\n".join(res.splitlines()[:6]))
        box._out.print(f"[dim]{first}[/dim]")

    def upload(args):
        """<path> — text-file upload into the agent's next context message.
        Relative paths resolve to the engagement home; absolute paths must
        exist on disk. Binary/encrypted/too-large files are REJECTED — the
        AI never sees them."""
        if not args:
            box._out.print("[yellow]  \u25b8 /upload <path> — file path required[/yellow]")
            return
        from pathlib import Path as _P

        path = _P(args.strip()).expanduser()
        if not path.is_absolute():
            from suijin.server.platform.lib.workspace import home_dir

            path = home_dir() / path
        if not path.is_file():
            box._out.print(f"[yellow]  \u25b8 not found: {path}[/yellow]")
            return
        size = path.stat().st_size
        if size > 50_000:
            box._out.print(f"[yellow]  \u25b8 too large ({size // 1024}KB > 50KB cap)[/yellow]")
            return
        raw = path.read_bytes()
        if b"\x00" in raw[:4096]:
            box._out.print("[yellow]  \u25b8 binary file — rejected (text only)[/yellow]")
            return
        try:
            text = raw.decode("utf-8")
        except (UnicodeDecodeError, ValueError):
            box._out.print("[yellow]  \u25b8 not UTF-8 decodable — rejected[/yellow]")
            return
        printable = sum(1 for ch in text if ch.isprintable() or ch in "\n\r\t")
        if printable / max(1, len(text)) < 0.7:
            box._out.print("[yellow]  \u25b8 mostly non-printable — rejected (encrypted or binary)[/yellow]")
            return
        # deliver as guidance: the agent receives it as its next context
        ext = path.suffix.lstrip(".") or "text"
        with box._lock:
            box._guidance.append(f"FILE UPLOAD — {path.name} ({size // 1024}KB):\n```{ext}\n{text[:48_000]}\n```")
        box._out.print(f"[green]  \u25b8 {path.name} queued for the agent ({size} bytes)[/green]")

    def compact(_args):
        """Force-compaction NOW — the operator's manual trigger. The next
        think call uses the compacted context (the gauge drops on the
        following request). Same engine as the automatic budget trigger:
        an AI summary (one bounded call), the digest as the honest fallback
        — the line below says which path ran."""
        from suijin.server.agent.lib.compact import compact as _compact
        from suijin.server.agent.lib.compact import history_chars as _hc

        st = (box._get_state or (lambda: {}))() or {}
        msgs = st.get("messages") or []
        if not msgs:
            box._out.print("[yellow]  \u25b8 no messages to compact[/yellow]")
            return
        pre = _hc(msgs)
        cfg = dict(box._config or {})

        def _summarise(prompt: str, max_tokens: int) -> str:
            from suijin.server.providers.lib import generate

            return str(
                generate([{"role": "user", "content": prompt}], {**cfg, "max_tokens_per_request": max_tokens}) or ""
            )

        def _report(info: dict) -> None:
            if info["path"] == "digest" and info.get("note"):
                box._out.print(f"[yellow]  \u25b8 AI summary unavailable ({info['note']}) — digest used[/yellow]")

        # OPERATOR FORCE: trigger=0 means compact NOW regardless of fill
        # level — the operator decides, not the threshold
        compacted = _compact(msgs, trigger_chars=0, summarize=_summarise, config=cfg, report=_report)
        post = _hc(compacted)
        if compacted is msgs:
            # honest no-op: WHAT floor blocked it, not a bare "0k"
            box._out.print(
                f"[yellow]  ▸ nothing older than the compact floor "
                f"(~{max(1, pre // 4 // 1000)}k tok in {len(msgs)} msgs — a conversation this small keeps everything)[/yellow]"
            )
            return
        # write the compacted messages back through the state setter
        if box._set_state:
            box._set_state("messages", compacted)
            box._out.print(
                f"[green]  ▸ compacted ~{pre // 4 // 1000}k → ~{post // 4 // 1000}k tok "
                f"({100 - post * 100 // pre}% reduction, {len(msgs) - len(compacted) + 1} msgs summarized)[/green]"
            )
        else:
            box._out.print("[yellow]  \u25b8 no state setter wired — compact not applied[/yellow]")

    def report(_args):
        from suijin.server.tools.lib.services import get as _service

        st = (box._get_state or (lambda: {}))() or {}
        _service("red_force_report")(None, box._thread_id, st, "live /report", box._config)
        box._out.print("[dim]  ▸ report saved (run continues)[/dim]")

    def sessions(_args):
        from suijin.server.tools.lib.services import get as _service

        _service("red_list_sessions")()

    def cost(_args):
        from suijin.server.providers.lib import get_usage

        u = get_usage()
        plan = (
            " [gold](coding plan: credits burned, USD shown is the PAYG-equivalent)[/gold]"
            if u.get("plan_billing")
            else ""
        )
        box._out.print(
            f"  ▸ calls={u['calls']} in={u['input_tokens']:,} out={u['output_tokens']:,} "
            f"≈${u['est_cost_usd']:.4f}" + ("" if u["priced"] else " [yellow](approximate)[/yellow]") + plan
        )

    def approvals(_args):
        from suijin.server.ops.lib.approvals import render_list

        box._out.print(render_list())

    def approve(args):
        from suijin.server.ops.lib.approvals import decide

        box._out.print(
            decide(int(args or 0), approve=True)
            if args.isdigit()
            else "[yellow]  ▸ /approve <id> — numeric id required[/yellow]"
        )

    def deny(args):
        from suijin.server.ops.lib.approvals import decide

        box._out.print(
            decide(int(args or 0), approve=False)
            if args.isdigit()
            else "[yellow]  ▸ /deny <id> — numeric id required[/yellow]"
        )

    def scope(_args):
        from suijin.server.ops.lib.governance import load_policy

        pol = load_policy()
        scopes = pol.get("allowed_target_scopes") or []
        if scopes:
            box._out.print("  ▸ " + ", ".join(scopes))
        else:
            box._out.print("  ▸ no policy file — every target allowed (see: suijin policy)")

    def pause(_args):
        import signal as _signal

        _signal._suijin_interrupted = True  # same flag the SIGINT handler sets
        box._out.print("[yellow]  ▸ pausing after the current step — guidance prompt next[/yellow]")

    def panic(_args):
        from suijin.server.ops.lib.panic import panic

        box._out.print(panic())

    def findings(_args):
        """Triage-grouped, severity-colored — the CyberStrike-parity panel."""
        from suijin.server.platform.lib.workspace import exploits_dir as _expits_dir
        from suijin.server.tools.lib.exploit_catalog import _load_index

        root = _expits_dir()
        if not root.is_dir():
            box._out.print("[dim]  ▸ no catalog yet — findings appear here as they're proven[/dim]")
            return
        groups: dict[str, list] = {}
        for eng_dir in sorted(root.iterdir(), reverse=True):
            if not eng_dir.is_dir():
                continue
            for e in (_load_index(eng_dir).get("entries") or {}).values():
                if isinstance(e, dict):
                    groups.setdefault(str(e.get("status", "?")).upper(), []).append((eng_dir.name, e))
        if not groups:
            box._out.print("[dim]  ▸ catalog is empty[/dim]")
            return
        order = ["CONFIRMED", "AI_CLAIMED", "DRAFT", "FAILED_REPRO", "FAILED_SYNTAX", "ABANDONED"]
        sev_color = {"CRITICAL": "bold red", "HIGH": "red", "MEDIUM": "bold yellow", "LOW": "yellow"}
        for status in order + sorted(set(groups) - set(order)):
            rows = groups.get(status, [])
            if not rows:
                continue
            head_color = {"CONFIRMED": "bold green", "AI_CLAIMED": "bold yellow"}.get(status, "dim")
            box._out.print(f"  [{head_color}]{status} ({len(rows)})[/{head_color}]")
            for eng, e in rows[:12]:
                sev = str(e.get("system_severity") or e.get("severity") or "").upper()
                c = sev_color.get(sev, "white")
                box._out.print(
                    f"    [{c}]{sev or '—':8}[/{c}] {e.get('id', '?')} {str(e.get('title', ''))[:60]}"
                    f"  [dim]{eng} · {e.get('class', '?')}[/dim]"
                )

    def h1(args):
        """`/h1 EXP-001` — copy a HackerOne-formatted report for the finding
        to the clipboard (or print it when no clipboard exists)."""
        from suijin.server.platform.lib.workspace import exploits_dir as _expits_dir
        from suijin.server.tools.lib.exploit_catalog import _load_index

        eid = args.strip().upper()
        if not eid:
            box._out.print("[yellow]  ▸ /h1 <EXP-id> — e.g. /h1 EXP-001 (see /findings)[/yellow]")
            return
        entry = None
        root = _expits_dir()
        for eng_dir in sorted(root.iterdir(), reverse=True) if root.is_dir() else []:
            for k, e in (_load_index(eng_dir).get("entries") or {}).items():
                if k == eid and isinstance(e, dict):
                    entry = (eng_dir, e)
                    break
            if entry:
                break
        if not entry:
            box._out.print(f"[yellow]  ▸ {eid} not found in any catalog[/yellow]")
            return
        eng_dir, e = entry
        sev = str(e.get("system_severity") or e.get("severity") or "medium").upper()
        poc_lines = "\n".join(f"{i}. `{s.get('cmd', '')}`" for i, s in enumerate(e.get("poc", []), 1))
        text = (
            f"## {e.get('title', 'Security issue')}\n\n"
            f"**Severity**: {sev}\n**Weakness class**: {e.get('class', 'unknown')}\n"
            f"**Target**: {e.get('target', '')}\n\n"
            f"### Summary\n{e.get('description', '') or '(see dossier)'}\n\n"
            f"### Steps to reproduce\n{poc_lines or '(see exploit.yaml)'}\n\n"
            f"**Expected result**: `{e.get('marker', '')}`\n\n"
            f"### Impact\n{e.get('description', '') or 'See summary.'}\n\n"
            f"### Remediation\nFix the underlying input handling per the weakness class above; "
            f"see the engagement dossier ({eid}/finding.md) for details."
        )
        copied = False
        import shutil
        import subprocess

        for cmd, argv in (
            ("pbcopy", ["pbcopy"]),
            ("wl-copy", ["wl-copy"]),
            ("xclip", ["xclip", "-selection", "clipboard"]),
        ):
            if shutil.which(cmd):
                try:
                    subprocess.run(argv, input=text.encode(), check=True, timeout=5)
                    copied = True
                    break
                except Exception:  # noqa: BLE001
                    pass
        if copied:
            box._out.print(f"[green]  ▸ {eid} as a HackerOne report → clipboard[/green]")
        else:
            box._out.print(f"[yellow]  ▸ no clipboard — printing (pipe it yourself):[/yellow]\n{text}")

    def out(args):
        """`/out` — list offloaded tool outputs; `/out <name-part>` — print one."""
        from suijin.server.platform.lib.workspace import toollogs_dir

        od = toollogs_dir()
        files = sorted(od.glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True) if od.is_dir() else []
        if not files:
            box._out.print("[dim]  ▸ no offloaded outputs[/dim]")
            return
        if not args:
            box._out.print("  ▸ recent offloaded outputs (full text on disk):")
            for f in files[:10]:
                box._out.print(f"    {f.name}  [dim]{f.stat().st_size:,} bytes[/dim]")
            box._out.print("[dim]    /out <name-part> prints one[/dim]")
            return
        part = args.strip().lower()
        match = next((f for f in files if part in f.name.lower()), None)
        if not match:
            box._out.print(f"[yellow]  ▸ no offloaded output matches {part!r}[/yellow]")
            return
        body = match.read_text(errors="ignore")
        box._out.print(f"[dim]  ▸ {match.name} ({len(body):,} chars) — head/tail:[/dim]")
        box._out.print(body[:2500] + ("\n…\n" + body[-800:] if len(body) > 3500 else ""))

    return {
        "help": help_,
        "upload": upload,
        "compact": compact,
        "state": state,
        "audit": audit,
        "note": note,
        "kb": kb,
        "report": report,
        "sessions": sessions,
        "cost": cost,
        "approvals": approvals,
        "approve": approve,
        "deny": deny,
        "scope": scope,
        "pause": pause,
        "panic": panic,
        "findings": findings,
        "h1": h1,
        "out": out,
    }


HINT = "[dim]  ▸ live commands: type /help anytime (agent keeps running) — /state /note /kb /pause /panic[/dim]"
