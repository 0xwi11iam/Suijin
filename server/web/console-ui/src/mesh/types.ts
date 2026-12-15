/**
 * The mesh wire shapes — one source of truth for the page, the rail, the bubbles and
 * the live stream (plan section 4: MESH-CHATS-FULL-PLAN.md).
 *
 * Thread id = `<kind>:<slug>` (`swarm:swarm-20261215-101500`, `target:acme`). The
 * envelope is one jsonl line on the server, so every field may be absent on the wire
 * and readers treat it that way instead of trusting the type.
 */

export type MeshRole = "leader" | "agent" | "operator";

export interface MeshEnvelope {
  msg_id?: string;
  ts_ms?: number;
  channel?: string;
  from?: string;
  role?: MeshRole | string;
  to?: string;
  body?: string;
  mentions?: string[];
  in_reply_to?: string | null;
  prev_hash?: string;
  hash?: string;
  /** Client-only: an optimistic bubble the server has not stored yet. Never on the wire. */
  pending?: boolean;
}

/** A participant may arrive as a bare id or as `{id, role, color_idx}`; both are read. */
export type MeshParticipantRef = string | { id?: string; role?: string; color_idx?: number };

export interface MeshThreadSummary {
  id: string;
  title?: string;
  kind?: "target" | "swarm" | string;
  last_ts?: string | number;
  unread?: boolean | number;
  participants?: MeshParticipantRef[];
}

export interface MeshEngagementFolder {
  target: string;
  slug: string;
  threads: MeshThreadSummary[];
}

export interface MeshSwarmFolder {
  target: string;
  swarm_id: string;
  title?: string;
  threads: MeshThreadSummary[];
}

export interface MeshRail {
  engagements: MeshEngagementFolder[];
  swarms: MeshSwarmFolder[];
}

export interface MeshParticipant {
  id: string;
  role?: MeshRole | string;
  color_idx?: number;
}

export interface MeshThread {
  messages: MeshEnvelope[];
  has_more: boolean;
  participants: MeshParticipant[];
}

/** A DM row: the swarm channel addressed to one agent, rendered as a filtered view. */
export interface MeshDmAddress {
  swarmId: string;
  agentId: string;
  title?: string;
}

export function meshThreadKey(kind: "swarm" | "target", slug: string): string {
  return `${kind}:${slug}`;
}

/** A participant's id whether the wire sent the id or the object form. */
export function participantId(ref: MeshParticipantRef): string {
  return typeof ref === "string" ? ref : String(ref?.id ?? "");
}

/** `<kind>:<slug>`; the slug keeps its own colons off (it is a folder name). */
export function parseMeshThreadId(threadId: string): { kind: string; slug: string } | null {
  const at = threadId.indexOf(":");
  if (at <= 0 || at === threadId.length - 1) return null;
  return { kind: threadId.slice(0, at), slug: threadId.slice(at + 1) };
}

/** The sender's display name: the operator is always "Operator" (plan section 5). */
export function meshSenderLabel(envelope: MeshEnvelope): string {
  if (envelope.role === "operator") return "Operator";
  const id = envelope.from?.trim();
  return id || "Unknown sender";
}

/** Stable identity index for a participant, used for initials/order, never a per-message shade. */
export function meshColorIndex(participants: MeshParticipant[], id: string): number {
  const found = participants.find(participant => participant.id === id);
  if (found && typeof found.color_idx === "number" && Number.isFinite(found.color_idx)) return Math.abs(Math.trunc(found.color_idx));
  const own = participants.findIndex(participant => participant.id === id);
  return own >= 0 ? own : 0;
}

/** One-line thread title fallback: the last speaker's channel, never a blank row. */
export function meshThreadTitle(thread: MeshThreadSummary): string {
  const title = thread.title?.trim();
  if (title) return title;
  const parsed = parseMeshThreadId(thread.id);
  return parsed ? `${parsed.kind === "target" ? "Target" : "Swarm"} ${parsed.slug}` : thread.id;
}
