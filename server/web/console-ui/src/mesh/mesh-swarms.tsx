/**
 * The mesh rail's Swarms section, wired to the swarm mechanics.
 *
 * Each swarm folder expands to its mesh chat, one DM row per speaking agent
 * (the thread view is the same channel filtered to the agent), and the swarm's
 * own controls: pause / resume, steer, stop, boxes. The rail data is the mesh
 * API's; the controls are the ops API's, read through the same swarm hooks the
 * Swarm page uses (one component per verb, never a second path).
 */
import { useState } from "react";
import { Boxes, ChevronDown, Pause, Play, Send, Square, Users } from "lucide-react";
import { cn } from "@/lib/utils";
import { participantId, meshThreadTitle, type MeshSwarmFolder, type MeshThreadSummary } from "./types";
import { swarmPaths } from "@/ops/swarm";
import { ControlButton, PromptDialog, SwarmState } from "@/ops/swarm-controls";
import { useBoxes, useSwarms, useSwarmRun } from "@/ops/swarm-api";
import { SwarmBoxes } from "@/ops/swarm-boxes";

function UnreadDot({ unread }: { unread?: boolean | number }) {
  const count = typeof unread === "number" ? unread : unread ? 1 : 0;
  if (count <= 0) return null;
  return <span data-mesh-unread="" aria-label={count > 1 ? `${count} unread` : "Unread"} className="ml-auto size-1.5 shrink-0 rounded-full bg-primary" />;
}

export function MeshSwarmFolder({ folder, activeThreadId, activeDmAgent, onOpen }: {
  folder: MeshSwarmFolder;
  activeThreadId?: string;
  activeDmAgent?: string;
  onOpen: (selection: { threadId: string; dm?: { swarmId: string; agentId: string }; title: string }) => void;
}) {
  const [open, setOpen] = useState(true);
  const [steer, setSteer] = useState(false);
  const [boxesOpen, setBoxesOpen] = useState(false);
  const { run, pending } = useSwarmRun();
  const swarms = useSwarms();
  const boxes = useBoxes();
  const definition = swarms.data?.swarms.find(row => row.id === folder.swarm_id);
  const status = typeof definition?.status === "string" ? definition.status : "";
  const paused = status === "paused";
  const main: MeshThreadSummary | undefined = folder.threads[0];
  const agents = [...new Set(folder.threads.flatMap(thread => (thread.participants ?? []).map(participantId)))].filter(id => id && id !== "operator");
  return <div data-mesh-swarm-folder={folder.swarm_id} className="mb-0.5">
    <div className="group flex h-7 w-full items-center gap-1.5 rounded-[var(--radius-control)] px-2 text-xs text-muted-foreground hover:bg-[var(--surface-hover)]">
      <button type="button" aria-expanded={open} aria-label={`${folder.title || folder.swarm_id} folder`} onClick={() => setOpen(value => !value)} className="flex min-w-0 flex-1 items-center gap-1.5 text-left">
        <Users className="size-3.5 shrink-0" aria-hidden="true" />
        <span className="min-w-0 flex-1 truncate font-medium text-foreground/80">{folder.title?.trim() || folder.swarm_id}</span>
        {status && <SwarmState state={status} />}
        <span className="shrink-0 rounded-full bg-muted px-1.5 py-0.5 font-mono text-[10px] tabular-nums">{folder.threads.length}</span>
        <ChevronDown className={cn("size-3 shrink-0 transition-transform", open && "rotate-180")} aria-hidden="true" />
      </button>
    </div>
    {open && <div data-mesh-folder-body="" className="ml-3 mt-0.5 space-y-0.5 border-l border-border/60 pl-2">
      <div className="flex flex-wrap items-center gap-1 px-1 py-0.5" data-mesh-swarm-controls="">
        <ControlButton label={paused ? "Resume" : "Pause"} icon={paused ? Play : Pause} size="xs" variant="ghost" pending={pending} onClick={() => void run(swarmPaths.fleet(paused ? "resume" : "pause"), { body: { swarm: folder.swarm_id }, ok: paused ? "Swarm resumed" : "Swarm pausing" })} />
        <ControlButton label="Steer" icon={Send} size="xs" variant="ghost" pending={pending} onClick={() => setSteer(true)} />
        <ControlButton label="Stop" icon={Square} size="xs" variant="ghost" pending={pending} disabled={status === "stopped"} reason="This swarm is not running" onClick={() => void run(swarmPaths.fleet("stop"), { body: { swarm: folder.swarm_id }, ok: "Swarm stopping" })} />
        <ControlButton label="Boxes" icon={Boxes} size="xs" variant="ghost" pending={false} onClick={() => setBoxesOpen(value => !value)} />
      </div>
      {boxesOpen && <div className="px-1 pb-1"><SwarmBoxes boxes={boxes.data} swarmId={folder.swarm_id} pending={pending} /></div>}
      {/* NESTED DEEPER (operator 2026-12-16): the folder is one step; its chat is the next
          step (the DM rows hang under THE CHAT, one more indent). */}
      {main && <div data-mesh-chat-nest="" className="space-y-0.5">
        <button
          type="button"
          data-mesh-row=""
          data-mesh-thread-id={main.id}
          aria-current={(!activeDmAgent && activeThreadId === main.id) || undefined}
          onClick={() => onOpen({ threadId: main.id, title: meshThreadTitle(main) })}
          className={cn("flex h-7 w-full min-w-0 items-center gap-1.5 rounded-[var(--radius-control)] px-2 text-xs", !activeDmAgent && activeThreadId === main.id ? "bg-[var(--surface-selected)] text-foreground" : "text-muted-foreground hover:bg-[var(--surface-hover)]")}
        >
          <span className="min-w-0 flex-1 truncate text-left">{meshThreadTitle(main)}</span>
          <UnreadDot unread={main.unread} />
        </button>
        <div className="ml-3 space-y-0.5 border-l border-border/60 pl-2">
          {agents.map(agent => <button
            key={agent}
            type="button"
            data-mesh-row=""
            data-mesh-dm-agent={agent}
            aria-current={(activeDmAgent === agent && activeThreadId === main?.id) || undefined}
            onClick={() => main && onOpen({ threadId: main.id, dm: { swarmId: folder.swarm_id, agentId: agent }, title: `${agent} (DM)` })}
            className={cn("flex h-7 w-full min-w-0 items-center gap-1.5 rounded-[var(--radius-control)] px-2 text-xs", activeDmAgent === agent ? "bg-[var(--surface-selected)] text-foreground" : "text-muted-foreground hover:bg-[var(--surface-hover)]")}
          >
            <span className="size-1.5 shrink-0 rounded-full bg-muted-foreground/50" aria-hidden="true" />
            <span className="min-w-0 flex-1 truncate text-left">{agent}</span>
          </button>)}
        </div>
      </div>}
    </div>}
    <PromptDialog open={steer} onOpenChange={setSteer} title={`Steer ${folder.title || folder.swarm_id}`} placeholder="What should the agents know?" confirmLabel="Send" multiline pending={pending}
      onSubmit={async value => { await run(swarmPaths.fleet("steer"), { body: { swarm: folder.swarm_id, message: value }, ok: "Steer sent" }); setSteer(false); }} />
  </div>;
}
