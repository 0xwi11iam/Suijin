import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";

/**
 * ICON RIGHT-CLICK MENUS (operator 2026-12-16): one small menu used by the sidebar's
 * box / swarm / leader / agent rows. Every entry carries an icon; an entry whose backend
 * verb does not exist renders DISABLED WITH THE REASON (never a fake action), and a
 * destructive verb asks first.
 */

export interface MenuEntry {
  label: string;
  icon: ReactNode;
  /** Absent = the backend has no route for it: disabled, with `reason` shown as the title. */
  onSelect?: () => void;
  reason?: string;
  danger?: boolean;
  /** A confirm question shown before running (real deletion verbs). */
  confirm?: string;
}

export function IconContextMenu({ entries, children, ariaLabel }: { entries: MenuEntry[]; children: ReactNode; ariaLabel: string }) {
  const [at, setAt] = useState<{ x: number; y: number } | null>(null);
  const [asking, setAsking] = useState<MenuEntry | null>(null);
  const menu = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!at) return;
    const close = (event: Event) => { if (menu.current && event.target instanceof Node && menu.current.contains(event.target)) return; setAt(null); };
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape") setAt(null); };
    window.addEventListener("pointerdown", close);
    window.addEventListener("keydown", escape);
    return () => { window.removeEventListener("pointerdown", close); window.removeEventListener("keydown", escape); };
  }, [at]);

  const pick = (entry: MenuEntry) => {
    if (!entry.onSelect) return;
    setAt(null);
    if (entry.confirm) setAsking(entry);
    else entry.onSelect();
  };

  return <>
    <span onContextMenu={event => { event.preventDefault(); setAt({ x: event.clientX, y: event.clientY }); }} className="contents">{children}</span>
    {at && createPortal(
      <div ref={menu} role="menu" aria-label={ariaLabel} data-context-menu style={{ left: Math.min(at.x, window.innerWidth - 220), top: Math.min(at.y, window.innerHeight - entries.length * 34 - 16) }} className="fixed z-[9997] w-52 overflow-hidden rounded-[10px] border border-border bg-popover py-1 text-[13px] shadow-xl">
        {/* an entry with neither an action nor a reason is dead: it never renders
            (operator 2026-12-17: don't show what does not apply) */}
        {entries.filter(entry => entry.onSelect || entry.reason).map(entry => (
          <button
            key={entry.label}
            type="button"
            role="menuitem"
            disabled={!entry.onSelect}
            title={entry.onSelect ? undefined : entry.reason}
            onClick={() => pick(entry)}
            className={`flex w-full items-center gap-2 px-3 py-1.5 text-left hover:bg-muted/60 disabled:cursor-not-allowed disabled:opacity-40 ${entry.danger ? "text-destructive" : "text-foreground"}`}
          >
            <span aria-hidden="true" className="flex size-4 shrink-0 items-center justify-center">{entry.icon}</span>
            <span className="min-w-0 flex-1 truncate">{entry.label}</span>
            {!entry.onSelect && <span className="shrink-0 text-[10px] text-muted-foreground/70">unavailable</span>}
          </button>
        ))}
      </div>,
      document.body,
    )}
    {asking && createPortal(
      <div role="dialog" aria-modal="true" aria-label={asking.confirm} className="fixed inset-0 z-[9998] grid place-items-center bg-background/60 backdrop-blur-sm">
        <div className="w-[min(380px,calc(100vw-32px))] rounded-[var(--radius-panel)] border border-border bg-card p-5 shadow-2xl">
          <p className="text-sm">{asking.confirm}</p>
          <div className="mt-4 flex justify-end gap-2">
            <button type="button" className="rounded-[var(--radius-control)] border border-border px-3 py-1.5 text-sm" onClick={() => setAsking(null)}>Cancel</button>
            <button type="button" className={`rounded-[var(--radius-control)] px-3 py-1.5 text-sm text-white ${asking.danger ? "bg-destructive" : "bg-primary text-primary-foreground"}`} onClick={() => { const entry = asking; setAsking(null); entry.onSelect?.(); }}>{asking.label}</button>
          </div>
        </div>
      </div>,
      document.body,
    )}
  </>;
}
