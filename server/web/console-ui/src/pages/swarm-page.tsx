/**
 * /swarm — This Swarm (operator sketch 1, 2026-12-16) over the wired controls.
 *
 * The sketch's cards first: the This Swarm header, Uptime and Cost tiles, the
 * Host/Boxed/Remote counter card, the Findings card, and the CPU/RAM/Disk graph
 * cards on the right. Under them, every control the ops API exposes stays wired
 * (fleet strip, swarm list, intent composer, boxes, audit) with honest
 * pending/disabled/error states. Numbers come from the swarm metrics route and
 * /api/ops/host-stats; a number with no source is an honest empty state.
 */
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { ChevronDown, Users } from "lucide-react";
import { PageContent, PageHeader } from "@/components/page-header";
import { LoadingState } from "@/components/state-panel";
import { Button } from "@/components/ui/button";
import { Disclosure } from "@/components/ui/disclosure";
import { FlashBar } from "@/ops/ui";
import { useBoxes, useSwarms, useSwarmMetrics, useSwarmOverview, useSwarmRun } from "@/ops/swarm-api";
import { SwarmFleet, IntentComposer } from "@/ops/swarm-overview";
import { SwarmList } from "@/ops/swarm-sections";
import { SwarmBoxes } from "@/ops/swarm-boxes";
import { SwarmAudit } from "@/ops/swarm-audit";
import { CVSS_COLORS, findingRows, seriesPath, uptimeLabel } from "@/ops/swarm-page-model";

/** One bordered graph card: the sketch's right column. A series with no samples says so. */
function GraphCard({ label, values, color }: { label: string; values: readonly number[]; color: string }) {
  return <section aria-label={label} className="rounded-[var(--radius-panel)] border border-border/60 bg-card p-3">
    <h3 className="text-xs text-muted-foreground">{label}</h3>
    {values.length ? <svg role="img" aria-label={`${label} series`} viewBox="0 0 200 56" className="mt-2 h-14 w-full" preserveAspectRatio="none">
      <path d={seriesPath(values, 200, 56)} fill="none" stroke={color} strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
    </svg> : <p className="mt-2 flex h-14 items-center text-xs text-muted-foreground/70">No samples yet.</p>}
  </section>;
}

/** The sketch's counter card: three columns, bold labels, very large numbers. A count
 *  the backend cannot serve yet carries its own note instead of a made-up number. */
function CounterCard({ counts }: { counts?: { host: number; boxed: number; remote?: number; remote_note?: string } }) {
  const items = [
    { label: "Host", value: counts ? String(counts.host) : "—", note: "" },
    { label: "Boxed", value: counts ? String(counts.boxed) : "—", note: "" },
    { label: "Remote", value: counts?.remote !== undefined ? String(counts.remote) : "—", note: counts?.remote_note ?? "" },
  ];
  return <section aria-label="Agent counts" className="rounded-[var(--radius-panel)] border border-border/60 bg-card px-6 py-5">
    <div className="grid grid-cols-3 gap-6">
      {items.map(item => <div key={item.label} className="min-w-0">
        <p className="text-sm font-semibold">{item.label}</p>
        <p className="mt-1 text-4xl font-bold tabular-nums">{item.value}</p>
        {item.note && <p className="mt-1 text-[11px] leading-4 text-muted-foreground/70">{item.note}</p>}
      </div>)}
    </div>
  </section>;
}

export function SwarmPage() {
  const navigate = useNavigate();
  const overview = useSwarmOverview();
  const swarms = useSwarms();
  const boxes = useBoxes();
  const { pending } = useSwarmRun();
  const rows = swarms.data?.swarms ?? [];
  const [focus, setFocus] = useState("");
  const selected = rows.find(row => row.id === focus) ?? rows[0];
  const metrics = useSwarmMetrics(selected?.id);
  const openMesh = (swarmId: string) => navigate(`/mesh?thread=${encodeURIComponent(`swarm:${swarmId}`)}&title=${encodeURIComponent(swarmId)}`);

  if (overview.isPending && swarms.isPending) return <PageContent><LoadingState label="Reading the swarm" variant="detail" /></PageContent>;
  const m = metrics.data;
  const cpu = (m?.series?.host_cpu ?? []).map(p => p.cpu);
  const ram = (m?.series?.host_ram ?? []).map(p => p.ram);
  const disk = (m?.series?.host_disk ?? []).map(p => p.disk);
  const findings = findingRows(m?.findings ?? []);
  return <PageContent>
    <PageHeader title="This Swarm" summary="" />
    <FlashBar />
    {overview.error && <p role="alert" className="text-sm text-destructive">{overview.error.message}</p>}
    {rows.length > 1 && <label className="block max-w-72 space-y-1 text-xs text-muted-foreground">
      <span>Swarm</span>
      <select aria-label="Selected swarm" value={selected?.id ?? ""} onChange={event => setFocus(event.target.value)} className="h-8 w-full rounded-[var(--radius-control)] border border-[var(--field-border)] bg-[var(--field-surface)] px-2 text-xs text-foreground">
        {rows.map(row => <option key={row.id} value={row.id}>{row.title || row.id}</option>)}
      </select>
    </label>}
    <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,20rem)]">
      <div className="min-w-0 space-y-4">
        <div className="grid grid-cols-3 gap-3">
          <section aria-label="Uptime" className="col-span-1 rounded-[var(--radius-panel)] border border-border/60 bg-card px-4 py-3">
            <h2 className="text-xs text-muted-foreground">Uptime</h2>
            <p className="mt-1 text-2xl font-semibold tabular-nums" data-uptime>{uptimeLabel(m?.uptime_s)}</p>
          </section>
          <section aria-label="Cost" className="col-span-2 rounded-[var(--radius-panel)] border border-border/60 bg-card px-4 py-3">
            <h2 className="text-xs text-muted-foreground">Cost</h2>
            {m?.cost != null ? <p className="mt-1 text-2xl font-semibold tabular-nums">${Number(m.cost).toFixed(2)}</p>
              : <p className="mt-1 text-sm text-muted-foreground">{(m as { cost_note?: string } | undefined)?.cost_note ?? "No cost data yet."}</p>}
          </section>
        </div>
        <CounterCard counts={m?.counts} />
        <section aria-label="Findings" className="rounded-[var(--radius-panel)] border border-border/60 bg-card p-3">
          <Disclosure summary={<span className="flex items-center gap-2 text-sm font-medium">Findings <ChevronDown className="size-3.5 text-muted-foreground" /></span>} defaultOpen>
            {findings.length ? <ul className="space-y-1.5 pt-2">
              {findings.map(row => <li key={row.ref} className="flex min-w-0 items-baseline gap-3 rounded-[var(--radius-control)] bg-muted/30 px-3 py-2 text-sm">
                <span className="shrink-0 font-mono text-xs text-muted-foreground">{row.ref}</span>
                <span className="flex shrink-0 items-center gap-1.5 text-xs tabular-nums" style={{ color: CVSS_COLORS[row.band] }}>
                  <span aria-hidden="true" className="size-2 rounded-full" style={{ background: CVSS_COLORS[row.band] }} />
                  CVSS {row.cvss != null ? row.cvss.toFixed(1) : "—"}
                </span>
                <span className="min-w-0 truncate">{row.title}</span>
              </li>)}
            </ul> : <p className="px-1 pt-2 text-sm text-muted-foreground">No findings recorded for this swarm.</p>}
          </Disclosure>
        </section>
      </div>
      <div className="min-w-0 space-y-3">
        <GraphCard label="CPU usage" values={cpu} color="#22d3ee" />
        <GraphCard label="RAM usage" values={ram} color="#a78bfa" />
        <GraphCard label="Disk I/O usage" values={disk} color="#fbbf24" />
      </div>
    </div>

    <div className="mt-6 space-y-6">
      <SwarmFleet overview={overview.data} swarms={swarms.data} pending={pending} />
      {overview.data?.coordinator && !overview.data.coordinator.running && <p className="text-xs text-muted-foreground">The coordinator is not running. Start it above before spawning agents.</p>}
      <section aria-label="Swarms" className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-medium">Swarms</h2>
          <Button variant="outline" size="sm" onClick={() => navigate("/swarm/new")}>New swarm</Button>
        </div>
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,22rem)]">
          <SwarmList swarms={rows} loading={swarms.isPending} error={swarms.error instanceof Error ? swarms.error : null} onOpenChat={openMesh} />
          <IntentComposer swarmIds={rows.map(row => row.id)} pending={pending} />
        </div>
      </section>
      {selected && <section aria-label="This swarm's machines" className="space-y-3">
        <h2 className="flex items-center gap-2 text-sm font-medium"><Users className="size-4 text-primary" aria-hidden="true" />{selected.title || selected.id}</h2>
        <div className="grid gap-4 lg:grid-cols-2">
          <div className="rounded-[var(--radius-panel)] border border-border/60 bg-card p-3"><SwarmBoxes boxes={boxes.data} swarmId={selected.id} pending={pending} image={boxes.data?.image} /></div>
          <div className="rounded-[var(--radius-panel)] border border-border/60 bg-card p-3"><SwarmAudit swarmId={selected.id} pending={pending} /></div>
        </div>
      </section>}
    </div>
  </PageContent>;
}
