/**
 * The Swarm page's top half: the fleet strip and every fleet-wide verb.
 *
 * Fleet-wide here means "the whole machine": pause / resume / steer / mission
 * address every live agent (the backend's no-swarm scope), stop-everything is
 * its own route, and the coordinator has a start. Each control is a real route
 * press with an honest state: disabled while a press is pending, the answer
 * (or the failure) on the page's flash line.
 */
import { useState } from "react";
import { OctagonX, Pause, Play, Plus, Send, Target, Terminal } from "lucide-react";
import type { OpsOverview } from "./api";
import { swarmPaths, swarmAgentCounts } from "./swarm";
import type { SwarmsData } from "./swarm-sections";
import { ConfirmAction, ControlButton, Count, PromptDialog, SwarmState } from "./swarm-controls";
import { useSwarmRun } from "./swarm-api";

export function SwarmFleet({ overview, swarms, pending }: { overview?: OpsOverview; swarms?: SwarmsData; pending: boolean }) {
  const { run } = useSwarmRun();
  const [mission, setMission] = useState(false);
  const [steer, setSteer] = useState(false);
  const [stopAll, setStopAll] = useState(false);
  const coordinator = overview?.coordinator;
  const paused = Boolean(overview?.fleet?.pause_flag);
  const counts = overview?.counts ?? {};
  const rows = swarms?.swarms ?? [];
  const configured = rows.reduce((sum, row) => { const c = swarmAgentCounts(row); return { host: sum.host + c.host, boxed: sum.boxed + c.boxed }; }, { host: 0, boxed: 0 });
  const alive = Number(counts.alive ?? 0);

  return <section aria-label="Fleet" data-swarm-fleet="" className="space-y-3">
    <div className="flex flex-wrap items-center gap-2">
      <span data-swarm-coordinator={coordinator?.running ? "running" : "stopped"} className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
        Coordinator <SwarmState state={coordinator?.running ? "running" : "stopped"} />
        {coordinator?.bus && <span className="font-mono text-[10px]">{coordinator.bus}</span>}
      </span>
      <ControlButton label="Start coordinator" icon={Terminal} pending={pending} disabled={Boolean(coordinator?.running)} reason="The coordinator is already running" onClick={() => void run(swarmPaths.coordinatorStart(), { ok: "Coordinator started" })} />
    </div>
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-6">
      <Count label="Swarms" value={rows.length} />
      <Count label="Agents alive" value={alive} hint={`${counts.agents ?? 0} on the roster`} />
      <Count label="Configured" value={`${configured.host} + ${configured.boxed}`} hint="host + boxed" />
      <Count label="Queue" value={Number(counts.open ?? 0) + Number(counts.running ?? 0)} hint={`${counts.open ?? 0} open · ${counts.running ?? 0} running`} />
      <Count label="Boxed alive" value={Number(counts.boxed ?? 0)} />
      <Count label="Fleet" value={paused ? "paused" : "running"} />
    </div>
    <div className="flex flex-wrap items-center gap-2">
      <ControlButton label={paused ? "Resume fleet" : "Pause fleet"} icon={paused ? Play : Pause} pending={pending} onClick={() => void run(swarmPaths.fleet(paused ? "resume" : "pause"), { ok: paused ? "Fleet resumed" : "Fleet pausing" })} />
      <ControlButton label="Steer the fleet" icon={Send} pending={pending} onClick={() => setSteer(true)} />
      <ControlButton label="Fleet mission" icon={Target} pending={pending} onClick={() => setMission(true)} />
      <ControlButton label="Stop everything" icon={OctagonX} variant="danger" pending={pending} onClick={() => setStopAll(true)} />
    </div>
    <PromptDialog open={steer} onOpenChange={setSteer} title="Steer the fleet" description="One message, read by every agent at its next step." placeholder="What should every agent know?" confirmLabel="Send" multiline pending={pending}
      onSubmit={async value => { await run(swarmPaths.fleet("steer"), { body: { message: value }, ok: "Steer sent" }); setSteer(false); }} />
    <PromptDialog open={mission} onOpenChange={setMission} title="Fleet mission" description="Replaces the standing mission of every agent." placeholder="The mission" confirmLabel="Set mission" multiline pending={pending}
      onSubmit={async value => { await run(swarmPaths.mission(), { body: { mission: value }, ok: "Mission set" }); setMission(false); }} />
    <ConfirmAction open={stopAll} onOpenChange={setStopAll} title="Stop everything?" description="Every agent finishes its step and exits, the coordinator stops, and every sandbox is removed. Engagement data on the host is untouched." confirmLabel="Stop everything" pending={pending}
      onConfirm={async () => { await run(swarmPaths.stopAll(), { ok: "Everything stopped" }); setStopAll(false); }} />
  </section>;
}

/** The small "add work" form: queue an intent into one swarm (or the default one). */
export function IntentComposer({ swarmIds, pending }: { swarmIds: string[]; pending: boolean }) {
  const { run } = useSwarmRun();
  const [text, setText] = useState("");
  const [swarm, setSwarm] = useState("");
  const [force, setForce] = useState(false);
  const target = swarm || swarmIds[0] || "default";
  const submit = async () => {
    const value = text.trim();
    if (!value || pending) return;
    const done = await run(swarmPaths.intents(), { body: { text: value, swarm: target, force }, ok: "Queued" });
    if (done) setText("");
  };
  return <form data-swarm-intent-form="" className="space-y-2" onSubmit={event => { event.preventDefault(); void submit(); }}>
    <label className="block space-y-1 text-xs text-muted-foreground">
      <span>Queue work</span>
      <textarea aria-label="Intent text" value={text} onChange={event => setText(event.target.value)} rows={2} placeholder="What should the swarm do?" className="w-full rounded-[var(--radius-control)] border border-[var(--field-border)] bg-[var(--field-surface)] px-3 py-2 text-sm text-foreground outline-none placeholder:text-muted-foreground focus-visible:outline-1 focus-visible:outline-offset-2 focus-visible:outline-foreground/40" />
    </label>
    <div className="flex flex-wrap items-center gap-2">
      <select aria-label="Swarm" value={target} onChange={event => setSwarm(event.target.value)} className="h-8 rounded-[var(--radius-control)] border border-[var(--field-border)] bg-[var(--field-surface)] px-2 text-xs text-foreground">
        {(swarmIds.length ? swarmIds : ["default"]).map(id => <option key={id} value={id}>{id}</option>)}
      </select>
      <label className="flex items-center gap-1.5 text-xs text-muted-foreground"><input type="checkbox" checked={force} onChange={event => setForce(event.target.checked)} />Skip the prior-work check</label>
      <ControlButton label="Queue" icon={Plus} pending={pending} disabled={!text.trim()} reason="Write what the swarm should do first" onClick={() => void submit()} />
    </div>
  </form>;
}
