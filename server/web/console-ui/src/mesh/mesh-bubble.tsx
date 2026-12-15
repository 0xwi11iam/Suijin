/**
 * One mesh message (plan section 5, the operator sketch is the pixel contract):
 * sender name ABOVE the bubble; the operator right-aligned and labelled Operator;
 * everyone else left. Each agent and the leader gets its own light hex bubble
 * colour (stable per identity, sender-colors.ts); @mentions stay emphasized,
 * in a deeper ink that reads on the light bubbles. No eyebrow lines.
 */
import { memo } from "react";
import { cn } from "@/lib/utils";
import { splitMentions } from "./mentions";
import { BUBBLE_INK, BUBBLE_MENTION_INK, senderColor } from "./sender-colors";
import { meshSenderLabel, type MeshEnvelope } from "./types";

function formatTime(ts: number | undefined): string {
  if (!ts || !Number.isFinite(ts)) return "";
  const date = new Date(ts);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

export const MeshBubble = memo(function MeshBubble({ envelope }: { envelope: MeshEnvelope }) {
  const operator = envelope.role === "operator";
  const optimistic = Boolean(envelope.pending);
  const label = meshSenderLabel(envelope);
  const time = formatTime(envelope.ts_ms);
  const body = typeof envelope.body === "string" ? envelope.body : "";
  return <article
    data-mesh-bubble=""
    data-mesh-role={operator ? "operator" : "peer"}
    data-mesh-optimistic={optimistic || undefined}
    aria-label={`${label}${time ? ` at ${time}` : ""}`}
    className={cn("flex min-w-0 flex-col gap-1", operator ? "items-end" : "items-start", optimistic && "opacity-60")}
  >
    {/* THE NAME SITS ABOVE THE BUBBLE, always on the sender's side. */}
    <div className={cn("flex items-baseline gap-2 px-1 text-[11px] leading-4", operator ? "flex-row-reverse" : "flex-row")}>
      <span data-mesh-sender="" className="font-medium text-foreground/80">{label}</span>
      {time && <time className="tabular-nums text-muted-foreground/70" dateTime={new Date(Number(envelope.ts_ms)).toISOString()}>{time}</time>}
      {optimistic && <span className="text-muted-foreground/70">sending…</span>}
    </div>
    <div
      data-mesh-bubble-body=""
      style={operator ? undefined : { backgroundColor: senderColor(envelope.from ?? label, envelope.role), color: BUBBLE_INK }}
      className={cn(
        "max-w-[min(42rem,85%)] min-w-0 whitespace-pre-wrap break-words rounded-[var(--radius-panel)] px-3.5 py-2 text-[13.5px] leading-6",
        operator
          ? "bg-primary/15 text-foreground shadow-[inset_0_0_0_1px_var(--primary-border)]"
          : "shadow-[inset_0_0_0_1px_rgba(0,0,0,0.18)]",
      )}
    >
      {body ? splitMentions(body).map((segment, index) => segment.mention
        ? <mark key={index} data-mesh-mention="" style={operator ? undefined : { color: BUBBLE_MENTION_INK }} className={cn("rounded bg-transparent font-medium", operator ? "text-primary" : "")}>{segment.text}</mark>
        : <span key={index}>{segment.text}</span>) : <span className="opacity-60">(empty message)</span>}
    </div>
  </article>;
});
