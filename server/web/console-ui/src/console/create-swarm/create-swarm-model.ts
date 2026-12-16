/**
 * The Create Swarm flow's pure half (operator 2026-12-16): the preview subtree, the
 * deterministic agent shades, lane editing, target homing and the Begin gate. Out of
 * the components so node tests pin every rule.
 */

/** What the form holds while the operator fills it. */
export interface CreateSwarmState {
  name: string;
  host: number;
  boxed: number;
  m1: string;
  m2: string;
  timeLimit: string;
  spend: string;
  target: string;
  lanes: string[];
  /** The box the swarm runs on (a registered box name); empty = this host. */
  box: string;
}

export const EMPTY_SWARM: CreateSwarmState = { name: "", host: 0, boxed: 0, m1: "", m2: "", timeLimit: "none", spend: "", target: "", lanes: [], box: "" };

/** The backend's caps (ops_swarm_define clamps host to 8, boxed to 16, lanes to 16). */
export const MAX_HOST = 8;
export const MAX_BOXED = 16;
export const MAX_LANES = 16;

/** The name an unnamed swarm is born with (operator: "engagement-hexcode"). */
export const DEFAULT_SWARM_NAME = "engagement-hexcode";

/** Time-limit options: a registry table, never logic (no limit is the honest default). */
export const TIME_LIMITS: readonly { value: string; label: string; seconds: number }[] = [
  { value: "none", label: "No limit", seconds: 0 },
  { value: "1h", label: "1 hour", seconds: 3600 },
  { value: "6h", label: "6 hours", seconds: 21600 },
  { value: "24h", label: "24 hours", seconds: 86400 },
  { value: "7d", label: "7 days", seconds: 604800 },
];

export type PreviewLine = { key: string; text: string; depth: 0 | 1; agent: boolean };

/**
 * The preview's OWN subtree only (operator: "This Swarm and Leader are always there"):
 * target folder → swarm → This Swarm → Leader → host agents → boxed agents. No model
 * chips, no other swarms, no per-row detail.
 */
export function previewLines(state: Pick<CreateSwarmState, "name" | "host" | "boxed" | "target">): PreviewLine[] {
  const target = state.target.trim() || "General";
  const swarm = state.name.trim() || DEFAULT_SWARM_NAME;
  const lines: PreviewLine[] = [
    { key: "target", text: target, depth: 0, agent: false },
    { key: "swarm", text: swarm, depth: 1, agent: false },
    { key: "this-swarm", text: "This Swarm", depth: 1, agent: false },
    { key: "leader", text: "Leader", depth: 1, agent: false },
  ];
  for (let n = 1; n <= state.host; n++) lines.push({ key: `host-${n}`, text: `agent-${String(n).padStart(4, "0")}-host`, depth: 1, agent: true });
  for (let n = 1; n <= state.boxed; n++) lines.push({ key: `box-${n}`, text: `agent-${String(n).padStart(4, "0")}-box`, depth: 1, agent: true });
  return lines;
}

/** The steps' order in the preview: agent shades count host then boxed, continuing. */
export function agentIndex(key: string, state: Pick<CreateSwarmState, "host">): number {
  const match = /^(host|box)-(\d+)$/.exec(key);
  if (!match) return -1;
  const n = Number(match[2]);
  return match[1] === "host" ? n - 1 : state.host + (n - 1);
}

/**
 * ONE deterministic teal shade per agent (Leader 2026-12-16: the teal family, subtle),
 * shared by the preview and the real sidebar. A light ladder around the Suijin ink
 * (#22d3ee), index-stable so the same agent always reads the same.
 */
const TEAL_LADDER = ["#22d3ee", "#2fc9dc", "#3dbecb", "#4bb3b9", "#59a8a8", "#679d97", "#759286", "#838775", "#918064", "#9f7553"] as const;
export function shadeForAgent(index: number): string {
  if (index < 0) return TEAL_LADDER[0];
  return TEAL_LADDER[index % TEAL_LADDER.length]!;
}

/** Lane editing: trimmed, deduped case-insensitively, capped at the backend's 16. */
export function addLane(lanes: readonly string[], candidate: string): string[] {
  const value = candidate.trim();
  if (!value || lanes.length >= MAX_LANES || lanes.some(lane => lane.toLowerCase() === value.toLowerCase())) return [...lanes];
  return [...lanes, value];
}
export const removeLane = (lanes: readonly string[], index: number): string[] => lanes.filter((_, i) => i !== index);

/** Target homing: an exact case-insensitive match takes the folder's canonical name and
 *  reads as existing; anything else stays exactly as typed. */
export function homeTarget(typed: string, knownTargets: readonly string[]): { value: string; existing: boolean } {
  const value = typed.trim();
  const match = knownTargets.find(target => target.toLowerCase() === value.toLowerCase());
  return match ? { value: match, existing: true } : { value: typed, existing: false };
}

/** The steppers' bounds (the backend's own clamps). */
export const stepCount = (value: number, delta: number, max: number): number => Math.max(0, Math.min(max, value + delta));

/** Begin's gate: the form is COMPLETE (a name, an agent, both models). Begin refuses
 *  an incomplete form and says what is missing; a complete one launches.
 */
export function formComplete(state: CreateSwarmState): boolean {
  return state.name.trim().length > 0 && state.host + state.boxed > 0 && Boolean(state.m1.trim()) && Boolean(state.m2.trim());
}

/** The define request the form sends (the existing ops_swarm_define contract) plus
 *  the two registry-backed fields riding `brain` (time limit, spend cap). `start`
 *  defaults false (define only); Begin passes true so the one proven launch path
 *  (define + start) boots the coordinator, arms the clock and spawns the agents. */
export function defineBody(state: CreateSwarmState, start = false): Record<string, unknown> {
  return {
    target: state.target.trim(),
    title: state.name.trim(),
    lanes: [...state.lanes],
    host: state.host,
    boxed: state.boxed,
    ...(state.box.trim() ? { box: state.box.trim() } : {}),
    brain: {
      m1: state.m1.trim(),
      m2: state.m2.trim(),
      time_limit: state.timeLimit,
      spend_cap: state.spend.trim(),
    },
    start,
  };
}
