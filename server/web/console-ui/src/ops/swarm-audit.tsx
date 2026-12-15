/**
 * One swarm's audit trail: the hash-chained records, and a verify press that
 * recomputes the chain and reports tamper status honestly (a broken chain is
 * named at its position; a clean one says so).
 */
import { ShieldCheck, ShieldX } from "lucide-react";
import { JsonView } from "@/console/json-view";
import type { SwarmAuditVerify } from "./swarm";
import { ControlButton } from "./swarm-controls";
import { useSwarmAudit, useSwarmVerify } from "./swarm-api";

export function SwarmAudit({ swarmId, pending }: { swarmId: string; pending: boolean }) {
  const audit = useSwarmAudit(swarmId);
  const verify = useSwarmVerify(swarmId);
  const verdict = verify.data as SwarmAuditVerify | undefined;
  const records = audit.data?.records ?? [];
  return <section aria-label="Audit" data-swarm-audit="" className="space-y-2">
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-xs text-muted-foreground">{records.length} record{records.length === 1 ? "" : "s"}</span>
      <ControlButton label="Verify chain" icon={ShieldCheck} pending={pending || verify.isPending} onClick={() => verify.mutate()} />
      {verdict && (verdict.ok
        ? <span data-audit-verdict="ok" className="inline-flex items-center gap-1 text-xs text-emerald-600 dark:text-emerald-300"><ShieldCheck className="size-3.5" aria-hidden="true" />Chain intact ({verdict.records ?? records.length} records)</span>
        : <span data-audit-verdict="broken" role="alert" className="inline-flex items-center gap-1 text-xs text-destructive"><ShieldX className="size-3.5" aria-hidden="true" />Chain broken{typeof verdict.broken_at === "number" ? ` at record ${verdict.broken_at}` : ""}</span>)}
      {verify.error && <span role="alert" className="text-xs text-destructive">{verify.error.message}</span>}
    </div>
    {audit.isPending ? <p role="status" className="text-xs text-muted-foreground">Reading the chain…</p>
      : audit.error ? <p role="alert" className="text-xs text-destructive">{audit.error.message}</p>
      : records.length === 0 ? <p className="text-xs text-muted-foreground">Nothing recorded yet.</p>
      : <ol className="max-h-72 space-y-1 overflow-y-auto pr-1">
        {records.map((record, index) => <li key={record.hash ?? index} data-audit-record={record.action ?? index} className="rounded-[var(--radius-control)] border border-border/60 px-2 py-1 text-[11px]">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-foreground">{record.action ?? "record"}</span>
            <span className="text-muted-foreground">{record.actor ?? ""}</span>
            <span className="ml-auto tabular-nums text-muted-foreground">{record.ts ?? ""}</span>
          </div>
          {record.detail !== undefined && record.detail !== null && <div className="mt-1"><JsonView value={record.detail} maxHeight={120} /></div>}
        </li>)}
      </ol>}
  </section>;
}
