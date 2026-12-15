import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ArrowUp, Brain, Layers, Pause, Play } from "lucide-react";
import { Markdown } from "@/console/markdown";
import { JsonView } from "@/console/json-view";
import { TerminalOutput } from "@/console/terminal-output";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { Tooltip } from "@/components/ui/tooltip";
import { ModelCatalog, type CatalogModel } from "@/components/model-picker";
import { useModelCatalog } from "./use-model-catalog";
import { useBackendApi } from "@/api";
import { unconfiguredModelHint } from "./model-key-hint";
import { EffortPicker, ModelChip } from "./model-effort-picker";
import { fmtSeconds, thinkingSeconds } from "./thinking-duration";
import { safeJsonText } from "./json-pretty";
import { RenderBoundary } from "@/components/render-boundary";

/* THE PRINTER (operator 2026-12-09, "that place is just a printer"): the chat and
 * engagement view prints what the agent did, in order, from the journal. Nothing
 * else. Blocks accumulate in state \u2014 a new prompt in the same chat never erases
 * the tool calls that came before it. */

export interface PrinterEvent {
  type: string;
  sequence?: number;
  id?: string;
  occurredAt?: string;
  /** Reasoning stamps: the journal record's real thinking start/end (reload path). */
  started?: string;
  ended?: string;
  text?: string;
  content?: string;
  message?: string;
  call?: { id?: string; name?: string; arguments?: unknown };
  result?: string;
  ts?: string;
  /** Compaction: "running" while it works, "done" once the summary is in place. */
  state?: string;
  elapsedMs?: number;
}

type Block =
  | { kind: "user"; text: string; ts: string }
  | { kind: "thinking"; text: string; ts: string; started?: string; ended?: string }
  | { kind: "compacting"; state: "running" | "done"; elapsedMs?: number; ts: string }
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
    if (!e || typeof e !== "object") continue; // a malformed journal record is skipped, not fatal
    const ts = String(e.occurredAt || e.ts || "").slice(11, 19);
    const stamp = String(e.occurredAt || "");
    switch (e.type) {
      case "user":
        out.push({ kind: "user", text: String(e.text ?? e.content ?? ""), ts });
        break;
      case "say":
        out.push({ kind: "say", text: String(e.text ?? ""), ts });
        break;
      case "compaction": {
        // A running record updates the last compacting block in place; a done record
        // closes it. The conversation continues right after - nothing else changes.
        const state = e.state === "done" ? "done" : "running";
        const elapsedMs = typeof e.elapsedMs === "number" ? e.elapsedMs : undefined;
        const last = out[out.length - 1];
        if (last && last.kind === "compacting" && last.state === "running") {
          out[out.length - 1] = { ...last, state, elapsedMs };
        } else {
          out.push({ kind: "compacting", state, elapsedMs, ts });
        }
        break;
      }
      case "reasoning-delta": {
        const last = out[out.length - 1];
        // A RECORD event (it carries started/ended) re-delivers what already streamed
        // live: ONE DELIVERY — the say rule (transcript.ts) applied to reasoning. Keep
        // its stamps, never its text again; a thought that did NOT stream has the record
        // as its only delivery, and its text lands. A live delta carries only its
        // occurredAt — first stamps the start, last the end.
        const recordStarted = String(e.started || "");
        const recordEnded = String(e.ended || "");
        const isRecord = Boolean(recordStarted || recordEnded);
        const text = String(e.text ?? "");
        if (last && last.kind === "thinking") {
          if (isRecord) {
            if (!last.text || !(last.text === text || text.startsWith(last.text))) last.text += text;
            if (recordStarted && !last.started) last.started = recordStarted;
            if (recordEnded) last.ended = recordEnded;
          } else {
            last.text += text;
            if (stamp) last.ended = stamp;
          }
        } else {
          out.push({ kind: "thinking", text, ts, started: recordStarted || stamp, ended: recordEnded || stamp });
        }
        break;
      }
      case "tool-start":
        // An unnamed call is an unknown tool with an honest label, never a crash or a blank row.
        out.push({ kind: "tool", id: String(e.call?.id ?? ""), name: typeof e.call?.name === "string" && e.call.name ? e.call.name : "unknown tool", args: e.call?.arguments, ts });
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
  const ta = useRef<HTMLTextAreaElement>(null);
  const taHeight = draft ? Math.min(160, 22 + draft.split("\n").length * 24) : 24;

  /* THE MODEL+EFFORT PICKER (operator 2026-12-13, "add like the model thing just like the
   * one in the hero page"): the shared ModelChip + EffortPicker; the chip opens the model
   * catalog, a pick applies to THIS session and the label updates at once (reverting if
   * the backend refuses). The write path belongs to the page (onConfigureRuntime). */
  const chatApi = useBackendApi();
  const catalog = useModelCatalog({ backendId: chatApi.client.backendId, webFetchJson: chatApi.webFetchJson, connectionIdentity: runtime?.connectionIdentity ?? null });
  const [picked, setPicked] = useState<{ providerId?: string; model?: string; effort?: string }>({});
  const currentModel = picked.model ?? runtime?.model ?? "";
  const currentProvider = picked.providerId ?? runtime?.providerId ?? "";
  const currentEffort = picked.effort ?? runtime?.effort ?? "";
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
  const pickModel = (model: CatalogModel) => applyPick({ providerId: model.provider, model: model.id });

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
              return <div key={`${sessionKey}-e-${index}`} role="alert" className="rounded-xl border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">{block.text}</div>;
            default:
              return null;
          }
        })}
        </RenderBoundary>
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
    <div className="px-3 pb-4 sm:px-[50px]">
      {/* THE BAR WRAPS DETERMINISTICALLY (beta blocker 2026-12-13): at phone width the
          picker cluster takes its own full-width row above the textarea, and the textarea
          shares the second row with Pause/Send — usable width, Send inside the viewport.
          ≥sm keeps the single-row layout the tester passed at 1280. */}
      <div className="mx-auto flex w-full max-w-3xl flex-wrap items-center gap-x-2 gap-y-1.5 rounded-xl border border-white/25 bg-black/70 px-3 py-1.5">
        {onConfigureRuntime && <div className="order-1 flex min-w-0 w-full items-center gap-0.5 sm:w-auto sm:shrink-0">
          <DropdownMenu onOpenChange={open => { if (open) catalog.refreshIfStale(); }}>
            <Tooltip content="Choose model">
              <DropdownMenu.Trigger aria-label="Choose model" className="min-w-0">
                <ModelChip
                  providerId={currentProvider}
                  model={currentModel}
                  label={currentModel || "Model"}
                  hint={modelHint}
                  onClick={() => {}}
                  ariaLabel={`Model ${currentModel || "Model"}. Click to choose.`}
                  chipClassName="max-w-44 min-w-0 gap-1.5 px-2 py-1 text-xs text-muted-foreground-1 hover:bg-white/10 hover:text-foreground"
                />
              </DropdownMenu.Trigger>
            </Tooltip>
            <DropdownMenu.Content side="top" align="start" sideOffset={10} collisionPadding={12} className="console-model-picker ui-menu-surface flex w-[min(400px,calc(100vw-24px))] min-w-0 flex-col overflow-hidden font-sans">
              <ModelCatalog models={catalog.data?.models ?? []} selected={{ providerId: currentProvider, model: currentModel }} onSelect={pickModel} pending={catalog.isLoading} error={catalog.error ? String(catalog.error) : undefined} emptyMessage="No models available. Connect a provider to get started." />
            </DropdownMenu.Content>
          </DropdownMenu>
          <EffortPicker model={currentModel} effort={currentEffort} onPick={level => applyPick({ reasoningEffort: level })} triggerClassName="h-8 max-w-24 gap-1 px-1.5 text-xs font-[450] text-muted-foreground-1 hover:text-foreground" />
        </div>}
        <textarea
          ref={ta}
          value={draft}
          onChange={e => setDraft(e.target.value)}
          onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } }}
          placeholder="Add a message…"
          rows={1}
          style={{ height: taHeight }}
          className="order-2 min-h-5 min-w-[140px] flex-1 resize-none bg-transparent text-[13.5px] text-foreground placeholder:text-muted-foreground/60 outline-none"
        />
        {/* TWO CIRCLES, THE SPEC (operator 2026-12-09): pause/resume toggle + send.
            Prompts typed while the turn runs are queued and read at the next
            round boundary — sending never has to wait for the AI. */}
        <div className="order-3 ml-auto flex shrink-0 items-center gap-2 sm:ml-0">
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
