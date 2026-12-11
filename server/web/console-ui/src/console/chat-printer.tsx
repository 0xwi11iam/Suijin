import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ArrowUp, Pause, Play } from "lucide-react";
import { Markdown } from "@/console/markdown";
import { JsonView } from "@/console/json-view";
import { TerminalOutput } from "@/console/terminal-output";

/* THE PRINTER (operator 2026-12-09, "that place is just a printer"): the chat and
 * engagement view prints what the agent did, in order, from the journal. Nothing
 * else. Blocks accumulate in state \u2014 a new prompt in the same chat never erases
 * the tool calls that came before it. */

export interface PrinterEvent {
  type: string;
  sequence?: number;
  id?: string;
  occurredAt?: string;
  text?: string;
  content?: string;
  message?: string;
  call?: { id?: string; name?: string; arguments?: unknown };
  result?: string;
  ts?: string;
}

type Block =
  | { kind: "user"; text: string; ts: string }
  | { kind: "thinking"; text: string; ts: string; started?: string; ended?: string }
  | { kind: "say"; text: string; ts: string }
  | { kind: "answer"; text: string; ts: string }
  | { kind: "tool"; id: string; name: string; args: unknown; output?: string; ts: string; hidden?: boolean }
  | { kind: "error"; text: string; ts?: string };

/** THE REDUCER IS INCREMENTAL: new events extend the last block when they continue
 * it (reasoning continues reasoning, deltas continue the answer) and append when
 * they start something new. Applied to the accumulated state \u2014 never a fresh
 * re-reduce \u2014 so old blocks can never vanish. */
function applyEvents(blocks: Block[], events: PrinterEvent[]): Block[] {
  const out = [...blocks];
  for (const e of events) {
    const ts = String(e.occurredAt || e.ts || "").slice(11, 19);
    const stamp = String(e.occurredAt || "");
    switch (e.type) {
      case "user":
        out.push({ kind: "user", text: String(e.text ?? e.content ?? ""), ts });
        break;
      case "say":
        out.push({ kind: "say", text: String(e.text ?? ""), ts });
        break;
      case "reasoning-delta": {
        const last = out[out.length - 1];
        if (last && last.kind === "thinking") {
          last.text += String(e.text ?? "");
          if (stamp) last.ended = stamp;
        } else {
          out.push({ kind: "thinking", text: String(e.text ?? ""), ts, started: stamp, ended: stamp });
        }
        break;
      }
      case "tool-start":
        out.push({ kind: "tool", id: String(e.call?.id ?? ""), name: String(e.call?.name ?? "tool"), args: e.call?.arguments, ts });
        break;
      case "tool-result": {
        const id = String(e.call?.id ?? "");
        let attached = false;
        for (let i = out.length - 1; i >= 0; i--) {
          if (out[i].kind === "tool" && (out[i] as { id: string }).id === id) {
            (out[i] as { output?: string }).output = String(e.result ?? "");
            attached = true;
            break;
          }
        }
        if (!attached) out.push({ kind: "tool", id, name: id, args: {}, output: String(e.result ?? ""), ts });
        break;
      }
      case "tool-job": {
        // THE JOB MARKER (operator 2026-12-09): the tool block hides from the
        // frontend from this moment — its result reaches the AI silently. Match the
        // job's OWN block (same tool name, still unfinished) so two tools in flight
        // never hide the wrong one.
        const jname = String((e as { name?: string }).name ?? "");
        for (let i = out.length - 1; i >= 0; i--) {
          const b = out[i];
          if (b.kind === "tool" && !b.output && (!jname || b.name === jname)) {
            (b as { hidden?: boolean }).hidden = true;
            break;
          }
        }
        break;
      }
      case "assistant-delta": {
        const last = out[out.length - 1];
        if (last && last.kind === "answer") last.text += String(e.text ?? "");
        else out.push({ kind: "answer", text: String(e.text ?? ""), ts });
        break;
      }
      case "error":
        out.push({ kind: "error", text: String(e.message ?? ""), ts: stamp0(e) });
        break;
      default:
        break; // notices, phase transitions \u2014 the journal carries what matters
    }
  }
  return out;
}

function stamp0(e: PrinterEvent): string {
  return String(e.occurredAt || e.ts || "").slice(11, 19);
}

function fmtSeconds(seconds: number): string {
  return seconds < 60 ? `${seconds.toFixed(1)}s` : `${Math.floor(seconds / 60)}m ${(seconds % 60).toFixed(1)}s`;
}

function ThinkingBlock({ text, ended, seconds }: { text: string; ended: boolean; seconds: number }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const place = useRef(0);
  // TYPEWRITER SMOOTHING (field 2026-12-08, "stream depending on inbound t/s"):
  // the backend delivers reasoning in big chunks; the display catches up at a fast
  // constant rate so it types as fast as the text comes instead of jumping.
  const shown = useRef(0);
  const [visible, setVisible] = useState(() => Math.min(text.length, 400));
  useEffect(() => {
    let raf = 0;
    const step = () => {
      setVisible(current => {
        if (current >= text.length) return current;
        const next = Math.min(text.length, current + Math.max(6, Math.ceil((text.length - current) / 24)));
        return next;
      });
      if (visibleRef.current < text.length) raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [text]);
  const visibleRef = useRef(0);
  visibleRef.current = Math.min(text.length, visible);
  // THE INNER SCROLL HOLDS (field 2026-12-08): re-renders and expand/collapse never
  // snap the reader to the top — their place in the reasoning is restored after
  // every content change. The place is only real if the scroll is recorded; the
  // old holder never wrote it, so the restore was a no-op and expanding reset to top.
  useLayoutEffect(() => {
    const el = box.current;
    if (el && place.current > 0) el.scrollTop = place.current;
  }, [text, open]);
  return <div className="min-w-0 my-2">
    <button type="button" onClick={() => setOpen(o => !o)} className="flex items-center gap-2 px-1 text-xs text-foreground/75 hover:text-foreground">
      {ended
        ? <span className="tabular-nums">Thought for {fmtSeconds(seconds)}</span>
        : <span className="inline-flex items-center gap-2"><span className="size-3.5 animate-spin rounded-full border-2 border-muted-foreground/30 border-t-foreground" /><span>Thinking</span></span>}
      <span className="text-muted-foreground/50">{open ? "\u25be" : "\u25b8"}</span>
    </button>
    {open && <div ref={box} onScroll={e => { place.current = e.currentTarget.scrollTop; }} data-printer-thinking className="mt-1 max-h-64 overflow-y-auto overscroll-contain px-1 text-xs leading-6 text-muted-foreground"><Markdown text={text.slice(0, visible)} muted /></div>}
  </div>;
}

function elapsedOf(blocks: Block[], index: number): number {
  const block = blocks[index] as { started?: string; ended?: string };
  const parse = (iso: string) => Date.parse(iso);
  const start = parse(block.started || "");
  const ended = parse(block.ended || "");
  if (start && ended && ended > start) return Math.max(0.1, (ended - start) / 1000);
  return Math.max(0.1, 0.1);
}

export function ChatPrinter({ events, sessionKey, working, paused, onSend, onTogglePause }: {
  events: PrinterEvent[];
  sessionKey: string;
  working: boolean;
  paused: boolean;
  onSend: (text: string) => void;
  onTogglePause: () => void;
}) {
  // ACCUMULATE, NEVER RE-REDUCE (field 2026-12-08, "why do the old tool calls
  // disappear"): blocks live in state and only grow. New events merge in by
  // sequence; switching chats resets the page to that chat's own journal.
  const [blocks, setBlocks] = useState<Block[]>([]);
  const last = blocks.at(-1);
  const lastSeq = useRef(0);
  useEffect(() => {
    setBlocks([]);
    lastSeq.current = 0;
  }, [sessionKey]);
  useEffect(() => {
    const fresh = events
      .filter(e => (e.sequence ?? 0) > lastSeq.current)
      .sort((a, b) => (a.sequence ?? 0) - (b.sequence ?? 0));
    if (!fresh.length) return;
    lastSeq.current = Math.max(...fresh.map(e => e.sequence ?? 0));
    setBlocks(current => applyEvents(current, fresh));
  }, [events]);
  const [draft, setDraft] = useState("");
  const page = useRef<HTMLDivElement>(null);
  const place = useRef(0);
  useLayoutEffect(() => {
    const el = page.current;
    if (el && place.current > 0) el.scrollTop = place.current;
  }, [blocks]);
  const ta = useRef<HTMLTextAreaElement>(null);
  const taHeight = draft ? Math.min(160, 22 + draft.split("\n").length * 24) : 24;

  const send = () => {
    const text = draft.trim();
    if (!text) return;
    onSend(text);
    setDraft("");
  };
  const thinkingSecs = useMemo(() => {
    const map: Record<number, number> = {};
    for (let i = 0; i < blocks.length; i++) {
      if (blocks[i].kind !== "thinking") continue;
      const b = blocks[i] as { started?: string; ended?: string };
      const parse = (iso: string) => Date.parse(iso);
      const start = parse(b.started || "");
      const ended = parse(b.ended || "");
      map[i] = start && ended && ended > start ? Math.max(0.1, (ended - start) / 1000) : Math.max(0.1, 0.1);
    }
    return map;
  }, [blocks]);
  return <div className="flex min-h-0 flex-1 flex-col" data-chat-printer>
    <div ref={page} className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
      <div className="mx-auto flex max-w-3xl flex-col gap-3">
        {blocks.map((block, index) => {
          switch (block.kind) {
            case "user":
              return <div key={`${sessionKey}-u-${index}`} className="flex justify-end"><div className="max-w-[70%] rounded-2xl border border-line/60 bg-field/60 px-4 py-2 text-[14px] text-foreground">{block.text}</div></div>;
            case "thinking":
              return <ThinkingBlock key={`th-${sessionKey}-${index}`} text={block.text} ended={!working || index !== blocks.length - 1} seconds={thinkingSecs[index] ?? 0.1} />;
            case "say":
              return <div key={`${sessionKey}-s-${index}`} className="px-1 text-[14px] text-foreground/90"><Markdown text={block.text} muted /></div>;
            case "answer":
              return <div key={`${sessionKey}-a-${index}`} className="px-1 text-[15px] text-foreground"><Markdown text={block.text} /></div>;
            case "tool":
              if ((block as { hidden?: boolean }).hidden) return null;
              return <div key={`${sessionKey}-t-${index}`} className="flex flex-col gap-2">
                <JsonView key={`j-${block.id}-${index}`} text={JSON.stringify({ tool: block.name, arguments: block.args }, null, 2)} maxHeight={520} label={`${block.name} call`} />
                {block.output !== undefined && <div className="rounded-lg bg-black px-3 py-2"><TerminalOutput text={block.output} /></div>}
              </div>;
            case "error":
              return <div key={`${sessionKey}-e-${index}`} role="alert" className="rounded-xl border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">{block.text}</div>;
            default:
              return null;
          }
        })}
        {/* TWO STATES ONLY (operator 2026-12-09): thinking — the collapsed thinking
            block carries its own spinner, no extra line; writing command — the say
            landed and the model is composing its tool call. Nothing while a tool
            runs (the block is on screen) and nothing when the turn ends. */}
        {working && last?.kind === "say" && <div className="flex items-center gap-2 px-1 text-xs text-muted-foreground" role="status" aria-label="Writing command">
          <span className="size-3.5 animate-spin rounded-full border-2 border-muted-foreground/30 border-t-foreground" />
          <span>writing command</span>
        </div>}
        {working && last?.kind === "tool" && <div className="flex items-center gap-2 px-1 text-xs text-muted-foreground" role="status" aria-label="Waiting on command">
          <span className="size-3.5 animate-spin rounded-full border-2 border-muted-foreground/30 border-t-foreground" />
          <span>waiting on command</span>
        </div>}
        {paused && <p className="px-1 text-xs text-muted-foreground">Paused</p>}
      </div>
    </div>
    <div className="px-[50px] pb-4">
      <div className="mx-auto flex w-full max-w-3xl items-center gap-2 rounded-xl border border-white/25 bg-black/70 px-3 py-1.5">
        <textarea
          ref={ta}
          value={draft}
          onChange={e => setDraft(e.target.value)}
          onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } }}
          placeholder="Add a message…"
          rows={1}
          style={{ height: taHeight }}
          className="min-h-5 w-full resize-none bg-transparent text-[13.5px] text-foreground placeholder:text-muted-foreground/60 outline-none"
        />
        {/* TWO CIRCLES, THE SPEC (operator 2026-12-09): pause/resume toggle + send.
            Prompts typed while the turn runs are queued and read at the next
            round boundary — sending never has to wait for the AI. */}
        <div className="flex shrink-0 items-center gap-2">
          {/* WHITE, NO CIRCLES (operator 2026-12-09): the whole element reads white. */}
          <button type="button" aria-label={paused ? "Resume" : "Pause"} title={paused ? "Resume" : "Pause"} onClick={onTogglePause}
            style={{ color: "#ffffff" }} className="grid size-8 place-items-center rounded-lg border border-white/30 bg-transparent text-white hover:border-white/60 hover:bg-white/10">
            {paused ? <Play className="size-4" /> : <Pause className="size-4" />}
          </button>
          <button type="button" aria-label="Send" disabled={!draft.trim()} onClick={send}
            style={{ color: "#ffffff" }} className="grid size-8 place-items-center rounded-lg border border-white/30 bg-transparent text-white disabled:opacity-40 hover:border-white/60 hover:bg-white/10">
            <ArrowUp className="size-4" />
          </button>
        </div>
      </div>
    </div>
  </div>;
}
