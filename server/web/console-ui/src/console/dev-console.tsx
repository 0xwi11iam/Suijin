import { useEffect, useRef, useState } from "react";

/* THE DEV CONSOLE (operator 2026-12-09): hidden in the UI — right-click the
 * Memory item in the rail and a draggable window opens. Commands run against
 * the backend directly, no AI call, no cost. The red cross closes it. */

interface Line {
  cmd: string;
  result: string;
}

export function DevConsole() {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState({ x: 24, y: 80 });
  const [lines, setLines] = useState<Line[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const drag = useRef<{ dx: number; dy: number } | null>(null);
  const out = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const openIt = () => setOpen(true);
    window.addEventListener("suijin-devconsole", openIt);
    return () => window.removeEventListener("suijin-devconsole", openIt);
  }, []);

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

  const run = async () => {
    const cmd = draft.trim();
    if (!cmd || busy) return;
    setBusy(true);
    setDraft("");
    try {
      // open <route> is frontend-side: navigate the console without a backend call
      if (cmd.startsWith("open ")) {
        const route = cmd.slice(5).trim();
        window.history.pushState({}, "", route);
        window.dispatchEvent(new PopStateEvent("popstate"));
        setLines(current => [...current, { cmd, result: `navigated to ${route}` }]);
        return;
      }
      const res = await fetch("/api/devconsole", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ command: cmd }) });
      const body = (await res.json()) as { result?: string };
      setLines(current => [...current, { cmd, result: String(body.result ?? "(no result)") }]);
    } catch (cause) {
      setLines(current => [...current, { cmd, result: cause instanceof Error ? cause.message : String(cause) }]);
    } finally {
      setBusy(false);
      requestAnimationFrame(() => { if (out.current) out.current.scrollTop = out.current.scrollHeight; });
    }
  };

  if (!open) return null;
  return <div data-dev-console style={{ left: pos.x, top: pos.y }} className="fixed z-[9999] w-[440px] overflow-hidden rounded-xl border border-white/15 bg-black/95 text-[12px] text-foreground shadow-2xl backdrop-blur">
    {/* drag bar + THE RED CROSS, TOP-LEFT (operator spec in the plan) */}
    <div className="flex items-center gap-2 border-b border-white/10 px-3 py-1.5" onPointerDown={e => { drag.current = { dx: e.clientX - pos.x, dy: e.clientY - pos.y }; }}>
      <button type="button" aria-label="Close dev console" onClick={() => setOpen(false)} className="grid size-5 shrink-0 place-items-center rounded text-red-500 hover:bg-red-500/15 hover:text-red-400">✕</button>
      <span className="select-none font-mono text-[11px] text-muted-foreground">dev console — backend only, no ai</span>
    </div>
    <div ref={out} className="max-h-72 min-h-24 overflow-y-auto px-3 py-2 font-mono leading-5">
      {lines.length === 0 && <p className="text-muted-foreground/60">commands run direct on the backend — try: help</p>}
      {lines.map((line, i) => <div key={i} className="mb-2">
        <p className="text-cyan-400">› {line.cmd}</p>
        <p className="whitespace-pre-wrap text-foreground/85">{line.result}</p>
      </div>)}
      {busy && <p className="text-muted-foreground/60">running…</p>}
    </div>
    <div className="border-t border-white/10 px-3 py-2">
      <input
        value={draft}
        onChange={e => setDraft(e.target.value)}
        onKeyDown={e => { if (e.key === "Enter") { e.preventDefault(); void run(); } }}
        placeholder="command…"
        spellCheck={false}
        className="w-full bg-transparent font-mono text-[12px] text-foreground placeholder:text-muted-foreground/50 outline-none"
      />
    </div>
  </div>;
}
