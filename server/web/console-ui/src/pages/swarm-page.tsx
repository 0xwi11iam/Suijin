/**
 * /swarm — the swarm mechanics, wired.
 *
 * One page, every verb the ops API exposes: the fleet strip (coordinator,
 * fleet-wide pause/resume/steer/mission, stop-everything), the swarm list (each
 * row expands into its agents and queue, with per-swarm and per-agent verbs),
 * the intent composer, and the boxes panel per swarm. Controls are honest:
 * disabled while pending, the route's own answer on the flash line, errors shown.
 */
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { Users } from "lucide-react";
import { PageContent, PageHeader } from "@/components/page-header";
import { LoadingState } from "@/components/state-panel";
import { Button } from "@/components/ui/button";
import { FlashBar } from "@/ops/ui";
import { useBoxes, useSwarms, useSwarmOverview, useSwarmRun } from "@/ops/swarm-api";
import { SwarmFleet, IntentComposer } from "@/ops/swarm-overview";
import { SwarmList } from "@/ops/swarm-sections";
import { SwarmBoxes } from "@/ops/swarm-boxes";
import { SwarmAudit } from "@/ops/swarm-audit";

export function SwarmPage() {
  const navigate = useNavigate();
  const overview = useSwarmOverview();
  const swarms = useSwarms();
  const boxes = useBoxes();
  const { pending } = useSwarmRun();
  const rows = swarms.data?.swarms ?? [];
  const [focus, setFocus] = useState("");
  const selected = rows.find(row => row.id === focus) ?? rows[0];
  const openMesh = (swarmId: string) => navigate(`/mesh?thread=${encodeURIComponent(`swarm:${swarmId}`)}&title=${encodeURIComponent(swarmId)}`);

  if (overview.isPending && swarms.isPending) return <PageContent><LoadingState label="Reading the swarm" variant="detail" /></PageContent>;
  return <PageContent>
    <PageHeader title="Swarm" summary="Every swarm on this machine: the fleet, each swarm's agents and queue, and the boxes they run in." />
    <FlashBar />
    {overview.error && <p role="alert" className="text-sm text-destructive">{overview.error.message}</p>}
    <div className="space-y-6">
      <SwarmFleet overview={overview.data} swarms={swarms.data} pending={pending} />
      {overview.data?.coordinator && !overview.data.coordinator.running && <p className="text-xs text-muted-foreground">The coordinator is not running. Start it above before spawning agents.</p>}
      <section aria-label="Swarms" className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-medium">Swarms</h2>
          <Button variant="outline" size="sm" onClick={() => navigate("/chats?new=1")}>New swarm</Button>
        </div>
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,22rem)]">
          <SwarmList swarms={rows} loading={swarms.isPending} error={swarms.error instanceof Error ? swarms.error : null} onOpenChat={openMesh} />
          <div className="space-y-2">
            <IntentComposer swarmIds={rows.map(row => row.id)} pending={pending} />
            {rows.length > 1 && <label className="block space-y-1 text-xs text-muted-foreground">
              <span>Show a swarm's boxes and audit</span>
              <select aria-label="Selected swarm" value={selected?.id ?? ""} onChange={event => setFocus(event.target.value)} className="h-8 w-full rounded-[var(--radius-control)] border border-[var(--field-border)] bg-[var(--field-surface)] px-2 text-xs text-foreground">
                {rows.map(row => <option key={row.id} value={row.id}>{row.title || row.id}</option>)}
              </select>
            </label>}
          </div>
        </div>
      </section>
      {selected && <section aria-label="This swarm" className="space-y-3">
        <h2 className="flex items-center gap-2 text-sm font-medium"><Users className="size-4 text-primary" aria-hidden="true" />{selected.title || selected.id}</h2>
        <div className="grid gap-4 lg:grid-cols-2">
          <div className="rounded-[var(--radius-panel)] border border-border/60 bg-card p-3"><SwarmBoxes boxes={boxes.data} swarmId={selected.id} pending={pending} image={boxes.data?.image} /></div>
          <div className="rounded-[var(--radius-panel)] border border-border/60 bg-card p-3"><SwarmAudit swarmId={selected.id} pending={pending} /></div>
        </div>
      </section>}
    </div>
  </PageContent>;
}
