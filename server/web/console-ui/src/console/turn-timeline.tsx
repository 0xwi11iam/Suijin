import { memo, Fragment, useEffect, useState } from "react";
import { Markdown } from "./markdown";
import { ToolActivity } from "./tool-activity";
import { InlineImage, transcriptToolImages } from "./inline-image";
import { ActivityMark } from "./loading-state";
import type { ReducedTurn } from "./transcript";

function TurnWorkStatus({ turn, paused }: { turn: ReducedTurn; paused?: boolean }) {
  // THE WORKING ROW IS GONE (operator 2026-11-30: "NO need to show working for 27.2s") —
  // the Thinking rows carry the elapsed time. The ONLY thing this row says is a hold:
  // a paused agent must never look like it is working, nor like it died.
  if (!turn.isWorking || !paused) return null;
  return <div data-turn-work-status className="flex items-center gap-2 border-b border-border/60 pb-2 text-xs text-muted-foreground"><span>Paused — holding until you resume</span></div>;
}

/** Cheap content signature — polls rebuild turn OBJECTS every ~2s; without
 * this comparator every turn re-rendered (DOM churn) and mouse clicks died
 * while agents streamed (field 2026-11-17: "can't click open when agents
 * are thinking"). Equal signature = skip re-render, DOM stays clickable. */
function turnSignature(turn: ReducedTurn, streaming: boolean): string {
  return JSON.stringify([
    turn.id, turn.isWorking, turn.startedAt, turn.endedAt, turn.stopReason, turn.error, streaming,
    turn.assistantText?.length ?? 0, turn.reasoningText?.length ?? 0,
    (turn.segments ?? []).map(seg => [seg.type, "toolIds" in seg ? (seg.toolIds ?? []).length : seg.text.length]),
    turn.toolCalls.map(call => [call.id, call.name, call.isRunning === true, JSON.stringify(call.result ?? "").length, JSON.stringify(call.arguments ?? {}).length]),
  ]);
}

// THE TYPEWRITER IS DELETED (operator 2026-11-30: "every time I see something it tries to
// typewriter out again — that's not necessary"). Text renders whole, the instant it arrives.
function AssistantText({ turnId, text, live }: { turnId: string; text: string; live: boolean }) {
  return <Markdown text={text} streaming={live} />;
}

/** The model's thinking, whole. stateKey carries the reader's open choice across remounts. */
function ReasoningText({ turnId, text, live, startedAt, endedAt, stateKey }: { turnId: string; text: string; live: boolean; startedAt?: string; endedAt?: string; stateKey?: string }) {
  return <ToolActivity calls={[]} reasoning={text} working={live} startedAt={startedAt} endedAt={endedAt} stateKey={stateKey} />;
}

/** Render each tool batch beside the commentary that introduced it. */
export const TurnTimeline = memo(function TurnTimeline({ turn, streaming, paused }: { turn: ReducedTurn; streaming: boolean; paused?: boolean }) {
  const segments = turn.segments?.length ? turn.segments : [
    ...(turn.reasoningText ? [{ type: "reasoning" as const, text: turn.reasoningText }] : []),
    ...(turn.toolCalls.length ? [{ type: "tools" as const, toolIds: turn.toolCalls.map(call => call.id) }] : []),
    ...(turn.assistantText ? [{ type: "assistant" as const, text: turn.assistantText }] : []),
  ];
  const latestToolIndex = segments.findLastIndex(segment => segment.type === "tools");
  const callsById = new Map(turn.toolCalls.map(call => [call.id, call]));
  return <div className="min-w-0 space-y-4">
    <TurnWorkStatus turn={turn} paused={paused} />
    {segments.map((segment, index) => {
      /* STABLE KEYS (operator 2026-11-30: an open tool row "snaps shut"): index keys
         re-segment on every arriving event, React remounts the row, and the row's
         open state resets. Identity comes from content, not position. */
      /* STABLE KEYS (operator 2026-11-30: an open tool row "snaps shut"; operator
         2026-12-06: an open THOUGHT panel "auto-hides in ~3s"). Root cause found live:
         the live path and the snapshot path derive a thought's start stamp differently,
         so stamp keys FLIPPED between polls and remounted the row every other poll —
         resetting its open state and flashing the transcript while scrolling. The key is
         now the content prefix: text only ever APPENDS, so the prefix is stable on both
         paths regardless of stamps. Tools keep their call-id key. */
      const segmentKey = segment.type === "tools"
        ? `tools-${segment.toolIds.join(",")}`
        : `text-${segment.type}-${segment.text.slice(0, 48)}`;
      if (segment.type === "say") return <div key={segmentKey} data-say-line className="text-sm leading-6 text-foreground/90 [&_p]:whitespace-pre-wrap"><Markdown text={segment.text} /></div>;
      if (segment.type === "assistant") return <AssistantText key={segmentKey} turnId={turn.id} text={segment.text} live={streaming && index === segments.length - 1} />;
      if (segment.type === "reasoning") return <ReasoningText key={segmentKey} turnId={turn.id} text={segment.text} live={streaming && index === segments.length - 1} startedAt={segment.startedAt} endedAt={segment.endedAt} stateKey={segmentKey} />;
      const calls = segment.toolIds.flatMap(id => { const call = callsById.get(id); return call ? [call] : []; });
      return <Fragment key={segmentKey}>
        <ToolActivity calls={calls} showLatest={index === latestToolIndex} working={turn.isWorking && index === latestToolIndex} />
        {calls.flatMap(call => transcriptToolImages(call.name, call.result)).map((img, imageIndex) => <InlineImage key={imageIndex} {...img} />)}
      </Fragment>;
    })}
  </div>;
}, (prev, next) => turnSignature(prev.turn, prev.streaming) === turnSignature(next.turn, next.streaming));
