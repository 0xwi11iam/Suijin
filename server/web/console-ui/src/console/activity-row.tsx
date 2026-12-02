import { type ReactNode } from "react";
import { ChevronRight } from "lucide-react";
import "./activity-row.css";
import { ActivityIcon } from "@/components/ui/activity-chip";
import { Disclosure } from "@/components/ui/disclosure";

/** Rows' open state must survive the dock's remounts (operator 2026-12-01: a tool row
 *  snapped shut the instant it opened, and later: rows that would not hide). Component
 *  state lives and dies with the mount; this map lives with the module, keyed by the
 *  row's stable id. */
const openMemory = new Map<string, boolean>();

/** A single keyboard-accessible disclosure; collapsed contents cannot receive focus. */
export function ActivityRow({ icon, title, status, running = false, failed = false, children, rowKey }: {
  icon: ReactNode;
  title: string;
  status: string;
  running?: boolean;
  failed?: boolean;
  children: ReactNode;
  /** Stable identity (a tool call id) — makes the open state survive remounts. */
  rowKey?: string;
}) {
  return <Disclosure className="console-tool-row" data-running={running || undefined} triggerClassName="console-tool-trigger" contentClassName="console-tool-details" open={rowKey ? openMemory.get(rowKey) : undefined} onOpenChange={rowKey ? (open) => { openMemory.set(rowKey, open); } : undefined} summary={<>
    <ActivityIcon className="console-tool-icon">{icon}</ActivityIcon>
    <span className={`console-tool-title${running ? " console-working-label" : ""}`} title={title}>{title}</span>
    {status && <span className={`console-tool-status${failed ? " console-tool-status-error" : ""}`} role="status" aria-live="polite" aria-atomic="true">{status}</span>}
    <ChevronRight aria-hidden="true" className="console-tool-chevron" />
  </>}>{children}</Disclosure>;
}
