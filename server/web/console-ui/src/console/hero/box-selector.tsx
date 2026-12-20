import { useEffect, useRef, useState } from "react";
import { usePersistentState } from "@/lib/use-persistent-state";
import { useQuery } from "@tanstack/react-query";
import { Box, ChevronDown, Monitor } from "lucide-react";
import { DropdownMenu } from "@/ui/components/dropdown-menu";
import { Button } from "@/components/ui/button";
import { LoadingDots } from "@/console/loading-state";
import { useBackendApi } from "@/api";
import type { OpsBoxes } from "@/ops/api";
import { BOX_POLL_INTERVAL_MS, nextBoxState, pollErrorState, type BoxStartState } from "../box-starting-model";

/**
 * WHERE THE SWARM RUNS (operator 2026-12-16): the hero selector next to Start a /
 * Mode — This Computer | the existing boxes | New box. Picking New box shows a
 * default name and opens the blurred overlay with one big centred typeable input;
 * its Create summons a box through the real backend verb (POST /api/ops/boxes/summon)
 * and reports the route's own answer.
 */

export const DEFAULT_BOX_NAME = "box-001";

const suffix = (n: number) => String(n).padStart(3, "0");

/** The picked location, shared with the hero submit: "this-computer" or a box name. */
export const HERO_BOX_KEY = "suijin-hero-box";

export function BoxSelector({ disabled, onBoxChange, kind = "engagement" }: { disabled?: boolean; onBoxChange?: (box: string) => void; kind?: "chat" | "engagement" }) {
  const { webFetchJson } = useBackendApi();
  const boxes = useQuery({ queryKey: ["ops", "boxes", "hero"], queryFn: ({ signal }) => webFetchJson<OpsBoxes>("/api/ops/boxes", { signal }), refetchInterval: 5000 });
  // TWO MEMORIES (operator 2026-12-20, the bare-minimum spec): an ENGAGEMENT
  // remembers its box across visits (persisted); a CHAT swaps to This Computer
  // automatically when the kind flips - its pick is for this visit only, so the
  // engagement's memory is never overwritten by a chat.
  const [selected, setSelected] = usePersistentState<string>(HERO_BOX_KEY, "this-computer");
  const [chatPick, setChatPick] = useState<string>("this-computer");
  const effective = kind === "chat" ? chatPick : selected;
  const [overlay, setOverlay] = useState<string | null>(null);
  const [answer, setAnswer] = useState<{ text: string; failed: boolean } | null>(null);
  const [pending, setPending] = useState(false);
  /** The Starting Box screen's state: set once a summon is accepted, cleared when running. */
  const [starting, setStarting] = useState<BoxStartState | null>(null);
  const [startAttempt, setStartAttempt] = useState(0);
  const sandboxes = boxes.data?.sandboxes ?? [];
  const label = effective === "this-computer" ? "This Computer" : effective === "new" ? DEFAULT_BOX_NAME : effective;

  const choose = (value: string) => {
    const pick = (box: string) => { if (kind === "chat") setChatPick(box); else setSelected(box); };
    if (value === "new") {
      const taken = new Set(sandboxes.map(box => box.name));
      let n = 1;
      while (taken.has(`box-${suffix(n)}`)) n += 1;
      setOverlay(`box-${suffix(n)}`);
      return;
    }
    const box = sandboxes.find(item => item.name === value);
    if (box && !box.running) {
      // A SLEEPING BOX WAKES ON FIRST USE (operator 2026-12-16): boxes sleep when
      // idle, so acting on one starts it - the Starting screen shows until it
      // really runs (the same screen a fresh box gets, never a fake progress).
      pick(value);
      setStarting({ phase: "starting", name: value, polls: 0 });
      setStartAttempt(attempt => attempt + 1);
      void webFetchJson(`/api/ops/boxes/sandboxes/${encodeURIComponent(value)}/start`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" })
        .catch(() => { /* the poll reports the real state, including a failure */ });
      return;
    }
    pick(value);
    onBoxChange?.(value);
  };

  const createBox = async () => {
    const name = (overlay ?? "").trim();
    if (!name || pending) return;
    setPending(true);
    setAnswer(null);
    try {
      const result = await webFetchJson<{ ok?: boolean; error?: string; created?: number; ready?: boolean }>("/api/ops/boxes/summon", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ n: sandboxes.length + 1, engagement: name }),
      });
      if (result.error) { setAnswer({ text: result.error, failed: true }); return; }
      // THE BOX IS THE NAME THE OPERATOR TYPED (operator 2026-12-18: "in the location it
      // shows whatever I said... selected for the box"). The registry row is created under
      // that label by the summon; the selector shows it as selected from now on.
      if (kind === "chat") setChatPick(name); else setSelected(name);
      onBoxChange?.(name);
      // A SUMMON THAT SAYS READY IS READY (operator 2026-12-18: no Starting forever): the
      // route starts the boxes and answers ready - the screen only waits when it is not.
      setOverlay(null);
      if (result.ready) { setAnswer(null); return; }
      // THE STARTING BOX SCREEN (operator 2026-12-16): the summon is accepted but still
      // starting → a fullscreen spinner with the box's name, then the normal UI once it runs.
      setStarting({ phase: "starting", name, polls: 0 });
      setStartAttempt(attempt => attempt + 1);
    } catch (cause) {
      setAnswer({ text: cause instanceof Error ? cause.message : String(cause), failed: true });
    } finally {
      setPending(false);
    }
  };

  // THE BOUNDED WAIT (no fake progress): the box route is polled every 2s; running ends
  // the wait, the poll limit or a fetch error ends it with the exact reason + a retry.
  // The summon fills the WARM POOL and the backend names the box itself, so the poll
  // reads pool members AND sandboxes (the real names), never a name we guessed.
  useEffect(() => {
    if (starting?.phase !== "starting") return;
    let alive = true;
    const timer = window.setTimeout(() => {
      webFetchJson<OpsBoxes>("/api/ops/boxes")
        .then(next => {
          if (!alive) return;
          const boxes = [...(next.pool?.members ?? []), ...(next.sandboxes ?? [])];
          const box = boxes.find(item => item.name === starting.name) ?? boxes[0];
          // the operator's name stays the label; the container name is internal
          setStarting(current => (current ? nextBoxState(current, box ? { found: true, running: Boolean(box.running), name: current.name } : { found: false }) : current));
        })
        .catch((cause: unknown) => {
          if (!alive) return;
          setStarting(current => (current ? pollErrorState(current, cause instanceof Error ? cause.message : String(cause)) : current));
        });
    }, BOX_POLL_INTERVAL_MS);
    return () => { alive = false; window.clearTimeout(timer); };
  }, [starting, startAttempt, webFetchJson]);
  useEffect(() => {
    if (starting?.phase !== "running") return;
    // NEVER WEAKEN THE CHOICE (operator 2026-12-18): the poll may resolve to a container's
    // own name, but the operator's typed name was already selected at create - only fall
    // back to the polled name when nothing was chosen yet (kind-aware: a chat's pick
    // must never leak into the engagement's memory).
    if (kind === "chat") setChatPick(current => (current && current !== "this-computer" ? current : starting.name));
    else setSelected(current => (current && current !== "this-computer" ? current : starting.name));
    const done = window.setTimeout(() => setStarting(null), 600);
    return () => window.clearTimeout(done);
  }, [starting]);

  // TELL THE SUBMIT WHERE THE SWARM RUNS, ALWAYS (operator 2026-12-18): a box picked in an
  // earlier visit (persisted) must ride the next engagement too, not only a fresh click.
  const reportBox = useRef(onBoxChange);
  reportBox.current = onBoxChange;
  useEffect(() => { reportBox.current?.(effective === "new" ? DEFAULT_BOX_NAME : effective); }, [effective]);

  // A REMEMBERED BOX THAT NO LONGER EXISTS COMES BACK AS A ROW (operator 2026-12-19, live:
  // the location showed box-001 while the dropdown - the registry - did not list it and the
  // sidebar had no folder). The pick is permanent; the registry row is what every surface
  // reads, so a missing row is re-created once the list is known (never while it loads).
  const ensured = useRef("");
  useEffect(() => {
    if (effective === "this-computer" || effective === "new" || !boxes.data) return;
    if (ensured.current === effective) return;
    if (sandboxes.some(box => box.name === effective)) { ensured.current = effective; return; }
    ensured.current = effective;
    void webFetchJson("/api/ops/boxes/summon", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ n: 0, engagement: effective }),
    }).then(() => boxes.refetch()).catch(() => { /* the next render retries */ });
  }, [effective, boxes.data, sandboxes]);

  return <>
    <div className="flex min-w-0 shrink-0 items-center gap-1">
      <DropdownMenu>
        <DropdownMenu.Trigger aria-label="Where the swarm runs" disabled={disabled}>
          <Button type="button" variant="ghost" size="sm" className="h-8 gap-1.5 px-2 text-[13px] font-[450] text-muted-foreground-1 hover:text-foreground">
            {effective === "this-computer"
              ? <Monitor aria-hidden="true" className="size-3.5 shrink-0" strokeWidth={1} />
              : <Box aria-hidden="true" className="size-3.5 shrink-0" strokeWidth={1} />}
            <span className="max-w-32 truncate">{label}</span>
            <ChevronDown aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground-3" strokeWidth={1.5} />
          </Button>
        </DropdownMenu.Trigger>
        <DropdownMenu.Content side="bottom" align="start" sideOffset={4} collisionPadding={12} className="w-64 font-sans">
          <DropdownMenu.Label>Where the swarm runs</DropdownMenu.Label>
          <DropdownMenu.Item selected={effective === "this-computer"} onClick={() => choose("this-computer")}>This Computer</DropdownMenu.Item>
          {sandboxes.map(box => <DropdownMenu.Item key={box.name} selected={effective === box.name} onClick={() => choose(box.name)}>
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
        <h2 className="text-sm font-medium text-muted-foreground">New box</h2>
        {/* The engagement label rides the summon; the BOX name is the backend's own
            (suijin-sbx-…), which the Starting screen then shows as it appears. */}
        <input
          autoFocus
          aria-label="Box label"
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
    {starting && <div role="status" aria-live="polite" aria-label="Starting box" data-box-starting className="fixed inset-0 z-[9999] grid place-items-center bg-background">
      <div className="flex flex-col items-center gap-4 text-center">
        {starting.phase === "failed"
          ? <>
            <p className="text-lg font-medium">The box did not start</p>
            <p role="alert" className="max-w-96 text-sm text-destructive">{starting.reason}</p>
            <div className="flex gap-2">
              <Button type="button" variant="outline" size="sm" onClick={() => setStarting(null)}>Close</Button>
              <Button type="button" size="sm" onClick={() => { setStarting({ phase: "starting", name: starting.name, polls: 0 }); setStartAttempt(attempt => attempt + 1); }}>Retry</Button>
            </div>
          </>
          : <>
            <LoadingDots />
            <p className="text-lg font-medium">Starting Box</p>
            <p className="font-mono text-sm text-muted-foreground">{starting.name}</p>
          </>}
      </div>
    </div>}
  </>;
}
