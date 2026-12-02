import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Loader2, ShieldCheck } from "lucide-react";
import type { ConsoleSessionSnapshot, ConsoleWorker, DesktopConsoleDecisionResponse } from "@0/engine/shared";
import { Button } from "@/components/ui/button";
import { recoveredProviderError } from "./connection-recovery";
import { consoleErrorMessage, needsProviderSignIn, needsModelSourceReconnect } from "./provider-error";
import { Markdown } from "./markdown";
import { TurnTimeline } from "./turn-timeline";
import { InlineImage } from "./inline-image";
import { ApprovalPanel } from "./approvals";
import { ActivityRow } from "./activity-row";
import { ActivityIndicator } from "./loading-state";
import { AgentOnboarding } from "./agent-onboarding";
import { WorkerTree, isCancellation } from "./worker-tree";
import { turnLimitNotice } from "./run-feedback";
import type { ReducedTurn } from "./transcript";
import type { ConsoleWorkspace } from "./use-console-workspace";

export type TranscriptWorkspace = Pick<ConsoleWorkspace, "busy" | "connectionRecovery" | "modelSourceRecovery" | "reconnectModelSource">;
// Stable identities exclude drafts while actions keep the latest page closures.
function useCurrentAction<T extends (...args: any[]) => any>(action: T): T {
  const latest = useRef(action);
  useLayoutEffect(() => { latest.current = action; }, [action]);
  return useCallback(((...args: Parameters<T>) => latest.current(...args)) as T, []);
}
export function useTranscriptControls(workspace: TranscriptWorkspace, onResolve: (id: string, response: DesktopConsoleDecisionResponse) => void, onSelectWorker: (id: string | null) => void) {
  const resolveDecision = useCurrentAction(onResolve);
  const selectWorker = useCurrentAction(onSelectWorker);
  const reconnectModelSource = useCurrentAction(() => workspace.reconnectModelSource?.() ?? Promise.resolve(false));
  const controls = useMemo<TranscriptWorkspace>(() => ({ busy: workspace.busy, connectionRecovery: workspace.connectionRecovery, modelSourceRecovery: workspace.modelSourceRecovery, reconnectModelSource: workspace.reconnectModelSource ? reconnectModelSource : undefined }), [workspace.busy, workspace.connectionRecovery?.providerId, workspace.connectionRecovery?.healthy, workspace.connectionRecovery?.checking, workspace.modelSourceRecovery?.healthy, workspace.modelSourceRecovery?.checking, Boolean(workspace.reconnectModelSource), reconnectModelSource]);
  return { workspace: controls, onResolve: resolveDecision, onSelectWorker: selectWorker };
}

/** The spawn takes seconds and the journal is quiet until the agent's first record —
 * this row keeps the place where the response comes alive, elapsed to one decimal like
 * Thinking. After 20s it says what it is still waiting on — never a frozen 0s. */
const startingOrigins = new Map<string, number>();
/** Survives a remount AND a module reload: the origin is keyed in sessionStorage too,
 *  so the Starting clock can never climb to 1s and fall back (operator 2026-12-01). */
function startOrigin(id: string, known: number | undefined): number {
  const storeKey = `suijin:start:${id}`;
  // EARLIEST WINS (operator 2026-12-01: "the starting goes up to 1s and then resets").
  // A `known` origin that moves (a server createdAt minted per request, a clock skew)
  // used to REPLACE the remembered one, pushing the origin forward every poll — elapsed
  // never grew past a second. The first origin seen for a session is the truth.
  const remembered = startingOrigins.get(id);
  let saved: number | undefined;
  try { const raw = Number(sessionStorage.getItem(storeKey)); if (Number.isFinite(raw) && raw > 0) saved = raw; } catch { /* private mode */ }
  const candidates = [known, remembered, saved].filter((value): value is number => value !== undefined && Number.isFinite(value));
  const origin = candidates.length ? Math.min(...candidates) : Date.now();
  startingOrigins.set(id, origin);
  try { sessionStorage.setItem(storeKey, String(origin)); } catch { /* private mode */ }
  return origin;
}

function StartingRow({ since }: { since?: number }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const id = window.setInterval(() => setNow(Date.now()), 100); return () => window.clearInterval(id); }, []);
  // THE CLOCK DOES NOT RESTART (operator 2026-12-01: "the starting goes up to 1s and then
  // resets"): a mount-time ref reset to zero on every remount, so the counter climbed to 1s
  // and fell back — the dock remounts this panel whenever the session list changes shape.
  // The elapsed now counts from a timestamp that survives remounts (the session's createdAt).
  const fallback = useRef(Date.now());
  const origin = since !== undefined && Number.isFinite(since) ? since : fallback.current;
  const elapsed = Math.max(0, (now - origin) / 1000);
  return <div data-starting-row className="flex items-center gap-2 py-3 text-sm text-muted-foreground">
    <Loader2 aria-hidden="true" className="size-3.5 animate-spin" />
    <span>{elapsed < 20 ? "Starting" : "Still starting — waiting on the agent's first record"}</span>
    <span className="tabular-nums">{elapsed.toFixed(1)}s</span>
  </div>;
}

export const TranscriptTurns = memo(function TranscriptTurns({ turns, turnWorkers, snapshot, canWrite, workspace, onResolve, onSelectWorker, starting, startError }: {
  turns: ReducedTurn[];
  turnWorkers: Map<string, ConsoleWorker[]>;
  snapshot: ConsoleSessionSnapshot;
  canWrite: boolean;
  workspace: TranscriptWorkspace;
  onResolve: (decisionId: string, response: DesktopConsoleDecisionResponse) => void;
  onSelectWorker: (id: string | null) => void;
  /** Engagement fresh and nothing from the agent yet: the Starting row sits WHERE THE
   * RESPONSE COMES (operator 2026-11-30) — from the instant the prompt renders, while
   * the session still reads "idle" because no agent has registered yet. Never gated on
   * status === "working": that is false exactly during the seconds that matter. */
  starting?: boolean;
  /** The spawn's own failure words, when it failed — the same spot, in red. */
  startError?: string;
}) {
  const active = ["working", "waiting", "cancelling"].includes(snapshot.session.status);
  // Stable across remounts: the session's creation time (never "now", which a remount resets).
  // If the snapshot carries no createdAt, the FIRST-seen time is remembered per session — the
  // clock climbed to 1s and fell back on every dock remount (operator 2026-12-01).
  const startedAt = useMemo(() => {
    const t = Date.parse(String(snapshot.session.createdAt ?? ""));
    if (Number.isFinite(t)) return startOrigin(snapshot.session.id, t);
    return startOrigin(snapshot.session.id, startingOrigins.get(snapshot.session.id));
  }, [snapshot.session.id]);
  // What comes with this transcript (on mount, or on switching chats) is history: shown, never typed.
  // ONLY THE TAIL IS RENDERED (memory/CPU pass 2026-12-02): a long engagement accumulates
  // thousands of turns, and rendering every tool row and JSON tree for all of them makes the
  // page cost grow without bound — the "Hertz slowing down" symptom. The last 250 turns are
  // on screen; everything older lives in the journal on disk.
  const shownTurns = turns.length > 1000 ? turns.slice(-1000) : turns;
  return <>{shownTurns.length ? shownTurns.map((turn, turnIndex) => { const isLastTurn = turnIndex === shownTurns.length - 1; return <article data-chat-turn={turn.id} id={`chat-${turn.id}`} key={turn.id} className="scroll-mt-6 space-y-5">
            {(turn.user.text || turn.user.attachments?.length) && <div className="ml-auto w-fit min-w-0 max-w-[78%] rounded-2xl bg-white/[0.07] px-4 py-2.5 text-sm text-foreground break-words [&_p]:whitespace-pre-wrap">{turn.user.author && <p className="mb-1 text-xs text-muted-foreground">{turn.user.author.displayName}</p>}<Markdown text={turn.user.text} />{turn.user.attachments?.filter(item => item.kind === "image").map((item, index) => <InlineImage key={index} src={item.value} alt={item.name || "Attached image"} />)}</div>}
            {/* THE VOID, CLOSED (operator 2026-11-30: "starting with a spinner under the prompt
                where the responses normally come"): a live turn with nothing from the agent yet
                shows Starting right there — never blank air. */}
            {(starting || turn.isWorking) && !(turn.segments ?? []).length && <StartingRow since={Number.isFinite(Date.parse(turn.startedAt ?? "")) ? Date.parse(turn.startedAt!) : startedAt} />}
            <TurnTimeline turn={turn} streaming={turn.isWorking && snapshot.session.status === "working"} paused={Boolean((snapshot.session as { paused?: boolean }).paused)} />
            {turn.decisions.filter((decision) => decision.resolved).map((decision) => <ActivityRow key={decision.id} icon={<ShieldCheck />} title={`${decision.title} · ${decision.approved === undefined ? "closed" : decision.approved ? decision.kind === "operator-question" ? "answered" : "approved" : "declined"}`} status=""><ApprovalPanel decision={decision} busy={workspace.busy || !canWrite} onResolve={(response) => onResolve(decision.id, response)} /></ActivityRow>)}
            {(snapshot.session as { kind?: string }).kind !== "engagement" && <WorkerTree sessionId={snapshot.session.id} workers={turnWorkers.get(turn.id) ?? []} onSelect={onSelectWorker} />}
            {/* the live indicator below already says it — the journal's copy of the same
                words rendered as a faded ghost above it (operator screenshot 2026-11-30) */}
            {collapseNoticeSpam(turn.notices).filter(notice => !notice.startsWith("Cancellation requested.") && !notice.startsWith("Turn cancelled by operator") && !(snapshot.session.status === "waiting" && notice.includes("Waiting for your decision")) && !(turnLimitNotice(turn) && (notice.startsWith("Reached the ") && notice.includes("runaway cap") || notice.startsWith("Token budget for this turn is spent")))).map((notice, index) => <p key={index} className="border-l-2 border-border pl-3 text-xs whitespace-pre-wrap text-muted-foreground">{notice}</p>)}
            {turnLimitNotice(turn) && <p role="status" className="border-l-2 border-border pl-3 text-xs text-muted-foreground">{turnLimitNotice(turn)}</p>}
            {(turn.stopReason === "cancelled" || turn.error?.startsWith("Workbench cancelled")) && <p role="status" className="text-xs text-muted-foreground">Stopped</p>}
            {/* ONE RED BOX, ON THE TURN IT BELONGS TO (operator 2026-12-01, screenshot 1:
                "the red fail just hangs at the bottom the whole time"). A failure from an
                older turn was re-rendered as the transcript's permanent red tail — every
                reload showed a stale error as if it had just happened. Only the LAST turn
                carries the red box; older failures stay in the journal where they belong. */}
            {isLastTurn && turn.error && !turn.isWorking && !turn.error.startsWith("Workbench cancelled") && !isCancellation(turn.error) && !recoveredProviderError(turn.error, workspace.connectionRecovery) && !(needsModelSourceReconnect(turn.error) && workspace.modelSourceRecovery?.healthy) && <div role="alert" className="rounded-[var(--radius-panel)] border border-destructive/30 bg-destructive/5 p-3 text-sm whitespace-pre-wrap text-destructive">{consoleErrorMessage(turn.error)}{needsModelSourceReconnect(turn.error) && workspace.reconnectModelSource && <Button type="button" variant="default" size="sm" className="mt-3 flex w-fit" disabled={!canWrite || workspace.busy || workspace.modelSourceRecovery?.checking || active} onClick={() => void workspace.reconnectModelSource?.()}>{workspace.modelSourceRecovery?.checking ? "Reconnecting…" : "Reconnect model source"}</Button>}{needsProviderSignIn(turn.error) && <Button asChild variant="default" size="sm" className="mt-3 flex w-fit"><Link to={`/models?session=${snapshot.session.id}&return=${encodeURIComponent(`/chats/${snapshot.session.id}`)}`}>Manage connection</Link></Button>}</div>}
            {turn.isWorking && (turn.notices.some(notice => notice.startsWith("Cancellation requested.")) || snapshot.session.status === "waiting") && <ActivityIndicator waiting={snapshot.session.status === "waiting"} label={turn.notices.some(notice => notice.startsWith("Cancellation requested.")) ? "Stopping…" : snapshot.session.status === "waiting" ? "Waiting for your decision" : turn.toolCalls.some((call) => call.isRunning) ? "Running tools…" : turn.assistantText ? "Responding…" : "Thinking…"} />}
          </article>; }) : startError ? <div role="alert" className="py-4 text-sm text-destructive">Couldn't start the hunt — {startError}</div> : <StartingRow since={startedAt} />}</>;
});
/** NOTICE SPAM (operator screenshot 2026-11-30): one pause produced three lines —
 * "pause requested", "paused — holding", then another "pause requested". One fact,
 * one line: keep the last of any run of pause-related records and drop repeats. */
function collapseNoticeSpam(notices: string[]): string[] {
  const out: string[] = [];
  for (const notice of notices) {
    const pausey = /pause requested|paused — holding|resumed/.test(notice);
    const last = out.at(-1);
    if (pausey && last !== undefined && /pause requested|paused — holding|resumed/.test(last)) {
      out[out.length - 1] = notice.includes("resumed") ? notice : (notice.includes("paused") ? notice : last);
      continue;
    }
    if (notice === last) continue;
    out.push(notice);
  }
  return out;
}


