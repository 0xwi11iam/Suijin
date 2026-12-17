import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Brain, Layers, Pause, Play } from "lucide-react";
import { Markdown } from "@/console/markdown";
import { JsonView } from "@/console/json-view";
import { TerminalOutput } from "@/console/terminal-output";
import { Tooltip } from "@/components/ui/tooltip";
import { ChatInput } from "@/components/ui/chat-input";
import { useModelCatalog } from "./use-model-catalog";
import { useBackendApi } from "@/api";
import { unconfiguredModelHint } from "./model-key-hint";
import { useEffortLevels } from "./model-effort-picker";
import { fmtSeconds, thinkingSeconds } from "./thinking-duration";
import { safeJsonText } from "./json-pretty";
import { RenderBoundary } from "@/components/render-boundary";
import { applyEvents, type Block, type PrinterEvent } from "./printer-blocks";

/* THE PRINTER (operator 2026-12-09, "that place is just a printer"): the chat and
 * engagement view prints what the agent did, in order, from the journal. Nothing
 * else. Blocks accumulate in state \u2014 a new prompt in the same chat never erases
 * the tool calls that came before it. */

export type { Block, PrinterEvent } from "./printer-blocks";
export { applyEvents } from "./printer-blocks";

/** One red block per failure episode (operator 2026-12-17 redesign): the block
 *  MUTATES in place while the backend retries, and its countdown ticks every
 *  second locally from the delay the backend last reported - so it never
 *  freezes between records, whatever the retry band (5s, 10s, 30s). */
function ErrorBlock({ text, retrying, retryInSecs, interrupted }: { text: string; retrying?: boolean; retryInSecs?: number; interrupted?: boolean }) {
  // ALWAYS A COUNTDOWN (operator 2026-12-17): when the record carries a delay it
  // counts that down; when it does not, it still ticks - a running elapsed counter -
  // so the card is never frozen at "0s" while a retry is in flight.
  const [left, setLeft] = useState<number | null>(null);
  const [elapsed, setElapsed] = useState(0);
  useEffect(() => {
    setElapsed(0);
    if (!retrying) { setLeft(null); return; }
    if (!retryInSecs) { setLeft(null); const tick = setInterval(() => setElapsed(v => v + 1), 1000); return () => clearInterval(tick); }
    const until = Date.now() + retryInSecs * 1000;
    setLeft(Math.ceil(retryInSecs));
    const timer = setInterval(() => {
      const seconds = Math.max(0, Math.ceil((until - Date.now()) / 1000));
      setLeft(seconds);
      if (seconds <= 0) clearInterval(timer);
    }, 250);
    return () => clearInterval(timer);
  }, [retrying, retryInSecs, text]);   // a new record's text restarts the countdown
  const reason = text.replace(/^attempt \d+ failed[^)]*\)\s*[-—]?\s*/i, "").trim() || text;
  return <div role="alert" data-error-block="" className="rounded-xl border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
    <div className="flex items-baseline gap-2">
      {retrying && <span aria-hidden="true" className="size-2 shrink-0 animate-pulse self-center rounded-full bg-destructive" />}
      <span className="font-medium">{interrupted ? "Interrupted" : retrying ? "Retrying" : "Failed"}</span>
      {retrying && (left !== null
        ? <span className="tabular-nums text-destructive/85">in {left}s</span>
        : <span className="tabular-nums text-destructive/85">{elapsed}s</span>)}
    </div>
    <details className="mt-1">
      <summary className="cursor-pointer text-xs text-destructive/80">{reason.length > 120 ? reason.slice(0, 120) + "…" : reason}</summary>
      <p className="mt-1 whitespace-pre-wrap break-words text-xs text-destructive/80">{text}</p>
    </details>
  </div>;
}

function ThinkingBlock({ text, ended, seconds }: { text: string; ended: boolean; seconds: number | null }) {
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
  return <div className="min-w-0 my-1">
    {/* THINKING HEADER, THE OPERATOR'S POLISH (2026-12-13): tighter spacing (4px margins),
        a bigger label (14px), the Brain icon at the FRONT, no arrow at the back \u2014 the click
        alone toggles. */}
    <button type="button" onClick={() => setOpen(o => !o)} className="flex items-center gap-1.5 px-1 text-sm text-foreground/75 hover:text-foreground">
      <Brain aria-hidden="true" strokeWidth={1.5} className="size-3.5 shrink-0 text-muted-foreground/70" />
      {ended
        ? <span className="tabular-nums">{seconds === null ? "Thought" : `Thought for ${fmtSeconds(seconds)}`}</span>
        : <span className="inline-flex items-center gap-1.5"><span className="size-3 animate-spin rounded-full border-2 border-muted-foreground/30 border-t-foreground" /><span>Thinking</span></span>}
    </button>
    {open && <div ref={box} onScroll={e => { place.current = e.currentTarget.scrollTop; }} data-printer-thinking className="mt-1 max-h-64 overflow-y-auto overscroll-contain px-1 text-xs leading-6 text-muted-foreground"><Markdown text={text.slice(0, visible)} muted /></div>}
  </div>;
}

export function ChatPrinter({ events, sessionKey, working, paused, onSend, onTogglePause, runtime, onConfigureRuntime }: {
  events: PrinterEvent[];
  sessionKey: string;
  working: boolean;
  paused: boolean;
  onSend: (text: string) => void;
  onTogglePause: () => void;
  /** The session's model display: the session's own pick (survives a reload) or the global
   *  snapshot, merged with this composer's optimistic pick. */
  runtime?: { providerId?: string; model?: string; effort?: string; connectionIdentity?: string | null } | null;
  /** Present = this composer carries the model+effort picker. The surface owns the write:
   *  a rejected pick resolves rejected and the optimistic label reverts. */
  onConfigureRuntime?: (selection: { providerId?: string; model?: string; reasoningEffort?: string }) => Promise<unknown>;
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
  /* THE MODEL+EFFORT CONTROL (operator 2026-12-15, the chat input rebuild): the shared
   * ChatInput carries the provider icon, the model name and the effort; a pick applies to
   * THIS session's NEXT call and the label updates at once (reverting if the backend
   * refuses). The write path belongs to the page (onConfigureRuntime). */
  const chatApi = useBackendApi();
  const catalog = useModelCatalog({ backendId: chatApi.client.backendId, webFetchJson: chatApi.webFetchJson, connectionIdentity: runtime?.connectionIdentity ?? null });
  const [picked, setPicked] = useState<{ providerId?: string; model?: string; effort?: string }>({});
  const currentModel = picked.model ?? runtime?.model ?? "";
  const currentProvider = picked.providerId ?? runtime?.providerId ?? "";
  const currentEffort = picked.effort ?? runtime?.effort ?? "";
  // WHAT IS RUNNING vs WHAT RUNS NEXT (operator 2026-12-15): the effort control shows the
  // in-flight turn's level; a pick mutates only the NEXT call.
  const runningEffort = runtime?.effort ?? "";
  const efforts = useEffortLevels(currentModel);
  const modelHint = catalog.data ? unconfiguredModelHint({ providerId: currentProvider, model: currentModel }, catalog.data.models ?? []) : null;
  const applyPick = (selection: { providerId?: string; model?: string; reasoningEffort?: string }) => {
    if (!onConfigureRuntime) return;
    const previous = picked;
    setPicked({
      providerId: selection.providerId ?? previous.providerId,
      model: selection.model ?? previous.model,
      // THE LABEL REFLECTS A MODEL SWITCH AT ONCE (tester bug 2026-12-13): a new model may
      // refuse the carried effort — the backend resets it, so the chip stops claiming it
      // immediately instead of showing the stale level until the next poll.
      effort: selection.reasoningEffort ?? (selection.model && selection.model !== previous.model ? "" : previous.effort),
    });
    Promise.resolve(onConfigureRuntime(selection)).catch(() => setPicked(previous));
  };

  const send = () => {
    const text = draft.trim();
    if (!text) return;
    onSend(text);
    setDraft("");
  };
  const thinkingSecs = useMemo(() => {
    const map: Record<number, number | null> = {};
    for (let i = 0; i < blocks.length; i++) {
      const b = blocks[i];
      if (b.kind !== "thinking") continue;
      // THE NUMBER IS REAL OR THERE IS NO NUMBER (operator 2026-12-13): the journal's
      // own stamps, or no duration at all — never an invented 0.1s.
      const stamps = b as { started?: string; ended?: string };
      map[i] = thinkingSeconds(stamps.started, stamps.ended);
    }
    return map;
  }, [blocks]);
  return <div className="flex min-h-0 flex-1 flex-col" data-chat-printer>
    <div ref={page} className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
      <div className="mx-auto flex max-w-3xl flex-col gap-3">
        {/* THE TRANSCRIPT'S OWN BOUNDARY: one bad block never takes the whole conversation
            down; the composer below stays usable and the stream keeps arriving. */}
        <RenderBoundary key={sessionKey} label="Transcript">
        {blocks.map((block, index) => {
          switch (block.kind) {
            case "user":
              return <div key={`${sessionKey}-u-${index}`} className="flex justify-end"><div className="max-w-[70%] rounded-2xl border border-line/60 bg-field/60 px-4 py-2 text-[14px] text-foreground">{block.text}</div></div>;
            case "thinking":
              return <ThinkingBlock key={`th-${sessionKey}-${index}`} text={block.text} ended={!working || index !== blocks.length - 1} seconds={thinkingSecs[index] ?? null} />;
            case "compacting":
              // Same style as the thinking header: icon at the front, one line.
              return <div key={`cp-${sessionKey}-${index}`} data-compaction-block="" className="my-1 flex items-center gap-1.5 px-1 text-sm text-foreground/75">
                {block.state === "running"
                  ? <><span className="size-3 animate-spin rounded-full border-2 border-muted-foreground/30 border-t-foreground" aria-hidden="true" /><span>Compacting</span></>
                  : <><Layers aria-hidden="true" strokeWidth={1.5} className="size-3.5 shrink-0 text-muted-foreground/70" /><span className="tabular-nums">{typeof block.elapsedMs === "number" ? `Compacted in ${Math.max(1, Math.round(block.elapsedMs / 1000))}s` : "Compacted"}</span></>}
              </div>;
            case "say":
              return <div key={`${sessionKey}-s-${index}`} className="px-1 text-[14px] text-foreground/90"><Markdown text={block.text} muted /></div>;
            case "answer":
              return <div key={`${sessionKey}-a-${index}`} className="px-1 text-[15px] text-foreground"><Markdown text={block.text} /></div>;
            case "tool":
              if ((block as { hidden?: boolean }).hidden) return null;
              // ONE ROW, ONE BOUNDARY: a tool call that fails to render is a compact card in
              // its place; the rest of the transcript keeps printing.
              return <RenderBoundary key={`${sessionKey}-t-${index}`} label={`Tool call ${block.name || "unknown"}`} compact>
                <div className="flex w-full min-w-0 flex-col gap-2">
                  <JsonView key={`j-${block.id}-${index}`} text={safeJsonText({ tool: block.name, arguments: block.args })} maxHeight={520} label={`${block.name} call`} />
                  {block.output !== undefined && <div className="rounded-lg bg-black px-3 py-2"><TerminalOutput text={block.output} /></div>}
                </div>
              </RenderBoundary>;
            case "error":
              return <ErrorBlock key={`${sessionKey}-e-${index}`} text={block.text} retrying={block.retrying} retryInSecs={block.retryInSecs} interrupted={block.interrupted} />;
            default:
              return null;
          }
        })}
        </RenderBoundary>
        {/* TWO STATES ONLY (operator 2026-12-09): thinking — the collapsed thinking
            block carries its own spinner, no extra line; writing command — the say
            landed and the model is composing its tool call. Nothing while a tool
            runs (the block is on screen) and nothing when the turn ends. */}
        {/* THE SPINNER FOLLOWS THE REAL STATE (operator 2026-12-17): it runs only while the
            session is actually working AND the last thing on screen is a say or a tool -
            a tool's own row already carries its running state, and nothing shows once the
            turn ends. The state is the backend's, never a guess from block position. */}
        {working && last?.kind === "say" && <div className="flex items-center gap-2 px-1 text-xs text-muted-foreground" role="status" aria-label="Writing command">
          <span className="size-3.5 animate-spin rounded-full border-2 border-muted-foreground/30 border-t-foreground" />
          <span>writing command</span>
        </div>}
        {working && last?.kind === "tool" && last.running !== false && <div className="flex items-center gap-2 px-1 text-xs text-muted-foreground" role="status" aria-label="Waiting on command">
          <span className="size-3.5 animate-spin rounded-full border-2 border-muted-foreground/30 border-t-foreground" />
          <span>waiting on command</span>
        </div>}
        {paused && <p className="px-1 text-xs text-muted-foreground">Paused</p>}
      </div>
    </div>
    <div className="px-3 pb-4 sm:px-[50px]">
      {/* THE ONE CHAT INPUT (operator 2026-12-15): the shared ChatInput spans the thread
          width cap; attach · model+effort on the left, pause and send on the right. */}
      <div className="mx-auto w-full max-w-3xl">
        <ChatInput
          value={draft}
          onChange={setDraft}
          onSubmit={send}
          placeholder="Add a message…"
          canSend={Boolean(draft.trim())}
          ariaLabel="Message Suijin"
          model={onConfigureRuntime ? {
            providerId: currentProvider,
            model: currentModel,
            label: currentModel || "Model",
            efforts,
            effort: currentEffort,
            runningEffort,
            hint: modelHint,
            pending: catalog.isLoading,
            options: (catalog.data?.models ?? []).map(item => ({ id: item.id, providerId: item.provider, label: item.id })),
          } : undefined}
          trailing={<Tooltip content={paused ? "Resume agents" : "Pause agents"}>
            <button type="button" aria-label={paused ? "Resume" : "Pause"} onClick={onTogglePause} className="inline-flex size-7 shrink-0 items-center justify-center rounded-[var(--radius-control)] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground">
              {paused ? <Play aria-hidden="true" className="size-4" /> : <Pause aria-hidden="true" className="size-4" />}
            </button>
          </Tooltip>}
        />
      </div>
    </div>
  </div>;
}
