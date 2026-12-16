import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, Monitor } from "lucide-react";
import { DropdownMenu } from "@/ui/components/dropdown-menu";
import { Button } from "@/components/ui/button";
import { useBackendApi } from "@/api";
import type { OpsBoxes } from "@/ops/api";

/**
 * WHERE THE SWARM RUNS (operator 2026-12-16): the hero selector next to Start a /
 * Mode — This Computer | the existing boxes | New box. Picking New box shows a
 * default name and opens the blurred overlay with one big centred typeable input;
 * its Create summons a box through the real backend verb (POST /api/ops/boxes/summon)
 * and reports the route's own answer.
 */

export const DEFAULT_BOX_NAME = "box-001";

const suffix = (n: number) => String(n).padStart(3, "0");

export function BoxSelector({ disabled, onBoxChange }: { disabled?: boolean; onBoxChange?: (box: string) => void }) {
  const { webFetchJson } = useBackendApi();
  const boxes = useQuery({ queryKey: ["ops", "boxes", "hero"], queryFn: ({ signal }) => webFetchJson<OpsBoxes>("/api/ops/boxes", { signal }), refetchInterval: 5000 });
  const [selected, setSelected] = useState("this-computer");
  const [overlay, setOverlay] = useState<string | null>(null);
  const [answer, setAnswer] = useState<{ text: string; failed: boolean } | null>(null);
  const [pending, setPending] = useState(false);
  const sandboxes = boxes.data?.sandboxes ?? [];
  const label = selected === "this-computer" ? "This Computer" : selected === "new" ? DEFAULT_BOX_NAME : selected;

  const choose = (value: string) => {
    if (value === "new") {
      const taken = new Set(sandboxes.map(box => box.name));
      let n = 1;
      while (taken.has(`box-${suffix(n)}`)) n += 1;
      setOverlay(`box-${suffix(n)}`);
      return;
    }
    setSelected(value);
    onBoxChange?.(value);
  };

  const createBox = async () => {
    const name = (overlay ?? "").trim();
    if (!name || pending) return;
    setPending(true);
    setAnswer(null);
    try {
      const result = await webFetchJson<{ ok?: boolean; error?: string; created?: number }>("/api/ops/boxes/summon", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ n: sandboxes.length + 1, engagement: name }),
      });
      if (result.error) { setAnswer({ text: result.error, failed: true }); return; }
      setSelected(name);
      onBoxChange?.(name);
      setOverlay(null);
    } catch (cause) {
      setAnswer({ text: cause instanceof Error ? cause.message : String(cause), failed: true });
    } finally {
      setPending(false);
    }
  };

  return <>
    <div className="flex min-w-0 shrink-0 items-center gap-1">
      <DropdownMenu>
        <DropdownMenu.Trigger aria-label="Where the swarm runs" disabled={disabled}>
          <Button type="button" variant="ghost" size="sm" className="h-8 gap-1.5 px-2 text-[13px] font-[450] text-muted-foreground-1 hover:text-foreground">
            <Monitor aria-hidden="true" className="size-3.5 shrink-0" strokeWidth={1} />
            <span className="max-w-32 truncate">{label}</span>
            <ChevronDown aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground-3" strokeWidth={1.5} />
          </Button>
        </DropdownMenu.Trigger>
        <DropdownMenu.Content side="bottom" align="start" sideOffset={4} collisionPadding={12} className="w-64 font-sans">
          <DropdownMenu.Label>Where the swarm runs</DropdownMenu.Label>
          <DropdownMenu.Item selected={selected === "this-computer"} onClick={() => choose("this-computer")}>This Computer</DropdownMenu.Item>
          {sandboxes.map(box => <DropdownMenu.Item key={box.name} selected={selected === box.name} onClick={() => choose(box.name)}>
            <span className="min-w-0 flex-1 truncate">{box.name}</span>
            <span className="shrink-0 text-xs text-muted-foreground">{box.running ? "running" : box.status}</span>
          </DropdownMenu.Item>)}
          {boxes.data && !sandboxes.length && boxes.data.pool?.size === 0 && <p className="px-2 py-1.5 text-[11px] leading-4 text-muted-foreground">No boxes yet.</p>}
          <DropdownMenu.Item onClick={() => choose("new")}>New box</DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu>
    </div>
    {overlay !== null && <div role="dialog" aria-modal="true" aria-label="New box" data-box-overlay className="fixed inset-0 z-[9998] grid place-items-center bg-background/60 backdrop-blur-md">
      <div className="w-[min(560px,calc(100vw-32px))] rounded-[var(--radius-panel)] border border-border bg-card p-6 shadow-2xl">
        <h2 className="text-sm font-medium text-muted-foreground">Name the box</h2>
        <input
          autoFocus
          aria-label="Box name"
          className="mt-3 h-14 w-full rounded-[var(--radius-control)] border border-[var(--field-border)] bg-[var(--field-surface)] px-4 text-center text-2xl font-semibold tracking-[-0.01em] text-foreground outline-none focus:border-primary"
          value={overlay}
          spellCheck={false}
          onChange={event => setOverlay(event.target.value)}
          onKeyDown={event => {
            if (event.key === "Enter") { event.preventDefault(); void createBox(); }
            if (event.key === "Escape") setOverlay(null);
          }}
        />
        {answer && <p role="alert" className={`mt-2 text-xs ${answer.failed ? "text-destructive" : "text-muted-foreground"}`}>{answer.text}</p>}
        <div className="mt-4 flex justify-end gap-2">
          <Button type="button" variant="outline" size="sm" onClick={() => setOverlay(null)}>Cancel</Button>
          <Button type="button" size="sm" disabled={pending || !overlay.trim()} onClick={() => void createBox()}>{pending ? "Creating…" : "Create"}</Button>
        </div>
      </div>
    </div>}
  </>;
}
