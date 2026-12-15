/**
 * The shared swarm control pieces: a button that disables while its press is in
 * flight, the mission prompt, and the confirm-then-act dialog for destructive
 * verbs. Every control here calls a real route (paths from ops/swarm.ts) and
 * says what came back on the page's flash line.
 */
import { useEffect, useState, type ReactNode } from "react";
import { Loader2, type LucideIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

/** A control that cannot fire twice: disabled while pending, disabled when the caller says so. */
export function ControlButton({ label, icon: Icon, onClick, pending, disabled, reason, variant = "outline", size = "sm", className, busyLabel }: {
  label: string;
  icon?: LucideIcon;
  onClick: () => void;
  pending?: boolean;
  disabled?: boolean;
  /** Why it is disabled — the button's title, so a dead control explains itself. */
  reason?: string;
  variant?: "default" | "outline" | "secondary" | "ghost" | "accent" | "success" | "warning" | "danger" | "destructive" | "link" | "row";
  size?: "default" | "sm" | "xs" | "lg" | "icon" | "icon-xs" | "icon-sm" | "icon-lg";
  className?: string;
  busyLabel?: string;
}) {
  return <Button type="button" variant={variant} size={size} className={className} onClick={onClick} disabled={pending || disabled} title={disabled ? reason : undefined} aria-busy={pending || undefined}>
    {pending ? <Loader2 aria-hidden="true" className="animate-spin motion-reduce:animate-none" /> : Icon ? <Icon aria-hidden="true" /> : null}
    {pending ? busyLabel ?? `${label}…` : label}
  </Button>;
}

/** A short text prompt inside a dialog (mission, steer, rename share it). */
export function PromptDialog({ open, onOpenChange, title, description, placeholder, confirmLabel, onSubmit, pending, multiline, initial = "", children }: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  placeholder?: string;
  confirmLabel: string;
  onSubmit: (value: string) => void | Promise<unknown>;
  pending?: boolean;
  multiline?: boolean;
  initial?: string;
  /** Extra fields the prompt carries beside its text (counts, choices). */
  children?: ReactNode;
}) {
  const [value, setValue] = useState(initial);
  useEffect(() => { if (open) setValue(initial); }, [open, initial]);
  const ready = value.trim().length > 0;
  const submit = () => { if (ready && !pending) void onSubmit(value.trim()); };
  return <Dialog open={open} onOpenChange={openChange => { if (!pending) onOpenChange(openChange); }}>
    <DialogContent className="max-w-md">
      <DialogHeader><DialogTitle>{title}</DialogTitle>{description && <DialogDescription>{description}</DialogDescription>}</DialogHeader>
      {multiline
        ? <Textarea aria-label={placeholder ?? title} value={value} placeholder={placeholder} onChange={event => setValue(event.target.value)} rows={3} autoFocus />
        : <Input aria-label={placeholder ?? title} value={value} placeholder={placeholder} onChange={event => setValue(event.target.value)} onKeyDown={event => { if (event.key === "Enter") submit(); }} autoFocus />}
      {children}
      <DialogFooter>
        <Button type="button" variant="ghost" size="sm" onClick={() => onOpenChange(false)} disabled={pending}>Cancel</Button>
        <Button type="button" size="sm" onClick={submit} disabled={!ready || pending} aria-busy={pending || undefined}>{pending ? <Loader2 aria-hidden="true" className="animate-spin motion-reduce:animate-none" /> : null}{confirmLabel}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}

/** A destructive verb asks first; the confirm button carries the press's pending state. */
export function ConfirmAction({ open, onOpenChange, title, description, confirmLabel, onConfirm, pending, tone = "danger" }: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: string;
  confirmLabel: string;
  onConfirm: () => void | Promise<unknown>;
  pending?: boolean;
  tone?: "danger" | "warning";
}) {
  return <Dialog open={open} onOpenChange={openChange => { if (!pending) onOpenChange(openChange); }}>
    <DialogContent className="max-w-md">
      <DialogHeader><DialogTitle>{title}</DialogTitle><DialogDescription>{description}</DialogDescription></DialogHeader>
      <DialogFooter>
        <Button type="button" variant="ghost" size="sm" onClick={() => onOpenChange(false)} disabled={pending}>Cancel</Button>
        <Button type="button" size="sm" variant={tone === "danger" ? "destructive" : "warning"} onClick={() => void onConfirm()} disabled={pending} aria-busy={pending || undefined}>{pending ? <Loader2 aria-hidden="true" className="animate-spin motion-reduce:animate-none" /> : null}{confirmLabel}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}

/** A tiny status pill for a swarm or agent state. */
export function SwarmState({ state, className }: { state: string; className?: string }) {
  const tone = state === "running" || state === "active" ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-600 dark:text-emerald-300"
    : state === "paused" ? "border-amber-500/30 bg-amber-500/10 text-amber-600 dark:text-amber-300"
    : state === "stopped" || state === "done" ? "border-border bg-muted text-muted-foreground"
    : "border-sky-500/30 bg-sky-500/10 text-sky-600 dark:text-sky-300";
  return <span data-swarm-state={state} className={cn("inline-flex h-5 shrink-0 items-center rounded-full border px-2 text-[10px] font-medium", tone, className)}>{state || "unknown"}</span>;
}

/** A number with its label, for the fleet strip. */
export function Count({ label, value, hint }: { label: string; value: string | number; hint?: string }) {
  return <div data-swarm-count="" className="min-w-0 rounded-[var(--radius-control)] border border-border/60 bg-card px-3 py-2">
    <div className="truncate text-[11px] text-muted-foreground">{label}</div>
    <div className="truncate text-lg font-medium tabular-nums text-foreground">{value}</div>
    {hint && <div className="truncate text-[11px] text-muted-foreground">{hint}</div>}
  </div>;
}
