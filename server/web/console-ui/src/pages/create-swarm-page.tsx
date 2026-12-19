import { useEffect, useState } from "react";
import { useBackendApi } from "@/api";
import { EMPTY_SWARM, type CreateSwarmState } from "@/console/create-swarm/create-swarm-model";
import { CreateSwarmForm } from "@/console/create-swarm/create-swarm-form";
import { TypewriterPreview } from "@/console/create-swarm/typewriter-preview";

/**
 * /swarm/new — THE CREATE SWARM FLOW (operator 2026-12-16): fullscreen, one page.
 * LEFT the form, RIGHT the live typewritten preview of the sidebar the swarm will
 * become, with the host's real RAM / Disk / CPU under it. The mockup
 * (~/Desktop/suijin-create-swarm-mockup.html) is the pixel contract; at phone width
 * the panes stack (the mockup's own 860px breakpoint).
 */

interface HostStats { ramPercent?: number; cpuPercent?: number; diskPercent?: number; diskMbs?: number }

/** The stats block: real psutil numbers from /api/ops/host-stats, polled while the
 *  page is open. A value the host cannot read is simply absent. */
function HostStatsBlock() {
  const { webFetchJson } = useBackendApi();
  const [stats, setStats] = useState<HostStats>({});
  useEffect(() => {
    let alive = true;
    const read = () => webFetchJson<HostStats>("/api/ops/host-stats").then(next => { if (alive) setStats(next); }).catch(() => {});
    void read();
    const timer = window.setInterval(read, 2000);
    return () => { alive = false; window.clearInterval(timer); };
  }, [webFetchJson]);
  const disk = stats.diskMbs !== undefined ? `${stats.diskMbs} MB/s` : "";
  const rows: [string, string][] = [
    ["RAM", stats.ramPercent !== undefined ? `${Math.round(stats.ramPercent)}%` : "—"],
    ["Disk", disk || "—"],
    ["CPU", stats.cpuPercent !== undefined ? `${Math.round(stats.cpuPercent)}%` : "—"],
  ];
  return <dl aria-label="Host resources" className="grid grid-cols-[64px_1fr] gap-y-2.5 border-t border-border pt-[18px] text-base">
    {rows.map(([label, value]) => <div key={label} className="contents">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="text-right tabular-nums text-muted-foreground/90" data-stat={label.toLowerCase()}>{value}</dd>
    </div>)}
  </dl>;
}

export function CreateSwarmPage() {
  const [state, setState] = useState<CreateSwarmState>(EMPTY_SWARM);
  const { webFetchJson } = useBackendApi();
  // Target homing reads the folders the operator actually has (the sidebar's own grouping).
  const [knownTargets, setKnownTargets] = useState<string[]>([]);
  // The location picker reads the boxes the operator actually has (the registry).
  const [knownBoxes, setKnownBoxes] = useState<string[]>([]);
  // A failed read must not look like "you have no boxes/targets": name it.
  const [pickListError, setPickListError] = useState("");
  useEffect(() => {
    let alive = true;
    webFetchJson<{ boxes?: Array<{ id?: string; name?: string; state?: string }> }>("/api/ops/boxes/registry")
      .then(data => {
        if (!alive) return;
        setKnownBoxes((data.boxes ?? [])
          .filter(box => (box.state ?? "") !== "archived")
          .map(box => String(box.name || box.id || "")).filter(Boolean));
      })
      .catch((cause: unknown) => { if (alive) setPickListError(`Could not load your boxes: ${cause instanceof Error ? cause.message : String(cause)}`); });
    return () => { alive = false; };
  }, [webFetchJson]);
  useEffect(() => {
    let alive = true;
    webFetchJson<{ sessions?: Array<{ targetLabel?: string; target?: string }> }>("/api/console/sessions")
      .then(data => {
        if (!alive) return;
        const labels = new Set<string>();
        for (const session of data.sessions ?? []) {
          const label = String(session.targetLabel || session.target || "").trim();
          if (label) labels.add(label);
        }
        setKnownTargets([...labels]);
      })
      .catch((cause: unknown) => { if (alive) setPickListError(`Could not load your targets: ${cause instanceof Error ? cause.message : String(cause)}`); });
    return () => { alive = false; };
  }, [webFetchJson]);
  const update = (fn: (previous: CreateSwarmState) => CreateSwarmState) => setState(fn);
  // The one column at phone width is plain block flow (the template's own 860px
  // breakpoint); the two-pane grid only starts where both minimums fit.
  return <main aria-label="Create Swarm" className="min-h-0 flex-1 overflow-y-auto bg-background min-[861px]:grid min-[861px]:h-full min-[861px]:grid-cols-[minmax(440px,1fr)_minmax(340px,0.85fr)] min-[861px]:overflow-hidden">
    <section aria-label="Swarm form" className="flex min-h-0 min-w-0 flex-col px-5 py-7 min-[861px]:px-14 min-[861px]:pb-7 min-[861px]:pt-10">
      {pickListError && <p role="alert" className="mb-4 rounded-[var(--radius-menu,12px)] bg-destructive/10 px-4 py-3 text-sm text-destructive">{pickListError}</p>}
      <CreateSwarmForm state={state} setState={update} knownTargets={knownTargets} knownBoxes={knownBoxes} />
    </section>
    <aside aria-label="Preview" className="flex min-h-0 min-w-0 flex-col gap-[18px] border-t border-border bg-card px-5 py-7 min-[861px]:border-l min-[861px]:border-t-0 min-[861px]:px-10 min-[861px]:pb-[30px] min-[861px]:pt-10">
      <TypewriterPreview state={state} />
      <HostStatsBlock />
    </aside>
  </main>;
}
