/**
 * The swarm list as one reusable section: every swarm a folder row that expands
 * into its detail (agents, queue), with the per-swarm verbs on the row itself.
 *
 * Used by the Swarm page AND by the mesh page's Swarms section, so a swarm row
 * means the same thing in both places (one component, never a second path).
 * Every button is a real route press: pending disables it, the answer lands on
 * the flash line, and a failure is shown as the error it is.
 */
import { useState } from "react";
import { ChevronDown, Folder as FolderIcon, MessagesSquare, Pause, Play, Plus, Send, Square, Trash2, UserMinus, Users } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { Disclosure } from "@/components/ui/disclosure";
import { cn } from "@/lib/utils";
import type { OpsSwarm } from "./api";
import {
  swarmField, swarmPaths, type SwarmDetail,
} from "./swarm";
import { ConfirmAction, ControlButton, PromptDialog, SwarmState } from "./swarm-controls";
import { useSwarmDetail, useSwarmRun } from "./swarm-api";
import { shadeForAgent } from "@/console/create-swarm/create-swarm-model";

export interface SwarmsData { swarms: OpsSwarm[] }

/** One swarm row: the header (title, status, target, counts) and its verbs. */
export function SwarmRow({ swarm, pending, onOpenChat }: {
  swarm: OpsSwarm;
  pending: boolean;
  /** The mesh destination for this swarm's chat, when the page offers one. */
  onOpenChat?: () => void;
}) {
  const { run } = useSwarmRun();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [steer, setSteer] = useState(false);
  const [mission, setMission] = useState(false);
  const [spawn, setSpawn] = useState(false);
  const [remove, setRemove] = useState(false);
  const detail = useSwarmDetail(open ? swarm.id : undefined);
  const status = swarmField({ status: swarm.status }, "status");
  const paused = status === "paused";
  const stopped = status === "stopped" || status === "done";

  return <div data-swarm-row={swarm.id} data-swarm-status={status} className="rounded-[var(--radius-control)] border border-border/60 bg-card">
    <Disclosure open={open} onOpenChange={setOpen} triggerClassName="group flex h-9 w-full items-center gap-2 px-2 text-left text-xs hover:bg-[var(--surface-hover)]" summary={<>
      <FolderIcon className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="min-w-0 flex-1 truncate font-medium text-foreground">{swarm.title || swarm.id}</span>
      <span className="hidden shrink-0 truncate text-[11px] text-muted-foreground sm:inline">{swarm.target_label || swarm.target}</span>
      <SwarmState state={status} />
      <ChevronDown className="size-3 shrink-0 text-muted-foreground transition-transform group-aria-expanded:rotate-180" aria-hidden="true" />
    </>}>
      <div className="space-y-2 border-t border-border/60 px-2 py-2">
        <div className="flex flex-wrap items-center gap-1.5">
          {onOpenChat && <ControlButton label="Mesh chat" icon={MessagesSquare} variant="ghost" pending={false} onClick={onOpenChat} />}
          <ControlButton label={paused ? "Resume" : "Pause"} icon={paused ? Play : Pause} pending={pending} onClick={() => void run(swarmPaths.fleet(paused ? "resume" : "pause"), { body: { swarm: swarm.id }, ok: paused ? "Swarm resumed" : "Swarm pausing" })} />
          <ControlButton label="Steer" icon={Send} pending={pending} onClick={() => setSteer(true)} />
          <ControlButton label="Mission" icon={Plus} pending={pending} onClick={() => setMission(true)} />
          <ControlButton label="Start agents" icon={Users} pending={pending} onClick={() => setSpawn(true)} />
          <ControlButton label="Stop" icon={Square} pending={pending} disabled={stopped} reason="This swarm is not running" onClick={() => void run(swarmPaths.fleet("stop"), { body: { swarm: swarm.id }, ok: "Swarm stopping" })} />
          <ControlButton label="Delete" icon={Trash2} variant="ghost" pending={pending} onClick={() => setRemove(true)} />
        </div>
        {open && <SwarmDetailBody detail={detail.data} loading={detail.isPending} error={detail.error} pending={pending} swarmId={swarm.id} onLeader={() => navigate(`/chats/leader-${encodeURIComponent(swarm.id)}`)} />}
      </div>
    </Disclosure>
    <PromptDialog open={steer} onOpenChange={setSteer} title={`Steer ${swarm.title || swarm.id}`} placeholder="What should the agents know?" confirmLabel="Send" multiline pending={pending}
      onSubmit={async value => { await run(swarmPaths.fleet("steer"), { body: { swarm: swarm.id, message: value }, ok: "Steer sent" }); setSteer(false); }} />
    <PromptDialog open={mission} onOpenChange={setMission} title={`Mission for ${swarm.title || swarm.id}`} placeholder="The standing mission" confirmLabel="Set mission" multiline pending={pending}
      onSubmit={async value => { await run(swarmPaths.mission(), { body: { swarm: swarm.id, mission: value }, ok: "Mission set" }); setMission(false); }} />
    <SpawnDialog swarm={swarm} open={spawn} onOpenChange={setSpawn} pending={pending} />
    <ConfirmAction open={remove} onOpenChange={setRemove} title={`Delete ${swarm.title || swarm.id}?`} description="Its agents are stopped, then the definition, the folder and the chat folders are removed together. The audit chain is preserved." confirmLabel="Delete swarm" pending={pending}
      onConfirm={async () => { await run(swarmPaths.remove(swarm.id), { method: "DELETE", ok: "Swarm deleted" }); setRemove(false); }} />
  </div>;
}

function SwarmDetailBody({ detail, loading, error, pending, onLeader, swarmId }: { detail?: SwarmDetail; loading: boolean; error: Error | null; pending: boolean; onLeader: () => void; swarmId: string }) {
  const { run } = useSwarmRun();
  if (loading) return <p role="status" className="px-1 py-2 text-[11px] text-muted-foreground">Loading the swarm…</p>;
  if (error) return <p role="alert" className="px-1 py-2 text-[11px] text-destructive">{error.message}</p>;
  const agents = detail?.agents ?? [];
  const intents = detail?.open_intents ?? [];
  return <div className="space-y-2" data-swarm-detail="">
    <div className="flex items-center gap-2">
      <button type="button" onClick={onLeader} className="text-[11px] text-primary underline-offset-2 hover:underline">Open the leader chat</button>
    </div>
    <div>
      <h3 className="mb-1 text-[10px] font-medium uppercase tracking-wider text-muted-foreground/70">Agents</h3>
      {agents.length === 0 ? <p className="text-[11px] text-muted-foreground">No agents on the roster.</p> : <ul className="space-y-0.5">
        {agents.map(agent => <AgentLine key={agent.id} swarmId={swarmId} agent={agent} pending={pending} run={run} />)}
      </ul>}
    </div>
    <div>
      <h3 className="mb-1 text-[10px] font-medium uppercase tracking-wider text-muted-foreground/70">Queue</h3>
      {intents.length === 0 ? <p className="text-[11px] text-muted-foreground">Nothing queued.</p> : <ul className="space-y-0.5">
        {intents.map(intent => <li key={intent.id} data-swarm-intent={intent.id} className="flex items-center gap-2 text-[11px]">
          <span className="min-w-0 flex-1 truncate text-foreground">{intent.text}</span>
          <span className="shrink-0 text-muted-foreground">{intent.state ?? "open"}</span>
          <ControlButton label="Drop" icon={Trash2} size="icon-xs" variant="ghost" pending={pending} onClick={() => void run(swarmPaths.dropIntent(intent.id), { method: "DELETE", ok: "Intent dropped" })} />
        </li>)}
      </ul>}
    </div>
  </div>;
}

/** One agent row: its state and the per-agent verbs (pause / resume / stop / delete). */
export function AgentLine({ agent, pending, run, swarmId }: {
  agent: { id: string; status?: string | null; intent?: string | null; mission?: string | null; heartbeat_age_s?: number | null };
  pending: boolean;
  run: (path: string, options?: { method?: "POST" | "DELETE"; body?: unknown; ok?: string }) => Promise<unknown>;
  swarmId: string;
}) {
  const [remove, setRemove] = useState(false);
  const navigate = useNavigate();
  const agentIndex = Number(/\((\d+)\)$/.exec(agent.id)?.[1] ?? 0);
  const state = String(agent.status ?? "unknown");
  const paused = state === "paused";
  return <li data-swarm-agent={agent.id} className="flex flex-wrap items-center gap-1.5 rounded-[var(--radius-control)] px-1 py-0.5 text-[11px] hover:bg-[var(--surface-hover)]">
    {/* THE SHARED SHADE (operator 2026-12-16): the same deterministic teal family the
        Create Swarm preview draws, keyed by the agent's position in the roster. */}
    <span className="size-1.5 shrink-0 rounded-full" style={{ background: shadeForAgent(agentIndex) }} aria-hidden="true" />
    <button type="button" className="min-w-0 flex-1 truncate text-left font-mono text-foreground hover:underline" onClick={() => navigate(`/swarm/${encodeURIComponent(swarmId)}/agent/${encodeURIComponent(agent.id)}`)}>{agent.id}</button>
    <span className="shrink-0 text-muted-foreground">{agent.intent || state}</span>
    <ControlButton label={paused ? "Resume" : "Pause"} icon={paused ? Play : Pause} size="icon-xs" variant="ghost" pending={pending} onClick={() => void run(swarmPaths.agent(agent.id, paused ? "resume" : "pause"), { ok: paused ? "Agent resumed" : "Agent pausing" })} />
    <ControlButton label="Stop" icon={Square} size="icon-xs" variant="ghost" pending={pending} onClick={() => void run(swarmPaths.agent(agent.id, "stop"), { ok: "Agent stopping" })} />
    {swarmId && <ControlButton label="Delete" icon={UserMinus} size="icon-xs" variant="ghost" pending={pending} onClick={() => setRemove(true)} />}
    {swarmId && <ConfirmAction open={remove} onOpenChange={setRemove} title={`Delete ${agent.id}?`} description="The process is signalled, then its roster row, folder and mesh threads are removed. The kill is recorded in the chain. The swarm itself stays." confirmLabel="Delete agent" pending={pending}
      onConfirm={async () => { await run(swarmPaths.removeAgent(swarmId, agent.id), { method: "DELETE", ok: "Agent deleted" }); setRemove(false); }} />}
  </li>;
}

/** Spawn host and/or boxed agents into a swarm (the backend's spawn core, one path). */
function SpawnDialog({ swarm, open, onOpenChange, pending }: { swarm: OpsSwarm; open: boolean; onOpenChange: (open: boolean) => void; pending: boolean }) {
  const { run } = useSwarmRun();
  const [host, setHost] = useState("1");
  const [boxed, setBoxed] = useState("0");
  const [mission, setMission] = useState("");
  const hostN = Math.max(0, Math.min(8, Number(host) || 0));
  const boxedN = Math.max(0, Math.min(16, Number(boxed) || 0));
  return <PromptDialog open={open} onOpenChange={onOpenChange} title={`Start agents in ${swarm.title || swarm.id}`} description="Host agents run as processes on this machine; boxed agents need a running container engine." placeholder="Mission for the new agents (optional)" confirmLabel="Start agents" pending={pending} multiline initial={mission}
    onSubmit={async value => {
      setMission(value);
      await run(swarmPaths.spawn(), { body: { swarm: swarm.id, mission: value, host: hostN, boxed: boxedN }, ok: "Agents started" });
      onOpenChange(false);
    }}>
    <div className="flex flex-wrap items-end gap-2">
      <label className="space-y-1 text-xs text-muted-foreground"><span>Host</span><input aria-label="Host agents" type="number" min={0} max={8} value={host} onChange={event => setHost(event.target.value)} className="block h-8 w-20 rounded-[var(--radius-control)] border border-[var(--field-border)] bg-[var(--field-surface)] px-2 text-sm text-foreground" /></label>
      <label className="space-y-1 text-xs text-muted-foreground"><span>Boxed</span><input aria-label="Boxed agents" type="number" min={0} max={16} value={boxed} onChange={event => setBoxed(event.target.value)} className="block h-8 w-20 rounded-[var(--radius-control)] border border-[var(--field-border)] bg-[var(--field-surface)] px-2 text-sm text-foreground" /></label>
      {hostN + boxedN === 0 && <p className="text-[11px] text-muted-foreground">Ask for at least one agent.</p>}
    </div>
  </PromptDialog>;
}

/** The list, with its own honest empty state. One control runs at a time, page-wide. */
export function SwarmList({ swarms, loading, error, onOpenChat, className }: { swarms?: OpsSwarm[]; loading?: boolean; error?: Error | null; onOpenChat?: (swarmId: string) => void; className?: string }) {
  const { pending } = useSwarmRun();
  if (loading) return <div role="status" aria-label="Loading swarms" className="space-y-2 p-2">{Array.from({ length: 3 }, (_, index) => <div key={index} className="h-9 animate-pulse rounded-[var(--radius-control)] bg-muted/40" />)}</div>;
  if (error) return <p role="alert" className="p-2 text-xs text-destructive">{error.message}</p>;
  if (!swarms?.length) return <p className="p-2 text-xs text-muted-foreground">No swarms yet. Start one below, and its folder appears here.</p>;
  return <div className={cn("space-y-1.5", className)}>
    {swarms.map(swarm => <SwarmRow key={swarm.id} swarm={swarm} pending={pending} onOpenChat={onOpenChat ? () => onOpenChat(swarm.id) : undefined} />)}
  </div>;
}
