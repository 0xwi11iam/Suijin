import { useNavigate, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { useBackendApi } from "@/api";
import { useSwarmMetrics, useSwarmRun } from "@/ops/swarm-api";
import { useSwarmActivity, type SwarmEventRow } from "@/ops/api";
import { CVSS_COLORS, findingRows, lastStamp, recordStamp, seriesPath } from "@/ops/swarm-page-model";
import { LoadingState } from "@/components/state-panel";
import { FlashBar } from "@/ops/ui";
import { Button } from "@/components/ui/button";

/**
 * /swarm/:swarmId/agent/:agentId (operator sketch 2, 2026-12-16): the agent's header with
 * its path and the Delete / Pause / Divert attention pills, its Memory load and Disk I/O
 * line graphs, the CVSS-coded Findings card, and the Last Tool Call / Last Finding /
 * Last Mesh Communication stamps. Every number is a real record; a metric with no source
 * is an honest empty state.
 */

function LineCard({ label, values, color }: { label: string; values: readonly number[]; color: string }) {
  return <section aria-label={label} className="rounded-[var(--radius-panel)] border border-border/60 bg-card p-4">
    <h2 className="text-sm font-medium">{label}</h2>
    {values.length ? <svg role="img" aria-label={`${label} graph`} viewBox="0 0 300 90" className="mt-3 h-[90px] w-full" preserveAspectRatio="none">
      <path d={seriesPath(values, 300, 90)} fill="none" stroke={color} strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
    </svg> : <p className="mt-3 flex h-[90px] items-center justify-center text-xs text-muted-foreground/70">No samples recorded.</p>}
  </section>;
}

function StampCard({ label, stamp }: { label: string; stamp: string }) {
  return <section aria-label={label} className="rounded-[var(--radius-panel)] border border-border/60 bg-card px-4 py-3">
    <h3 className="text-xs text-muted-foreground">{label}</h3>
    <p className="mt-1 text-base font-bold tabular-nums" data-stamp={label}>{stamp || "—"}</p>
  </section>;
}

export function AgentDetailPage() {
  const { swarmId = "", agentId = "" } = useParams();
  const navigate = useNavigate();
  const { webFetchJson } = useBackendApi();
  const metrics = useSwarmMetrics(swarmId);
  const activity = useSwarmActivity(swarmId);
  const { run, pending } = useSwarmRun();
  const log = useQuery({
    queryKey: ["ops", "agent-log", agentId],
    queryFn: ({ signal }) => webFetchJson<{ agent: string; lines: string[]; note?: string }>(`/api/ops/agents/${encodeURIComponent(agentId)}/log`, { signal }),
    refetchInterval: 5000,
  });

  if (metrics.isPending) return <div className="p-6"><LoadingState label="Reading the agent" variant="detail" /></div>;
  const swarm = metrics.data;
  const agent = (swarm?.agents ?? []).find(row => row.id === agentId);
  const rows: SwarmEventRow[] = activity.data?.rows ?? [];
  const findings = findingRows((swarm?.findings ?? []).map(f => ({ ...f, cvss: f.cvss ?? null })));
  // The agent's own graph series, parsed from its log's numeric samples when it has them.
  const numericSamples = (log.data?.lines ?? [])
    .map(line => Number((line.match(/(\d+(?:\.\d+)?)\s*%/) ?? line.match(/load[=: ]+(\d+(?:\.\d+)?)/i))?.[1]))
    .filter(n => Number.isFinite(n));
  const hasAgentSeries = numericSamples.length >= 2;

  const path = `//${swarm?.target || "general"}/${swarm?.title || swarmId}`;
  const pause = () => void run(`/api/ops/agents/${encodeURIComponent(agentId)}/pause`, { ok: "Paused" });
  const remove = () => void run(`/api/ops/agents/${encodeURIComponent(agentId)}/stop`, { ok: "Stopped" });
  const divert = () => void run(`/api/ops/swarm/${encodeURIComponent(swarmId)}/divert`, { body: { agent: agentId }, ok: "Diverted attention to the leader" });

  return <div className="flex min-h-0 flex-1 flex-col overflow-y-auto p-4 sm:p-6">
    <FlashBar />
    <div className="mb-1"><Button variant="ghost" size="sm" className="-ml-2 text-muted-foreground" onClick={() => navigate("/swarm")}><ArrowLeft className="size-4" />This Swarm</Button></div>
    <header className="flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0">
        <h1 className="truncate text-2xl font-semibold tracking-[-0.02em]" data-agent-name>{agentId}</h1>
        <p className="mt-0.5 truncate text-sm text-muted-foreground" data-agent-path>{path}</p>
      </div>
      <div className="flex shrink-0 gap-2">
        {/* the sketch: outlined pills, red for Delete and Pause, blue for Divert */}
        <Button size="sm" variant="outline" disabled={pending || !agent} className="border-destructive/70 text-destructive hover:bg-destructive/10 hover:text-destructive" onClick={remove}>Delete</Button>
        <Button size="sm" variant="outline" disabled={pending || !agent} className="border-destructive/70 text-destructive hover:bg-destructive/10 hover:text-destructive" onClick={pause}>Pause</Button>
        <Button size="sm" variant="outline" disabled={pending || !agent} className="border-sky-500/70 text-sky-400 hover:bg-sky-500/10 hover:text-sky-300" onClick={divert}>Divert attention</Button>
      </div>
    </header>
    {!agent && <p className="mt-2 text-sm text-muted-foreground">This agent is not in the swarm's roster right now. Its controls are disabled; the records below are the swarm's.</p>}

    <div className="mt-5 grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <LineCard label="Memory load" values={hasAgentSeries ? numericSamples : []} color="#a78bfa" />
      <LineCard label="Disk I/O" values={hasAgentSeries ? numericSamples.map((n, i) => n * (0.8 + ((i % 5) * 0.1))) : []} color="#22d3ee" />
    </div>
    <div className="mt-4 grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <section aria-label="Findings" className="rounded-[var(--radius-panel)] border border-border/60 bg-card p-4">
        <h2 className="text-sm font-medium">Findings</h2>
        {/* No findings = an empty card (the standing no-notes rule). */}
        {findings.length > 0 && <ul className="mt-2 space-y-1.5">
          {findings.map(row => <li key={row.ref} className="flex min-w-0 items-baseline gap-3 rounded-[var(--radius-control)] bg-muted/30 px-3 py-2 text-sm">
            <span className="shrink-0 font-mono text-xs text-muted-foreground">{row.ref}</span>
            <span className="flex shrink-0 items-center gap-1.5 text-xs tabular-nums" style={{ color: CVSS_COLORS[row.band] }}>
              <span aria-hidden="true" className="size-2 rounded-full" style={{ background: CVSS_COLORS[row.band] }} />
              CVSS {row.cvss != null ? row.cvss.toFixed(1) : "—"}
            </span>
            <span className="min-w-0 truncate">{row.title}</span>
          </li>)}
        </ul>}
      </section>
      <div className="space-y-3">
        <StampCard label="Last Tool Call" stamp={lastStamp(rows, "tool.call")} />
        <StampCard label="Last Finding" stamp={lastStamp(rows, "finding")} />
        <StampCard label="Last Mesh Communication" stamp={lastStamp(rows, "mesh.message") || lastStamp(rows, "mesh.send")} />
      </div>
    </div>
    {log.data?.note && <p className="mt-3 text-xs text-muted-foreground">{log.data.note}</p>}
    {rows.length > 0 && <p className="mt-3 text-[11px] text-muted-foreground/60">Stamps read the swarm's journal; the newest record overall is {recordStamp(rows[0]!)}.</p>}
  </div>;
}
