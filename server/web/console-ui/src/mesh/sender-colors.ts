/**
 * One light bubble colour per sender (operator 2026-12-15: "each agent and each
 * leader's messages being a random light hex color bubble"). Deterministic: the
 * same identity keeps the same colour across threads and reloads, so a reader
 * learns who is who by hue. The leader has its own fixed shade, outside the
 * agent palette; the operator is not coloured here (it has its own treatment).
 */

/** Light hexes, hand-tuned so dark text stays readable on every one. */
export const AGENT_PALETTE = [
  "#a5f3fc", // cyan
  "#bbf7d0", // green
  "#bfdbfe", // blue
  "#fbcfe8", // pink
  "#ddd6fe", // violet
  "#fecaca", // red
  "#d9f99d", // lime
  "#e9d5ff", // purple
  "#99f6e4", // teal
  "#fef08a", // yellow
  "#c7d2fe", // indigo
  "#f5d0fe", // fuchsia
] as const;

/** The leader's fixed shade - always the same, never in the agent rotation. */
export const LEADER_COLOR = "#ffd8a8";

/** Dark ink that reads on every palette colour. */
export const BUBBLE_INK = "#17171a";

/** A mention inside a light bubble: a deeper teal that keeps contrast. */
export const BUBBLE_MENTION_INK = "#0e7490";

/** FNV-1a over the identity: stable across runs, platforms and reloads. */
function hash(id: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < id.length; i++) {
    h ^= id.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

/** The bubble colour for one sender: the leader's fixed shade, else a palette pick. */
export function senderColor(id: string, role?: string): string {
  const name = typeof id === "string" ? id.trim() : "";
  if (role === "leader" || /^leader$/i.test(name)) return LEADER_COLOR;
  if (!name) return AGENT_PALETTE[0];
  return AGENT_PALETTE[hash(name) % AGENT_PALETTE.length];
}
