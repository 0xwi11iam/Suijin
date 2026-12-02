import { SourceChip } from "@/components/ui/activity-chip";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Markdown } from "./markdown";
import { Brain, ChevronRight, FileSearch, FileText, Globe, Search, Terminal, Wrench, ListChecks, PencilLine, Users, MessageSquare, Clock, Database } from "lucide-react";
import { ActivityRow } from "./activity-row";
import { ActivityIndicator, ActivityMark } from "./loading-state";
import { presentToolCall } from "./tool-presentation";
import { toolRowTitle, filePathFromCall, exploitBoxFromResult, engagementCardFromResult, type ExploitBox, type EngagementCard } from "./tool-row";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { toolLabels, type ToolLabels } from "./tool-labels";
import { toolCallStatus } from "./tool-call-status";
import { TerminalOutput } from "./terminal-output";
import type { ToolCallState } from "./transcript";
import "./tool-activity.css";
import { Disclosure } from "@/components/ui/disclosure";
import { JsonView } from "@/console/json-view";

function toolKind(name: string) {
  if (/todo|plan|checklist/i.test(name)) return { Icon: ListChecks, label: "Plan" };
  if (/spawn|delegate|agent.*create/i.test(name)) return { Icon: Users, label: "Agents" };
  if (/message|send.*agent/i.test(name)) return { Icon: MessageSquare, label: "Messages" };
  if (/browser|web|fetch|http/i.test(name)) return { Icon: Globe, label: "Web" };
  if (/search|grep|find/i.test(name)) return { Icon: Search, label: "Search" };
  if (/bash|shell|exec|terminal|command/i.test(name)) return { Icon: Terminal, label: "Commands" };
  if (/write|edit|patch/i.test(name)) return { Icon: PencilLine, label: "Edits" };
  if (/read|file/i.test(name)) return { Icon: FileText, label: "Files" };
  if (/review|scan|analy/i.test(name)) return { Icon: FileSearch, label: "Review" };
  if (/wait|sleep/i.test(name)) return { Icon: Clock, label: "Waiting" };
  if (/memory|store|database/i.test(name)) return { Icon: Database, label: "Memory" };
  return { Icon: Wrench, label: "Tools" };
}
function ToolIcon({ name }: { name: string }) {
  const { Icon } = toolKind(name);
  return <Icon aria-hidden="true" className="size-3.5" />;
}

// Compatibility export: semantic details and raw payloads share one safe formatter.
export { toolPresentationText as toolPayloadText } from "./tool-presentation";

function toolTitle(call: ToolCallState, labels: ToolLabels): string {
  return toolRowTitle(
    { name: call.name, arguments: call.arguments, result: call.result, isRunning: call.isRunning, status: presentToolCall(call).status },
    labels,
  );
}

const SEVERITY_CLASS: Record<string, string> = {
  CRITICAL: "border-destructive/60 text-destructive",
  HIGH: "border-orange-400/50 text-orange-300",
  MEDIUM: "border-amber-400/50 text-amber-300",
  LOW: "border-sky-400/50 text-sky-300",
  INFO: "border-border text-muted-foreground",
};

/** The one card a CONFIRMED exploit earns (operator ruling 2026-11-28): verdict, id,
 *  severity, title, asset — no YAML pane, no buttons. Everything else stays JSON. */
function ExploitCard({ box, running }: { box: ExploitBox; running: boolean }) {
  return <div data-exploit-box="" className="space-y-1.5 rounded-lg border border-border bg-muted/30 px-3.5 py-3">
    <div className="flex items-center gap-2 text-[11px] font-medium tracking-wide">
      <span className={`rounded border px-1.5 py-0.5 ${SEVERITY_CLASS[box.severity] ?? SEVERITY_CLASS.INFO}`}>{box.severity}</span>
      <span className="font-mono text-muted-foreground">{box.expId} · CVSS {box.cvss}</span>
      {running && <span className="text-muted-foreground/70">· running…</span>}
    </div>
    <p className="text-sm font-medium leading-5 text-foreground">{box.title}</p>
    {box.target && <p className="font-mono text-[11px] text-muted-foreground">{box.target}</p>}
  </div>;
}

/** The started-engagement card: built from the tool result, never from the model's words. */
function EngagementCardView({ card }: { card: EngagementCard }) {
  return <div data-engagement-card="" className="space-y-1.5 rounded-lg border border-border bg-muted/30 px-3.5 py-3">
    <div className="flex items-center gap-2 text-[11px] font-medium tracking-wide text-muted-foreground uppercase">
      <span className="inline-block size-1.5 rounded-full bg-emerald-500" /> Engagement started
    </div>
    <p className="text-sm font-medium leading-5 text-foreground">{card.title}</p>
    {card.target && <p className="font-mono text-[11px] text-muted-foreground">{card.target}</p>}
    <Button asChild size="sm" variant="accent" className="mt-1"><Link to={card.path}>Open engagement</Link></Button>
  </div>;
}


/** File tools open to the path, nothing else (operator ruling 2026-11-28). */
function FilePathBody({ path, running }: { path: string; running: boolean }) {
  return <div data-file-path="" className="rounded-lg border border-border bg-muted/30 px-3.5 py-2.5">
    <p className="truncate font-mono text-xs leading-5 text-foreground" title={path}>{path}</p>
    {running && <p className="pt-0.5 text-[11px] text-muted-foreground">working…</p>}
  </div>;
}

function ToolDetails({ call }: { call: ToolCallState }) {
  const box = exploitBoxFromResult(call.result);
  if (box) return <ExploitCard box={box} running={call.isRunning} />;
  const path = filePathFromCall(call);
  if (path) return <FilePathBody path={path} running={call.isRunning} />;
  const view = presentToolCall(call);
  // THE CALL AND ITS OUTPUT, IN THE OPEN (operator 2026-11-30: "printed json in the UI,
  // no truncation or hidden. In a box below show the output").
  // OUTPUT IS A TERMINAL (operator 2026-12-02: "the output is just a colored terminal showing
  // the output directly, exactly what the command brought back, no truncation or modification").
  // The call's arguments stay a JSON tree; the result is never parsed, re-shaped or capped —
  // it is the text the tool returned, colours preserved, full length.
  const output = view.output ?? view.rawResult;
  if (!view.command && !view.source) return (
    <div className="space-y-3 pt-2">
      {view.input && <JsonView key={`${call.id}-input`} label={`${call.name} input`} text={view.input} maxHeight={320} />}
      {view.rawArguments && <JsonView text={view.rawArguments} maxHeight={320} />}
      {output !== undefined
        ? <TerminalOutput text={output || (call.isRunning ? "Waiting for output…" : "No output")} label={`${call.name} output`} />
        : call.isRunning && <TerminalOutput text="Waiting for output…" />}
    </div>
  );
  return <div className="space-y-3">
    {/* STDIN + STDOUT, NOTHING ELSE (operator 2026-12-02: "stdin: command / stdout: whatever
        it showed / nothing else / nothing we stick on"). One box: the command, a blank line,
        then exactly what it printed. No "Shell" label, no "Output" label, no metadata, no cap. */}
    {view.command && <div className="overflow-hidden rounded-lg border border-border bg-muted/30 text-xs">
      <pre aria-label={`${call.name} command`} className="whitespace-pre-wrap break-words px-3 py-3" style={{ fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" }}>{`$ ${view.command}\n\n${output ?? (call.isRunning ? "…" : "")}`}</pre>
    </div>}
    {view.source && <div className="overflow-hidden rounded-lg border border-border bg-muted/30 text-xs">
      <pre aria-label={`${call.name} source`} className="whitespace-pre-wrap break-words px-3 py-3" style={{ fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" }}>{view.source}</pre>
    </div>}
    {view.output !== undefined && !view.command && !view.source && <TerminalOutput text={view.output || (call.isRunning ? "Waiting for output…" : "No output.")} label={`${call.name} output`} />}
    {view.input && !view.command && !view.source && <JsonView key={`${call.id}-input`} label={`${call.name} input`} text={view.input} maxHeight={256} />}
    {view.metadata.length > 0 && <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted-foreground">{view.metadata.map(item => <span key={item.label}>{item.label}: {item.value}</span>)}</div>}
    <Disclosure summary="Raw details" triggerClassName="py-1 text-[11px] text-muted-foreground">
      <div className="space-y-3 pt-2">{view.rawArguments && <JsonView text={view.rawArguments} maxHeight={256} />}{view.rawResult && <JsonView text={view.rawResult} maxHeight={360} />}</div>
    </Disclosure>
  </div>;
}

function ToolResult({ call, labels }: { call: ToolCallState; labels: ToolLabels }) {
  const status = presentToolCall(call).status;
  return <ActivityRow rowKey={call.id} icon={call.isRunning ? <ActivityMark compact /> : <ToolIcon name={call.name} />} title={toolTitle(call, labels)} status={status === "Error" || status === "Stopped" ? status : ""} running={call.isRunning} failed={status === "Error"}><ToolDetails call={call} /></ActivityRow>;
}

/** How far from the end (px) still counts as "at the end". A few pixels, no more: one line is 24px,
 *  and a reader who scrolls back by a line has scrolled back (a 24px tolerance pulled them straight
 *  back down — measured 2026-11-28). */
const FOLLOW_SLACK = 4;

/**
 * The model's reasoning, in light grey, following its own stream: the newest line stays in view
 * while it arrives, and the moment the reader scrolls back the stream waits for them (operator
 * 2026-11-28: "make the reasoning stream auto scroll as fast as it streams and user can scroll
 * back if needed"). A finished block opens at its beginning, like any other text.
 */
function ReasoningStream({ text, live }: { text: string; live: boolean }) {
  const box = useRef<HTMLDivElement>(null);
  // NO AUTO-SCROLL, PERIOD (operator 2026-11-30: "no more auto scroll for the thinking"):
  // the box stays where the reader put it; the newest text is one wheel away.
  const following = useRef(false);
  useLayoutEffect(() => {}, [text, live]);
  return (
    <div
      ref={box}
      data-reasoning=""
      data-following={live && following.current ? "" : undefined}
      onScroll={event => {
        const element = event.currentTarget;
        following.current = element.scrollHeight - element.scrollTop - element.clientHeight < FOLLOW_SLACK;
      }}
      className="console-tool-reasoning max-h-48 overflow-y-auto overscroll-contain break-words text-xs leading-6 text-muted-foreground"
    >
      <Markdown text={text} muted />
    </div>
  );
}

/** The reader's own open/closed choice survives the dock's remounts. Without this the row
 * reopened itself after every remount ("not hideable", operator screenshot 2026-12-01). */
const toolOpenMemory = new Map<string, boolean>();

/** "3.4s" / "2m 05.1s" — one decimal, the way the operator asked for it. */
function fmtSeconds(value: number): string {
  return value < 60 ? `${value.toFixed(1)}s` : `${Math.floor(value / 60)}m ${(value % 60).toFixed(1)}s`;
}

/** One activity row per batch combines live status, latest operation and history. */
export function ToolActivity({ calls, reasoning, working = false, showLatest = false, startedAt, endedAt }: { calls: ToolCallState[]; reasoning?: string; working?: boolean; showLatest?: boolean; startedAt?: string; endedAt?: string }) {
  // CLOSED BY DEFAULT, TOGGLEABLE (operator 2026-12-01: "Json tool calls and responds are not
  // auto hidden. stay open the entire time and are not hideable") — the row summarises the call;
  // opening it shows the JSON and the output. A previous ruling made every batch with a call
  // default-open, which left the transcript walled in visible payload.
  const rowKey = calls[0]?.id ?? (reasoning ? "reasoning" : "");
  const [touched, setTouched] = useState<boolean | undefined>(() => (rowKey ? toolOpenMemory.get(rowKey) : undefined));
  const expanded = touched ?? false;
  const setExpanded = (value: boolean) => { setTouched(value); if (rowKey) toolOpenMemory.set(rowKey, value); };
  const [labels, setLabels] = useState<ToolLabels>({});
  // THE ELAPSED IN THE HEADER (operator 2026-11-30: thinking hidden by default, "shows how
  // many seconds have elapsed when hidden" — to one decimal, ticking while live)
  const [now, setNow] = useState(Date.now());
  useEffect(() => { if (!working) return; const id = window.setInterval(() => setNow(Date.now()), 100); return () => window.clearInterval(id); }, [working]);
  const since = Date.parse(startedAt ?? "");
  const elapsed = Number.isFinite(since) ? Math.max(0, (now - since) / 1000) : undefined;
  // "Thought for 3.7s" when finished (operator 2026-12-02): the elapsed freezes at the batch's
  // end instead of counting on, and a live batch reads "Thinking for 3.4s".
  const endSince = Date.parse(endedAt ?? "");
  const finishedElapsed = Number.isFinite(endSince) && Number.isFinite(since)
    ? Math.max(0, (endSince - since) / 1000)
    : elapsed;
  useEffect(() => { let live = true; toolLabels().then(map => { if (live) setLabels(map); }); return () => { live = false; }; }, []);
  if (!calls.length && !reasoning) return null;
  const running = calls.filter(call => call.isRunning);
  const failed = calls.filter(call => toolCallStatus(call) === "Error").length;
  const active = running.length > 0 || working;
  const sources = recordedSources(calls.filter(call => toolCallStatus(call) === "Done"));
  const latest = showLatest || active ? running.at(-1) ?? calls.at(-1) : undefined;
  const history = calls.filter(call => call !== latest);
  // A reasoning-only batch is a thought, not a tool: no wrench (operator screenshot
  // 2026-11-29 — every Thinking row carried the spanner).
  const GroupIcon = calls.length ? toolKind(latest?.name ?? calls[0]?.name ?? "tools").Icon : Brain;
  const hasBrain = !calls.length;
  // Nothing to show at all — no tools, no reasoning, not working (the stray
  // empty bullet row, operator screenshot 2026-11-29) — render nothing.
  if (!calls.length && !reasoning && !active) return null;
  return <section className="console-tool-activity" aria-label="Tool activity" data-active={active || undefined} data-latest-tool={latest ? "true" : undefined}>
    {/* ACTIVE BATCHES STAY OPEN (field 2026-11-17: streaming re-mounts reset
      the disclosure state — "Thinking…" collapsed instantly and the operator
      could never read the reasoning. An active batch shows its reasoning and
      tool details live; finished batches keep the manual toggle.) */}
    {(() => {
      const card = calls.map(call => engagementCardFromResult(call.result)).find(Boolean);
      const box = calls.map(call => exploitBoxFromResult(call.result)).find(Boolean);
      return (card || box) ? (
        <div className="space-y-2 py-1">
          {card && <EngagementCardView card={card} />}
          {box && <ExploitCard box={box} running={false} />}
        </div>
      ) : null;
    })()}
    <Disclosure open={expanded} onOpenChange={setExpanded} triggerClassName="group/tool-history inline-flex w-full min-w-0 items-center gap-2 rounded-[var(--radius-control)] py-1 text-left text-xs text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring" summary={<>
      {active ? <ActivityMark compact /> : <GroupIcon aria-hidden="true" className="size-3.5 shrink-0" />}
      {/* reasoning-only batches skip the label: the turn's status row above already
          says "Thinking for Ns", and the streamed text sits right below (2026-11-29 beta:
          the page showed the word twice) */}
      {/* live with nothing yet — the bare spinner (operator screenshot 2026-11-29) — still says what it is */}
      {active && !calls.length && <span className="console-working-label shrink-0">Thinking for{elapsed !== undefined && <span className="tabular-nums"> {fmtSeconds(elapsed)}</span>}</span>}
      {active && calls.length > 0 && <span className="console-working-label shrink-0">Working…</span>}
      {latest ? <span className="min-w-0 truncate" title={toolTitle(latest, labels)}>{active ? `· ${latest.isRunning ? presentToolCall(latest).title : toolTitle(latest, labels)}` : toolTitle(latest, labels)}</span> : !active && <span>{calls.length ? `${calls.length} tool call${calls.length === 1 ? "" : "s"}` : "Thought for"}{!calls.length && finishedElapsed !== undefined && <span className="tabular-nums"> {fmtSeconds(finishedElapsed)}</span>}</span>}
      {latest && calls.length > 1 && <span className="shrink-0 text-muted-foreground/70">· {calls.length} tool calls</span>}
      {!latest && running.length > 0 && <span role="status">· {running.length} running</span>}
      {sources.length > 0 && <span className="shrink-0 text-muted-foreground/70">· {sources.length} {sources.length === 1 ? "source" : "sources"}</span>}
      {failed > 0 && <span className="shrink-0 text-destructive">· {failed} failed</span>}
      <ChevronRight aria-hidden="true" className={`console-history-chevron size-3 shrink-0 transition-transform ${expanded ? "rotate-90" : ""}`} />
    </>}>
      {/* HIDEABLE, FOR REAL (operator 2026-12-01: "stay open the entire time and are not
          hideable"): the body is mounted ONLY while expanded. The CSS grid-reveal used to
          keep it in the DOM, so any stylesheet hiccup left the JSON visible with a trigger
          that looked dead. No CSS, no state leak — clicking closes, and it stays closed. */}
      {expanded && <div className="space-y-3 py-2">
        {sources.length > 0 && <div aria-label="Sources" className="flex flex-wrap gap-2">{sources.map(source => <SourceChip key={source} href={source} target="_blank" rel="noopener noreferrer" icon={<Globe aria-hidden="true" />}>{new URL(source).hostname}</SourceChip>)}</div>}
        {reasoning && <ReasoningStream text={reasoning} live={active} />}
        {latest && <ToolDetails call={latest} />}
        {history.length > 0 && <div className="space-y-0.5">{latest && <p className="pb-1 text-[11px] text-muted-foreground">Earlier calls</p>}{history.map(call => <ToolResult key={call.id} call={call} labels={labels} />)}</div>}
      </div>}
    </Disclosure>
  </section>;
}

/** Only recorded URL evidence becomes a source chip; never manufacture search counts. */
function recordedSources(calls: ToolCallState[]): string[] {
  const sources = new Set<string>();
  for (const call of calls) {
    if (toolKind(call.name).label !== "Web" && !/search/i.test(call.name)) continue;
    let text: string;
    try { text = JSON.stringify([call.arguments, call.result]).slice(0, 100_000); } catch { continue; }
    for (const match of text.matchAll(/https?:\/\/[^\s"<>\\]+/g)) {
      try { const url = new URL(match[0]); if (url.hostname) sources.add(url.origin); } catch { /* Ignore malformed tool output. */ }
    }
  }
  return [...sources];
}
