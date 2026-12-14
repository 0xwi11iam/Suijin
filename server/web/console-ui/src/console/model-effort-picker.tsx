/**
 * THE ONE model chip + effort picker (operator 2026-12-13, rule 4): every chat
 * composer carries the same model+effort controls. What a pick DOES belongs to the
 * surface — the hero patches the global runtime, a chat composer patches its session —
 * so the pieces take the pick as a callback and own none of the write path.
 */
import { useEffect, useState } from "react";
import { ChevronDown, TriangleAlert } from "lucide-react";
import { DropdownMenu } from "@/ui/components/dropdown-menu";
import { Tooltip } from "@/ui/components/tooltip";
import { Button } from "@/components/ui/button";
import { ModelIcon } from "./hero/provider-icon";

/** The levels the hero falls back to when models.dev has no list — pickable, and the
 *  backend refuses one the model does not accept, naming what it does accept. */
const MANUAL_EFFORTS = ["low", "medium", "high", "xhigh", "max", "ultracode"] as const;

/** THE ONE effort-list fetch: what effort levels this model accepts. Empty until the
 *  model is known; a failed fetch is the picker's honest manual fallback, not an error. */
export function useEffortLevels(model?: string): string[] {
  const [efforts, setEfforts] = useState<string[]>([]);
  useEffect(() => {
    if (!model) {
      setEfforts([]);
      return;
    }
    let alive = true;
    fetch(`/api/console/model-efforts?model=${encodeURIComponent(model)}`, { headers: { Accept: "application/json" } })
      .then((response) => (response.ok ? response.json() : Promise.reject(new Error(String(response.status)))))
      .then((data: { efforts?: string[] }) => {
        if (alive) setEfforts(data.efforts ?? []);
      })
      .catch(() => {
        if (alive) setEfforts([]);
      });
    return () => {
      alive = false;
    };
  }, [model]);
  return efforts;
}

/** The one effort dropdown: the model's own levels first, the manual ladder when the
 *  catalog has none (the line says so — the operator picks, the backend validates). */
export function EffortPicker({ model, effort, disabled, onPick, triggerClassName }: {
  model?: string;
  effort?: string;
  disabled?: boolean;
  onPick: (level: string) => void;
  triggerClassName?: string;
}) {
  const efforts = useEffortLevels(model);
  const list = efforts.length ? efforts : [...MANUAL_EFFORTS];
  return (
    <DropdownMenu>
      <Tooltip content="Effort">
        <DropdownMenu.Trigger aria-label="Effort" disabled={disabled || !model}>
          <Button type="button" variant="ghost" size="sm" className={triggerClassName ?? "h-8 max-w-32 gap-1.5 px-2 text-[13px] font-[450] text-muted-foreground-1 hover:text-foreground"}>
            <span className="truncate">{effort || "Effort"}</span>
            <ChevronDown className="size-4 shrink-0 text-icon-muted" strokeWidth={1.5} />
          </Button>
        </DropdownMenu.Trigger>
      </Tooltip>
      <DropdownMenu.Content side="bottom" align="start" sideOffset={4} collisionPadding={12} className="w-44">
        {/* onClick, not onSelect (beta/operator 2026-12-13): Kumo's menu item fires clicks;
            onSelect is the DOM text-selection event and never fired (the hero's lesson). */}
        {list.map((level) => (
          <DropdownMenu.Item key={level} onClick={() => onPick(level)}>
            {level === effort ? `${level} ✓` : level}
          </DropdownMenu.Item>
        ))}
        {!efforts.length && (
          <p className="px-2 py-1.5 text-[11px] leading-4 text-muted-foreground">models.dev had no effort list for this model — pick one manually.</p>
        )}
      </DropdownMenu.Content>
    </DropdownMenu>
  );
}

/** The one model chip: the maker's icon, the model label, and the unconfigured warning.
 *  The click belongs to the surface (hero: its settings door; a chat composer: the catalog). */
export function ModelChip({ providerId, model, label, hint, loading, onClick, ariaLabel, chipClassName }: {
  providerId?: string;
  model?: string;
  label: string;
  hint?: string | null;
  loading?: boolean;
  onClick: () => void;
  ariaLabel: string;
  chipClassName?: string;
}) {
  return (
    <button
      type="button"
      data-model-chip=""
      aria-label={ariaLabel}
      className={chipClassName ?? "inline-flex min-w-0 items-center gap-1.5 rounded-[var(--radius-control,8px)] px-2 py-1 text-[13px] text-muted-foreground-1 transition-colors hover:bg-muted hover:text-foreground"}
      onClick={onClick}
    >
      {label && model && <ModelIcon modelId={model} providerId={providerId ?? ""} className="size-4 shrink-0 text-icon-muted" />}
      <span className="truncate">{loading && !label ? "Loading" : label || "Model"}</span>
      {hint && <TriangleAlert aria-hidden="true" strokeWidth={1.5} className="size-3.5 shrink-0 text-warning" />}
    </button>
  );
}
