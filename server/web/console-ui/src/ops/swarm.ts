/**
 * The swarm wire shapes and the path builders for every control verb.
 *
 * One source of truth for the Swarm page, the mesh Swarms section and the tests:
 * the backend's ops routes are the authority, so the paths are built here once
 * (never spelled inline in a component) and a route that moves is one edit.
 * The verbs are the ones `suijin/server/web/ops_api.py` actually declares:
 *
 *   POST   /api/ops/swarm/spawn                     {swarm, mission, host, boxed}
 *   POST   /api/ops/swarm/mission                   {swarm?, mission}
 *   POST   /api/ops/swarm/{pause|resume|stop|steer} {swarm?, message?}
 *   POST   /api/ops/swarm/stop-all
 *   POST   /api/ops/coordinator/start
 *   POST   /api/ops/agents/{id}/{pause|resume|stop|steer}
 *   POST   /api/ops/agents/{id}/mission             {mission}
 *   POST   /api/ops/intents                         {text, swarm, force?}
 *   DELETE /api/ops/intents/{id}
 *   POST   /api/ops/swarms                          define (+ start)
 *   DELETE /api/ops/swarms/{id}
 *   GET    /api/ops/swarms/{id}                     detail: definition + agents + open intents
 *   GET    /api/ops/swarm/{id}/{audit|audit/verify|metrics}
 *   POST   /api/ops/swarm/{id}/divert               {agent}
 *   POST   /api/ops/swarm/{id}/rename               {title}
 *   DELETE /api/ops/swarm/{id}/agents/{identity}
 *   GET    /api/ops/boxes                          sandboxes, the warm pile, the image
 *   POST   /api/ops/boxes/{refresh|summon|destroy-idle|gc|image-build}
 *   POST   /api/ops/boxes/sandboxes/{name}/stop
 *   GET    /api/ops/boxes/sandboxes/{name}/logs
 */

export type SwarmAction = "pause" | "resume" | "stop" | "steer";
export type AgentAction = "pause" | "resume" | "stop" | "steer";

const q = (value: string) => encodeURIComponent(value);

export const swarmPaths = {
  overview: () => "/api/ops/overview",
  list: () => "/api/ops/swarms",
  detail: (swarmId: string) => `/api/ops/swarms/${q(swarmId)}`,
  define: () => "/api/ops/swarms",
  remove: (swarmId: string) => `/api/ops/swarms/${q(swarmId)}`,
  spawn: () => "/api/ops/swarm/spawn",
  mission: () => "/api/ops/swarm/mission",
  fleet: (action: SwarmAction) => `/api/ops/swarm/${action}`,
  stopAll: () => "/api/ops/swarm/stop-all",
  coordinatorStart: () => "/api/ops/coordinator/start",
  audit: (swarmId: string) => `/api/ops/swarm/${q(swarmId)}/audit`,
  auditVerify: (swarmId: string) => `/api/ops/swarm/${q(swarmId)}/audit/verify`,
  metrics: (swarmId: string) => `/api/ops/swarm/${q(swarmId)}/metrics`,
  divert: (swarmId: string) => `/api/ops/swarm/${q(swarmId)}/divert`,
  rename: (swarmId: string) => `/api/ops/swarm/${q(swarmId)}/rename`,
  removeAgent: (swarmId: string, identity: string) => `/api/ops/swarm/${q(swarmId)}/agents/${q(identity)}`,
  agent: (agentId: string, action: AgentAction) => `/api/ops/agents/${q(agentId)}/${action}`,
  agentMission: (agentId: string) => `/api/ops/agents/${q(agentId)}/mission`,
  intents: () => "/api/ops/intents",
  dropIntent: (intentId: string) => `/api/ops/intents/${q(intentId)}`,
  boxes: () => "/api/ops/boxes",
  boxesRefresh: () => "/api/ops/boxes/refresh",
  boxesSummon: () => "/api/ops/boxes/summon",
  boxesDestroyIdle: () => "/api/ops/boxes/destroy-idle",
  boxesGc: () => "/api/ops/boxes/gc",
  imageBuild: () => "/api/ops/boxes/image-build",
  sandboxStop: (name: string) => `/api/ops/boxes/sandboxes/${q(name)}/stop`,
  sandboxLogs: (name: string) => `/api/ops/boxes/sandboxes/${q(name)}/logs`,
} as const;

// ── shapes ───────────────────────────────────────────────────────────────────────────────

export interface SwarmAgentRow {
  id: string;
  status?: string | null;
  intent?: string | null;
  mission?: string | null;
  heartbeat_age_s?: number | null;
  boxed?: boolean;
  role?: string | null;
}

export interface SwarmIntentRow {
  id: string;
  text: string;
  state?: string | null;
  agent_id?: string | null;
}

export interface SwarmDetail {
  swarm: Record<string, unknown>;
  agents: SwarmAgentRow[];
  open_intents: SwarmIntentRow[];
}

export interface SwarmAuditRecord {
  seq?: number;
  ts?: string;
  action?: string;
  actor?: string;
  detail?: unknown;
  hash?: string;
  prev_hash?: string;
}

export interface SwarmAuditVerify {
  ok?: boolean;
  records?: number;
  broken_at?: number | null;
  error?: string;
}

export interface SwarmMetrics {
  swarm: string;
  title?: string;
  target?: string;
  status?: string;
  uptime_s?: number | null;
  counts: { host: number; boxed: number; remote?: number; configured_host?: number | null; configured_boxed?: number | null };
  agents: { id: string; status?: string; heartbeat_age_s?: number }[];
  findings: { id: string; title: string; severity: string; cvss?: number | null }[];
  series: { host_cpu?: { t: string; cpu: number }[]; host_ram?: { t: string; ram: number }[]; host_disk?: { t: string; disk: number }[] };
  cost?: null;
}

/**
 * The one sentence a control shows after a press: an error first, the route's
 * note second, the caller's own success words last. Never a silent no-op.
 */
export function controlOutcome(answer: unknown, fallback = "Done"): { message: string; failed: boolean } {
  const record = (answer ?? {}) as Record<string, unknown>;
  const error = typeof record.error === "string" ? record.error : "";
  if (error) return { message: error, failed: true };
  const mirror = typeof record.mirror_error === "string" ? record.mirror_error : "";
  if (mirror) return { message: mirror, failed: true };
  const note = typeof record.note === "string" ? record.note : "";
  // The routes say "ok": false with a note when the bus refused the command.
  if (record.ok === false) return { message: note || "The command was not accepted.", failed: true };
  // A note that admits the action did not happen is an error even when ok is unset.
  if (note && /did not accept|not accept|did not come up|failed/i.test(note)) return { message: note, failed: true };
  return { message: note || fallback, failed: false };
}

export interface SandboxRow {
  name: string;
  status: string;
  age?: string;
  running: boolean;
  pooled: boolean;
  /** the owning swarm id, carried as a field by the boxes board (never parsed from the name) */
  swarm?: string;
  engagement: string;
  identity: string;
}

export interface BoxesState {
  engine: string;
  engine_socket?: string;
  sandboxes?: SandboxRow[];
  pool?: { size: number; target: number; max?: number; members?: SandboxRow[] };
  image?: { name: string; tag: string; exists: boolean; fresh: boolean | null };
  box?: { engine: string; name: string; adopted: boolean; state: string; status?: string; note?: string };
  stale?: boolean;
  loading?: boolean;
  error?: string;
  checked_at?: string;
}

/** The boxes one swarm owns: a boxed agent's sandbox is named for its engagement, the swarm id. */
export function boxesForSwarm(boxes: BoxesState | undefined, swarmId: string): SandboxRow[] {
  const rows = [...(boxes?.sandboxes ?? []), ...(boxes?.pool?.members ?? [])];
  // the board's own swarm field is the owner; engagement is the legacy
  // spelling of the same value for rows from older backends
  return rows.filter(row => !row.pooled && (row.swarm ?? row.engagement) === swarmId);
}

/** The definition fields read as strings, tolerant of the registry's older rows. */
export function swarmField(swarm: { [key: string]: unknown } | undefined, key: string): string {
  const value = swarm?.[key];
  return typeof value === "string" ? value : value === undefined || value === null ? "" : String(value);
}

export function swarmAgentCounts(swarm: { agents?: { host?: number; boxed?: number } } | undefined): { host: number; boxed: number } {
  const n = (value: unknown) => (typeof value === "number" && Number.isFinite(value) ? Math.max(0, value) : 0);
  return { host: n(swarm?.agents?.host), boxed: n(swarm?.agents?.boxed) };
}
