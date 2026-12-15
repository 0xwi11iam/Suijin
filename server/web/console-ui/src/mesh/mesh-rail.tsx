/**
 * The mesh rail (plan section 5): ~280px, headers `Engagements` then `Swarms`.
 * Target folder -> its threads; swarm folder -> its chat + agent rows (the DM view).
 * NO DEAD ROWS: a row with no thread behind it does not render, and a folder with
 * nothing under it does not either. Unread dot per row; the open row is highlighted.
 */
import { useState, type ReactNode } from "react";
import { ChevronDown, Folder as FolderIcon, MessageSquare, Users, type LucideIcon } from "lucide-react";
import { Disclosure } from "@/components/ui/disclosure";
import { cn } from "@/lib/utils";
import { meshThreadTitle, participantId, type MeshDmAddress, type MeshRail as MeshRailData, type MeshThreadSummary } from "./types";

export interface MeshSelection {
  threadId: string;
  dm?: MeshDmAddress;
  title: string;
}

function UnreadDot({ unread }: { unread?: boolean | number }) {
  const count = typeof unread === "number" ? unread : unread ? 1 : 0;
  if (count <= 0) return null;
  return <span data-mesh-unread="" aria-label={count > 1 ? `${count} unread` : "Unread"} className="ml-auto size-1.5 shrink-0 rounded-full bg-primary" />;
}

function ThreadRow({ thread, active, onOpen }: { thread: MeshThreadSummary; active: boolean; onOpen: () => void }) {
  return <button
    type="button"
    data-mesh-row=""
    data-mesh-thread-id={thread.id}
    aria-current={active || undefined}
    onClick={onOpen}
    className={cn("flex h-7 w-full min-w-0 items-center gap-1.5 rounded-[var(--radius-control)] px-2 text-xs", active ? "bg-[var(--surface-selected)] text-foreground" : "text-muted-foreground hover:bg-[var(--surface-hover)]")}
  >
    <MessageSquare className="size-3.5 shrink-0" aria-hidden="true" />
    <span className="min-w-0 flex-1 truncate text-left">{meshThreadTitle(thread)}</span>
    <UnreadDot unread={thread.unread} />
  </button>;
}

function Folder({ label, icon: Icon, count, children, defaultOpen = true }: { label: string; icon: LucideIcon; count: number; children: ReactNode; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  return <Disclosure open={open} onOpenChange={setOpen} className="mb-0.5" triggerClassName="group flex h-7 w-full items-center gap-1.5 rounded-[var(--radius-control)] px-2 text-xs text-muted-foreground hover:bg-[var(--surface-hover)]" summary={<>
    <Icon className="size-3.5 shrink-0" aria-hidden="true" />
    <span className="min-w-0 flex-1 truncate text-left font-medium text-foreground/80">{label}</span>
    <span className="shrink-0 rounded-full bg-muted px-1.5 py-0.5 font-mono text-[10px] tabular-nums">{count}</span>
    <ChevronDown className="size-3 shrink-0 transition-transform group-aria-expanded:rotate-180" aria-hidden="true" />
  </>}>
    <div className="ml-3 mt-0.5 space-y-0.5 border-l border-border/60 pl-2">{children}</div>
  </Disclosure>;
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return <section aria-label={title} className="space-y-1">
    <h2 className="px-2 pt-2 text-[10px] font-medium uppercase tracking-wider text-muted-foreground/70">{title}</h2>
    {children}
  </section>;
}

export function MeshRail({ rail, loading, error, activeThreadId, activeDmAgent, onOpen, onRetry }: {
  rail?: MeshRailData;
  loading?: boolean;
  error?: Error | null;
  activeThreadId?: string;
  activeDmAgent?: string;
  onOpen: (selection: MeshSelection) => void;
  onRetry?: () => void;
}) {
  if (loading) return <div role="status" aria-label="Loading mesh" className="space-y-2 p-3">{Array.from({ length: 6 }, (_, index) => <div key={index} className="h-7 animate-pulse rounded-[var(--radius-control)] bg-muted/40" />)}</div>;
  if (error) return <div role="alert" className="space-y-2 p-3 text-xs text-destructive"><p>Mesh couldn’t be loaded. {error.message}</p>{onRetry && <button type="button" onClick={onRetry} className="rounded-[var(--radius-control)] border border-border px-2 py-1 text-foreground hover:bg-[var(--surface-hover)]">Try again</button>}</div>;
  const engagements = (rail?.engagements ?? []).filter(folder => folder.threads.length > 0);
  const swarms = (rail?.swarms ?? []).filter(folder => folder.threads.length > 0);
  if (!engagements.length && !swarms.length) return <p className="p-3 text-xs text-muted-foreground">No mesh conversations yet. A chat appears here once a swarm or engagement starts talking.</p>;
  return <nav aria-label="Mesh conversations" className="min-h-0 flex-1 overflow-y-auto px-2 pb-3 [scrollbar-width:thin]">
    <Section title="Engagements">
      {engagements.length ? engagements.map(folder => <Folder key={folder.slug} label={folder.target} icon={FolderIcon} count={folder.threads.length}>
        {folder.threads.map(thread => <ThreadRow key={thread.id} thread={thread} active={!activeDmAgent && activeThreadId === thread.id} onOpen={() => onOpen({ threadId: thread.id, title: meshThreadTitle(thread) })} />)}
      </Folder>) : <p className="px-2 text-[11px] text-muted-foreground/70">Nothing yet.</p>}
    </Section>
    <Section title="Swarms">
      {swarms.length ? swarms.map(folder => {
        const main = folder.threads[0]!;
        const agents = [...new Set(folder.threads.flatMap(thread => (thread.participants ?? []).map(participantId)))].filter(id => id && id !== "operator");
        return <Folder key={folder.swarm_id} label={folder.title?.trim() || folder.swarm_id} icon={Users} count={folder.threads.length}>
          <ThreadRow thread={main} active={!activeDmAgent && activeThreadId === main.id} onOpen={() => onOpen({ threadId: main.id, title: meshThreadTitle(main) })} />
          {agents.map(agent => <button
            key={agent}
            type="button"
            data-mesh-row=""
            data-mesh-dm-agent={agent}
            aria-current={activeDmAgent === agent && activeThreadId === main.id || undefined}
            onClick={() => onOpen({ threadId: main.id, dm: { swarmId: folder.swarm_id, agentId: agent }, title: `${agent} (DM)` })}
            className={cn("flex h-7 w-full min-w-0 items-center gap-1.5 rounded-[var(--radius-control)] px-2 pl-5 text-xs", activeDmAgent === agent ? "bg-[var(--surface-selected)] text-foreground" : "text-muted-foreground hover:bg-[var(--surface-hover)]")}
          >
            <span className="size-1.5 shrink-0 rounded-full bg-muted-foreground/50" aria-hidden="true" />
            <span className="min-w-0 flex-1 truncate text-left">{agent}</span>
          </button>)}
        </Folder>;
      }) : <p className="px-2 text-[11px] text-muted-foreground/70">Nothing yet.</p>}
    </Section>
  </nav>;
}
