import { Component, type ErrorInfo, type ReactNode } from "react";
import { TriangleAlert } from "lucide-react";
import { Button } from "@/components/ui/button";

/* THE RENDER BOUNDARY (operator rule 2026-12-14: "NO FUCKING tool call can crash the UI.
 * If the backend system is still working, and AI is still calling, frontend stays up").
 *
 * One class, used everywhere a server payload becomes pixels: the transcript, each tool
 * row, the composer, the sidebar, each page route. A render throw is caught HERE and
 * becomes an inline, recoverable card — the rest of the app keeps running, the stream
 * keeps arriving, and Retry re-mounts the failed subtree against the latest data.
 *
 * It is a last line, not a fix: render paths still guard their own boundaries. This
 * catches what a guard missed, and says so honestly instead of a blank white page.
 *
 * Give it a `key` that changes with the route or session: a new key remounts the
 * boundary, and a past failure clears with the subtree it belonged to. */

interface RenderBoundaryProps {
  children: ReactNode;
  /** What failed, in the operator's words: "Tool call", "Composer", "Models page". */
  label: string;
  /** Extra classes for the fallback card's wrapper. */
  className?: string;
  /** Compact = one dense line (a tool row inside a transcript); default = a card. */
  compact?: boolean;
  /** Called after the operator retries, e.g. to refresh the data under the subtree. */
  onRetry?: () => void;
}

interface RenderBoundaryState {
  error: Error | null;
  /** Bumped by Retry: a new key remounts the children from scratch. */
  attempt: number;
}

function describe(error: unknown): string {
  if (error instanceof Error) return error.message || error.name;
  if (typeof error === "string") return error;
  try { return JSON.stringify(error) ?? String(error); } catch { return String(error); }
}

/** Dev builds keep the stack one click away; production shows only the honest summary. */
const isDev = (() => { try { return Boolean(import.meta.env?.DEV); } catch { return false; } })();

export class RenderBoundary extends Component<RenderBoundaryProps, RenderBoundaryState> {
  state: RenderBoundaryState = { error: null, attempt: 0 };

  static getDerivedStateFromError(error: unknown): Partial<RenderBoundaryState> {
    return { error: error instanceof Error ? error : new Error(describe(error)) };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // Never a silent catch: the reason is always logged for a bug report, and the card
    // below is what the operator sees.
    console.error(`[render-boundary] ${this.props.label} failed to render:`, error, info.componentStack);
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    const { label, compact, className, onRetry } = this.props;
    const retry = () => {
      this.setState(current => ({ error: null, attempt: current.attempt + 1 }));
      try { onRetry?.(); } catch (cause) { console.error(`[render-boundary] ${label} retry failed:`, cause); }
    };
    const reason = describe(error);
    return <div role="alert" data-render-boundary={label} className={compact
      ? `flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive ${className ?? ""}`
      : `m-3 rounded-[var(--radius-panel)] border border-destructive/30 bg-destructive/5 p-4 text-sm text-destructive ${className ?? ""}`}>
      <span className="inline-flex min-w-0 items-center gap-2 font-medium">
        <TriangleAlert aria-hidden="true" className="size-4 shrink-0" />
        <span className="truncate">{label} couldn’t be shown</span>
      </span>
      {/* The reason, when it says more than the label already did. */}
      {reason && <span className="min-w-0 flex-1 truncate opacity-80" title={reason}>{reason}</span>}
      {isDev && <details className="w-full text-[11px] opacity-70"><summary className="cursor-pointer">Details</summary><pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all">{error.stack ?? reason}</pre></details>}
      <span className="flex shrink-0 items-center gap-1.5">
        <Button type="button" size="xs" variant="outline" onClick={retry}>Retry</Button>
        <Button type="button" size="xs" variant="ghost" onClick={() => window.location.reload()}>Reload</Button>
      </span>
    </div>;
  }
}
