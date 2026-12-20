import { useEffect, useRef, useState } from "react";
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
 *
 * IMPARITY INVARIANT (operator 2026-12-20): what the chip shows is ALWAYS a member
 * of this dropdown's own option list. The chip derives from the same query the
 * dropdown renders — never from localStorage, never from a parallel memory. An
 * ENGAGEMENT remembers its box through REAL data: the last engagement session that
 * carries a box stamp (the sessions list the app already fetches). A CHAT is This
 * Computer unless the operator picks one in this visit. A pick that stops existing
 * simply stops showing — reality first.
 */

export const DEFAULT_BOX_NAME = "box-001";

const suffix = (n: number) => String(n).padStart(3, "0");

export function BoxSelector({ disabled, onBoxChange, kind = "engagement" }: { disabled?: boolean; onBoxChange?: (box: string) => void; kind?: "chat" | "engagement" }) {
  const { webFetchJson } = useBackendApi();
  const boxes = useQuery({ queryKey: ["ops", "boxes", "hero"], queryFn: ({ signal }) => webFetchJson<OpsBoxes>("/api/ops/boxes", { signal }), refetchInterval: 5000 });
  // THE MEMORY IS REAL DATA: the most recent engagement session stamped with a box.
  // Same query key the sidebar/workspace uses - one shared cache, no extra fetch.
  const sessions = useQuery({
    queryKey: ["console-sessions"],
    queryFn: ({ signal }) => webFetchJson<{ sessions?: Array<{ id: string; kind?: string; box?: string; updatedAt?: string; createdAt?: string }> }>("/api/console/sessions", { signal }),
    staleTime: 15_000,
  });
  const [chosen, setChosen] = useState<string | null>(null);
  const [overlay, setOverlay] = useState<string | null>(null);
  const [answer, setAnswer] = useState<{ text: string; failed: boolean } | null>(null);
  const [pending, setPending] = useState(false);
  /** The Starting Box screen's state: set once a summon is accepted, cleared when running. */
  const [starting, setStarting] = useState<BoxStartState | null>(null);
  const [startAttempt, setStartAttempt] = useState(0);
  const sandboxes = boxes.data?.sandboxes ?? [];
  const exists = (name: string) => sandboxes.some(box => box.name === name);

  // THE LAST BOXED ENGAGEMENT, from the sessions themselves (most recent stamp wins).
  const lastBoxed = (() => {
    const rows = [...(sessions.data?.sessions ?? [])]
      .filter(row => String(row.box || "").trim())
      .sort((a, b) => Date.parse(b.updatedAt || b.createdAt || "") - Date.parse(a.updatedAt || a.createdAt || ""));
    return rows[0]?.box?.trim() || "";
  })();

  // THE DERIVED VALUE - the only place a box name may come from: this visit's pick
  // (while it still exists), else the engagement's remembered box (while it exists),
  // else This Computer. A CHAT is This Computer unless picked in this visit.
  const effective = (() => {
    if (chosen && chosen !== "this-computer" && exists(chosen)) return chosen;
    if (chosen === "this-computer") return "this-computer";
    if (kind === "engagement" && lastBoxed && exists(lastBoxed)) return lastBoxed;
    return "this-computer";
  })();

  // THE KIND FLIP RESETS THIS VISIT'S PICK (the spec: switching to Chat swaps to
  // This Computer; an engagement falls back to its remembered box).
  const lastKind = useRef(kind);
  useEffect(() => {
    if (lastKind.current !== kind) { lastKind.current = kind; setChosen(null); }
  }, [kind]);

  const label = effective === "this-computer" ? "This Computer" : effective;

  const choose = (value: string) => {
    if (value === "new") {
      const taken = new Set(sandboxes.map(box => box.name));
      let n = 1;
      while (taken.has(`box-${suffix(n)}`)) n += 1;
      setOverlay(`box-${suffix(n)}`);
      return;
    }
    setChosen(value);
    const box = sandboxes.find(item => item.name === value);
    if (box && !box.running) {
      // A SLEEPING BOX WAKES ON FIRST USE (operator 2026-12-16): boxes sleep when
      // idle, so acting on one starts it - the Starting screen shows until it
      // really runs (the same screen a fresh box gets, never a fake progress).
      setStarting({ phase: "starting", name: value, polls: 0 });
      setStartAttempt(attempt => attempt + 1);
      void webFetchJson(`/api/ops/boxes/sandboxes/${encodeURIComponent(value)}/start`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" })
        .catch(() => { /* the poll reports the real state, including a failure */ });
    }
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
      // shows whatever I said... selected for the box"). The summon registers it in the
      // registry; the box query refetches and the chip shows it BECAUSE IT EXISTS.
      setChosen(name);
      void boxes.refetch();
      // A SUMMON THAT SAYS READY IS READY (operator 2026-12-18: no Starting forever): the
      // route starts the boxes and answers ready - the screen only waits when it is not.
      setOverlay(null);
      if (result.ready) { setAnswer(null); return; }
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
  useEffect(() => {
    if (starting?.phase !== "starting") return;
    let alive = true;
    const timer = window.setTimeout(() => {
      webFetchJson<OpsBoxes>("/api/ops/boxes")
        .then(next => {
          if (!alive) return;
          const list = [...(next.pool?.members ?? []), ...(next.sandboxes ?? [])];
          const box = list.find(item => item.name === starting.name) ?? list[0];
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
    void boxes.refetch(); // the chip shows the box BECAUSE IT NOW EXISTS in the list
    const done = window.setTimeout(() => setStarting(null), 600);
    return () => window.clearTimeout(done);
  }, [starting]);

  // TELL THE SUBMIT WHERE THE SWARM RUNS, ALWAYS: the derived value rides every change.
  const reportBox = useRef(onBoxChange);
  reportBox.current = onBoxChange;
  useEffect(() => { reportBox.current?.(effective); }, [effective]);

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
