import { useEffect, useMemo, useRef, useState } from "react";
import { JsonView } from "@/console/json-view";
import {
  classifyResult,
  completeDraft,
  completionsFor,
  enterAction,
  helpEntries,
  inlineHint,
  jsonResult,
  navigateHistory,
  type HelpEntry,
} from "./dev-console-model";

/* THE DEV CONSOLE (operator 2026-12-09): the rail footer's terminal icon (and the
 * Memory right-click) open a draggable window. Commands run against the backend
 * directly, no AI call, no cost. THE OPERATOR'S ROUND (2026-12-13): the window
 * TEACHES — a first-open help line, a readable help list, autocomplete from the
 * backend's own command list, Up/Down history — and NEVER fails silently: unknown
 * commands, usage lines, refused writes, HTTP misses and network misses all print
 * here, in red. */

interface Line {
  cmd: string;
  result: string;
  kind: "ok" | "error";
}

const HELP_HINT = "type help for commands — drag to move, Esc closes";

export function DevConsole() {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState({ x: 24, y: 80 });
  const [lines, setLines] = useState<Line[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [entries, setEntries] = useState<HelpEntry[]>([]);
  const [history, setHistory] = useState<string[]>([]);
  // The walk carries the stashed draft: Down past the newest entry restores what was
  // typed before the first Up (Beta 2026-12-14).
  const [historyWalk, setHistoryWalk] = useState({ cursor: -1, draft: "" });
  const drag = useRef<{ dx: number; dy: number } | null>(null);
  const out = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const openIt = () => setOpen(true);
    window.addEventListener("suijin-devconsole", openIt);
    return () => window.removeEventListener("suijin-devconsole", openIt);
  }, []);

  useEffect(() => {
    if (!open) return;
    // KEEP THE WHOLE WINDOW ON SCREEN (phone widths): the remembered position plus the
    // window's own width may not fit a narrow viewport — pull it back inside.
    setPos(current => {
      const width = Math.min(460, window.innerWidth - 16);
      const height = Math.min(window.innerHeight * 0.8, 480);
      return {
        x: Math.max(0, Math.min(current.x, window.innerWidth - width - 8)),
        y: Math.max(0, Math.min(current.y, window.innerHeight - height - 8)),
      };
    });
    input.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  // THE COMPLETION SOURCE IS THE BACKEND'S OWN HELP (one list, no second opinion).
  // Read once per session; a miss leaves the list empty and the run path reports.
  useEffect(() => {
    if (!open || entries.length) return;
    void (async () => {
      try {
        const res = await fetch("/api/devconsole", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ command: "help" }) });
        const body = (await res.json()) as { result?: string };
        setEntries(helpEntries(String(body.result ?? "")));
      } catch {
        /* the run path surfaces misses; completion just stays empty until one works */
      }
    })();
  }, [open, entries.length]);

  useEffect(() => {
    const move = (e: PointerEvent) => {
      if (!drag.current) return;
      setPos({ x: Math.max(0, e.clientX - drag.current.dx), y: Math.max(0, e.clientY - drag.current.dy) });
    };
    const up = () => { drag.current = null; };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    return () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); };
  }, []);

  const commands = useMemo(() => entries.map((entry) => entry.name), [entries]);
  const matches = completionsFor(draft, commands);
  const hint = inlineHint(draft, entries);

  const run = async () => {
    const cmd = draft.trim();
    if (!cmd || busy) return;
    setBusy(true);
    setDraft("");
    setHistoryWalk({ cursor: -1, draft: "" });
    setHistory(current => (current[current.length - 1] === cmd ? current : [...current, cmd]));
    try {
      // open <route> is frontend-side: navigate the console without a backend call
      if (cmd.startsWith("open ")) {
        const route = cmd.slice(5).trim();
        window.history.pushState({}, "", route);
        window.dispatchEvent(new PopStateEvent("popstate"));
        setLines(current => [...current, { cmd, result: `navigated to ${route}`, kind: "ok" }]);
        return;
      }
      let res: Response;
      try {
        res = await fetch("/api/devconsole", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ command: cmd }) });
      } catch (cause) {
        const reason = cause instanceof Error ? cause.message : String(cause);
        setLines(current => [...current, { cmd, result: `${reason} — the console can't reach the backend; is the server running?`, kind: "error" }]);
        return;
      }
      if (!res.ok) {
        let message = `POST /api/devconsole answered HTTP ${res.status}`;
        const detail = await res.text().catch(() => "");
        try {
          const body = JSON.parse(detail) as { error?: string; detail?: string };
          if (body?.error || body?.detail) message += ` — ${body.error ?? body.detail}`;
        } catch {
          if (detail) message += ` — ${detail.slice(0, 160)}`;
        }
        setLines(current => [...current, { cmd, result: message, kind: "error" }]);
        return;
      }
      const body = (await res.json()) as { result?: string };
      const result = String(body.result ?? "(no result)");
      setLines(current => [...current, { cmd, result, kind: classifyResult(result) }]);
    } finally {
      setBusy(false);
      requestAnimationFrame(() => { if (out.current) out.current.scrollTop = out.current.scrollHeight; });
    }
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter") {
      event.preventDefault();
      // Enter COMPLETES a strict prefix of exactly one command (discover-by-typing);
      // anything else runs.
      if (enterAction(draft, commands) === "complete") {
        const next = completeDraft(draft, commands);
        if (next) { setDraft(next); return; }
      }
      void run();
    } else if (event.key === "Tab") {
      event.preventDefault();
      const next = completeDraft(draft, commands);
      if (next) setDraft(next);
    } else if (event.key === "ArrowUp" || event.key === "ArrowDown") {
      event.preventDefault();
      const step = navigateHistory(history, historyWalk, event.key === "ArrowUp" ? "up" : "down", draft);
      setDraft(step.text);
      setHistoryWalk({ cursor: step.cursor, draft: step.draft });
    }
  };

  if (!open) return null;
  // COMFORTABLE BESIDE A DESKTOP, USABLE ON A PHONE (operator 2026-12-16): the window
  // takes the width it can (460px is its size at 1280, the viewport minus its margins at
  // 390) and its body scrolls instead of the window overflowing.
  return <div data-dev-console style={{ left: pos.x, top: pos.y }} className="fixed z-[9999] flex max-h-[80dvh] w-[min(460px,calc(100vw-16px))] flex-col overflow-hidden rounded-xl border border-white/15 bg-black/95 text-[12px] text-foreground shadow-2xl backdrop-blur">
    {/* drag bar + THE RED CROSS, TOP-LEFT (operator spec in the plan) */}
    <div className="flex items-center gap-2 border-b border-white/10 px-3 py-1.5" onPointerDown={e => { drag.current = { dx: e.clientX - pos.x, dy: e.clientY - pos.y }; }}>
      <button type="button" aria-label="Close dev console" onClick={() => setOpen(false)} className="grid size-5 shrink-0 place-items-center rounded text-red-500 hover:bg-red-500/15 hover:text-red-400">✕</button>
      <span className="select-none font-mono text-[11px] text-muted-foreground">dev console — backend only, no ai</span>
    </div>
    <div ref={out} className="max-h-72 min-h-24 shrink overflow-y-auto px-3 py-2 font-mono leading-5">
      {lines.length === 0 && <p className="text-muted-foreground/60">{HELP_HINT}</p>}
      {lines.map((line, i) => <div key={i} className="mb-2">
        {/* EVERY OUTPUT IS LABELED WITH THE COMMAND THAT PRODUCED IT */}
        <p className="text-cyan-400">› {line.cmd}</p>
        {line.cmd === "help" && line.result.startsWith("commands:") ? (
          <ul aria-label="Commands" className="ml-3 mt-0.5 space-y-0.5 border-l border-white/10 pl-2">
            {helpEntries(line.result).map((entry) => (
              <li key={entry.name} className="flex min-w-0 flex-wrap items-baseline gap-x-2">
                <span className="shrink-0 text-cyan-300">{entry.usage}</span>
                {entry.description && <span className="min-w-0 text-muted-foreground">{entry.description}</span>}
              </li>
            ))}
          </ul>
        ) : jsonResult(line.result) ? (
          /* THE OPERATOR'S JSON RULE: every JSON on screen is a coloured, collapsible
             tree, never a raw one-line dump. */
          <div className="rounded-md bg-black/60 px-1 py-0.5"><JsonView value={jsonResult(line.result)!.parsed} maxHeight={220} bare /></div>
        ) : (
          <p className={`whitespace-pre-wrap ${line.kind === "error" ? "text-red-400" : "text-foreground/85"}`}>{line.result}</p>
        )}
      </div>)}
      {busy && <p className="text-muted-foreground/60">running…</p>}
    </div>
    {matches.length > 0 && <div className="flex flex-wrap gap-1 border-t border-white/10 px-3 pt-2">
      {matches.slice(0, 8).map(match => (
        <button key={match} type="button" tabIndex={-1} title={entries.find(entry => entry.name === match)?.description ?? ""} onClick={() => { setDraft(match); input.current?.focus(); }} className="rounded border border-white/10 bg-white/5 px-1.5 py-0.5 font-mono text-[11px] text-cyan-300 hover:bg-white/10">{match}</button>
      ))}
    </div>}
    <div className="border-t border-white/10 px-3 py-2">
      <input
        ref={input}
        value={draft}
        onChange={e => setDraft(e.target.value)}
        onKeyDown={onKeyDown}
        placeholder="command…"
        aria-label="Command"
        aria-describedby="dev-console-hint"
        spellCheck={false}
        className="w-full bg-transparent font-mono text-[12px] text-foreground placeholder:text-muted-foreground/50 outline-none"
      />
      {/* THE INLINE HINT (operator 2026-12-16): while typing, what matches and what each
          does, in the backend's own words; an exact verb shows its usage line. */}
      <p id="dev-console-hint" data-hint-kind={hint.kind} className={`mt-1 truncate font-mono text-[11px] ${hint.kind === "usage" ? "text-cyan-300/90" : "text-muted-foreground/70"}`}>{hint.text}</p>
    </div>
  </div>;
}
