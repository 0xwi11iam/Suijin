/**
 * /swarm - This Swarm, exactly the operator's sketch (2026-12-16) and nothing else:
 * the Uptime and Cost tiles, the Host/Boxed/Remote counter card, the Findings card,
 * and the CPU/RAM/Disk I/O graph cards on the right. Extra controls on this page are
 * slop (operator 2026-12-17: "literally everything else is slop") - the page is the
 * drawing. Swarm creation lives at /swarm/new (the rail's Swarm entry).
 *
 * NO EXPLAINING NOTES IN THE UI (standing rule): a card without data shows nothing
 * (an empty card, a dash) - never a sentence about mechanics or missing features.
 */
import { ChevronDown } from "lucide-react";
import { PageContent, PageHeader } from "@/components/page-header";
import { LoadingState } from "@/components/state-panel";
import { Disclosure } from "@/components/ui/disclosure";
import { useSwarms, useSwarmMetrics } from "@/ops/swarm-api";
import { CVSS_COLORS, findingRows, seriesPath, uptimeLabel } from "@/ops/swarm-page-model";

/** One bordered graph card: the sketch's right column. No samples = an empty graph area. */
function GraphCard({ label, values, color }: { label: string; values: readonly number[]; color: string }) {
  return <section aria-label={label} className="rounded-[var(--radius-panel)] border border-border/60 bg-card p-3">
    <h3 className="text-xs text-muted-foreground">{label}</h3>
    <svg role="img" aria-label={`${label} series`} viewBox="0 0 200 56" className="mt-2 h-14 w-full" preserveAspectRatio="none">
      {values.length > 0 && <path d={seriesPath(values, 200, 56)} fill="none" stroke={color} strokeWidth="1.5" vectorEffect="non-scaling-stroke" />}
    </svg>
  </section>;
}

/** The sketch's counter card: three columns, bold labels, very large numbers. A count
 *  the backend cannot serve is a dash, nothing more. */
function CounterCard({ counts }: { counts?: { host: number; boxed: number; remote?: number } }) {
  const items = [
    { label: "Host", value: counts ? String(counts.host) : "—" },
    { label: "Boxed", value: counts ? String(counts.boxed) : "—" },
    { label: "Remote", value: counts?.remote !== undefined ? String(counts.remote) : "—" },
  ];
  return <section aria-label="Agent counts" className="rounded-[var(--radius-panel)] border border-border/60 bg-card px-6 py-5">
    <div className="grid grid-cols-3 gap-6">
      {items.map(item => <div key={item.label} className="min-w-0">
        <p className="text-sm font-semibold">{item.label}</p>
        <p className="mt-1 text-4xl font-bold tabular-nums">{item.value}</p>
      </div>)}
    </div>
  </section>;
}

export function SwarmPage() {
  const swarms = useSwarms();
  const rows = swarms.data?.swarms ?? [];
  const selected = rows[0];
  const metrics = useSwarmMetrics(selected?.id);

  if (swarms.isPending) return <PageContent><LoadingState label="Reading the swarm" variant="detail" /></PageContent>;
  const m = metrics.data;
  const cpu = (m?.series?.host_cpu ?? []).map(p => p.cpu);
  const ram = (m?.series?.host_ram ?? []).map(p => p.ram);
  const disk = (m?.series?.host_disk ?? []).map(p => p.disk);
  const findings = findingRows(m?.findings ?? []);
  return <PageContent>
    <PageHeader title="This Swarm" summary="" />
    <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,20rem)]">
      <div className="min-w-0 space-y-4">
        <div className="grid grid-cols-3 gap-3">
          <section aria-label="Uptime" className="col-span-1 rounded-[var(--radius-panel)] border border-border/60 bg-card px-4 py-3">
            <h2 className="text-xs text-muted-foreground">Uptime</h2>
            <p className="mt-1 text-2xl font-semibold tabular-nums" data-uptime>{uptimeLabel(m?.uptime_s)}</p>
          </section>
          <section aria-label="Cost" className="col-span-2 rounded-[var(--radius-panel)] border border-border/60 bg-card px-4 py-3">
            <h2 className="text-xs text-muted-foreground">Cost</h2>
            <p className="mt-1 h-7 text-2xl font-semibold tabular-nums">{m?.cost != null ? `$${Number(m.cost).toFixed(2)}` : ""}</p>
          </section>
        </div>
        <CounterCard counts={m?.counts} />
        <section aria-label="Findings" className="rounded-[var(--radius-panel)] border border-border/60 bg-card p-3">
          <Disclosure summary={<span className="flex items-center gap-2 text-sm font-medium">Findings <ChevronDown className="size-3.5 text-muted-foreground" /></span>} defaultOpen>
            <ul className="space-y-1.5 pt-2">
              {findings.map(row => <li key={row.ref} className="flex min-w-0 items-baseline gap-3 rounded-[var(--radius-control)] bg-muted/30 px-3 py-2 text-sm">
                <span className="shrink-0 font-mono text-xs text-muted-foreground">{row.ref}</span>
                {/* The CVSS number ITSELF is coloured by band (no dot). */}
                <span className="shrink-0 text-xs font-semibold tabular-nums" style={{ color: CVSS_COLORS[row.band] }}>
                  CVSS {row.cvss != null ? row.cvss.toFixed(1) : "—"}
                </span>
                <span className="min-w-0 truncate">{row.title}</span>
              </li>)}
            </ul>
          </Disclosure>
        </section>
      </div>
      <div className="min-w-0 space-y-3">
        <GraphCard label="CPU usage graph for this swarm" values={cpu} color="#22d3ee" />
        <GraphCard label="RAM usage graph for this swarm" values={ram} color="#a78bfa" />
        <GraphCard label="Disk I/O usage graph for this swarm" values={disk} color="#fbbf24" />
      </div>
    </div>
  </PageContent>;
}
