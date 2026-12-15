/**
 * The boxes a swarm owns, and the box verbs the ops API offers.
 *
 * The list is the ops API's own boxes board (`GET /api/ops/boxes`), filtered to
 * this swarm by the engagement carried in the sandbox name. The warm pile is a
 * separate, labelled row group: pooled boxes belong to nobody yet.
 */
import { useState } from "react";
import { Boxes, RefreshCw, Square, Trash2 } from "lucide-react";
import { boxesForSwarm, swarmPaths, type BoxesState } from "./swarm";
import { ControlButton } from "./swarm-controls";
import { useSwarmRun } from "./swarm-api";

export function SwarmBoxes({ boxes, swarmId, pending, image }: {
  boxes?: BoxesState;
  swarmId: string;
  pending: boolean;
  /** The template image, shown with the build verb when it is stale or missing. */
  image?: { exists: boolean; fresh: boolean | null; tag?: string };
}) {
  const { run } = useSwarmRun();
  const owned = boxesForSwarm(boxes, swarmId);
  const engine = boxes?.engine && boxes.engine !== "not running";
  const disabledReason = !engine ? "No container engine is running" : "";
  return <section aria-label="Boxes" data-swarm-boxes="" className="space-y-2">
    <div className="flex flex-wrap items-center gap-1.5">
      <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground"><Boxes className="size-3.5" aria-hidden="true" />Boxes {engine ? `· ${boxes?.engine}` : "· no engine"}</span>
      <ControlButton label="Refresh" icon={RefreshCw} pending={pending} onClick={() => void run(swarmPaths.boxesRefresh(), { ok: "Boxes refreshed" })} />
      <ControlButton label="Summon 4" icon={Boxes} pending={pending} disabled={!engine} reason={disabledReason} onClick={() => void run(swarmPaths.boxesSummon(), { body: { n: 4, engagement: swarmId }, ok: "Warm boxes summoned" })} />
      <ControlButton label="Destroy idle" icon={Trash2} pending={pending} disabled={!engine} reason={disabledReason} onClick={() => void run(swarmPaths.boxesDestroyIdle(), { ok: "Idle boxes destroyed" })} />
      {image && (!image.exists || image.fresh === false) && <ControlButton label={image.exists ? "Rebuild image" : "Build image"} icon={RefreshCw} variant="warning" pending={pending} disabled={!engine} reason={disabledReason} onClick={() => void run(swarmPaths.imageBuild(), { body: { force: image.exists }, ok: "Image build started" })} />}
    </div>
    {boxes?.error && <p role="alert" className="text-xs text-destructive">{boxes.error}</p>}
    {owned.length === 0 ? <p className="text-xs text-muted-foreground">{boxes?.loading ? "Reading the boxes…" : "No boxes for this swarm. Boxed agents get one when they spawn."}</p> : <ul className="space-y-1">
      {owned.map(box => <li key={box.name} data-swarm-box={box.name} className="flex flex-wrap items-center gap-2 rounded-[var(--radius-control)] border border-border/60 px-2 py-1 text-xs">
        <span className="min-w-0 flex-1 truncate font-mono text-foreground">{box.name}</span>
        <span className="text-muted-foreground">{box.running ? box.status || "running" : box.status || "stopped"}</span>
        {box.identity && <span className="text-muted-foreground">{box.identity}</span>}
        <ControlButton label="Stop" icon={Square} size="icon-xs" variant="ghost" pending={pending} disabled={!engine || !box.running} reason={!engine ? disabledReason : "Already stopped"} onClick={() => void run(swarmPaths.sandboxStop(box.name), { ok: "Box stopped" })} />
      </li>)}
    </ul>}
    {(boxes?.pool?.size ?? 0) > 0 && <p className="text-[11px] text-muted-foreground" data-swarm-pool="">Warm pile: {boxes?.pool?.size} ready · target {boxes?.pool?.target}</p>}
  </section>;
}
