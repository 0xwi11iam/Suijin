import { useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ChevronDown, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { Tooltip } from "@/components/ui/tooltip";
import { useBackendApi } from "@/api";
import { useModelCatalog } from "@/console/use-model-catalog";
import { ModelCatalog, type CatalogModel } from "@/console/hero/model-picker";
import { stripProvider } from "@/console/model-source";
import { addLane, DEFAULT_SWARM_NAME, defineBody, formComplete, homeTarget, MAX_BOXED, MAX_HOST, removeLane, stepCount, TIME_LIMITS, type CreateSwarmState } from "./create-swarm-model";

/**
 * THE FORM PANE (operator 2026-12-16, mockup as the pixel contract): every dropdown is
 * fed from what the user actually has (models from the configured providers, targets
 * from the session folders); the target is a plain text box that homes to an existing
 * target's canonical name; lanes are lanes of attack added with + and removed per row.
 * Sentence-case labels only, no explaining copy.
 */

const FIELD = "h-10 w-full rounded-[var(--radius-control,8px)] border border-[var(--field-border,hsl(var(--border)))] bg-[var(--field-surface,hsl(var(--muted)/0.3))] px-3 text-[15px] text-foreground outline-none transition-colors placeholder:text-muted-foreground/50 focus:border-primary";

function Stepper({ label, value, onChange, max }: { label: string; value: number; onChange: (next: number) => void; max: number }) {
  return <div className="flex items-center gap-1.5">
    <button type="button" aria-label={`fewer ${label} agents`} onClick={() => onChange(stepCount(value, -1, max))} className="grid size-8 place-items-center rounded-[var(--radius-control)] border border-border text-lg text-muted-foreground hover:bg-muted hover:text-foreground">−</button>
    <span data-count={label} className="min-w-[26px] text-center text-[17px] font-medium tabular-nums">{value}</span>
    <button type="button" aria-label={`more ${label} agents`} onClick={() => onChange(stepCount(value, 1, max))} className="grid size-8 place-items-center rounded-[var(--radius-control)] border border-border text-lg text-muted-foreground hover:bg-muted hover:text-foreground">+</button>
    <span className="ml-1 text-[15px] text-muted-foreground">{label}</span>
  </div>;
}

function ModelPickerRow({ label, value, onChange, models, pending, error }: { label: string; value: string; onChange: (next: string) => void; models: { id: string; provider: string }[]; pending: boolean; error?: string }) {
  const selected = models.find(model => `${model.provider}:${model.id}` === value);
  return <div className="grid grid-cols-[34px_1fr] items-center gap-2.5">
    <span className="text-[15px] font-medium text-muted-foreground">{label}</span>
    <DropdownMenu>
      <DropdownMenu.Trigger aria-label={`${label} model`} className="w-full">
        <Button type="button" variant="outline" className={`${FIELD} justify-between font-normal`}>
          <span className="truncate">{selected ? `${selected.provider} / ${selected.id}` : pending ? "Loading models" : "Choose a model"}</span>
          <ChevronDown className="size-4 shrink-0 text-muted-foreground" />
        </Button>
      </DropdownMenu.Trigger>
      <DropdownMenu.Content side="bottom" align="start" sideOffset={4} collisionPadding={12} className="console-model-picker ui-menu-surface flex w-[min(400px,calc(100vw-24px))] min-w-0 flex-col overflow-hidden font-sans">
        <ModelCatalog models={models} selected={selected ? { providerId: selected.provider, model: selected.id } : undefined} onSelect={(model: CatalogModel) => onChange(`${model.provider}:${model.id}`)} pending={pending} error={error} emptyMessage="No models available. Connect a provider to get started." />
      </DropdownMenu.Content>
    </DropdownMenu>
  </div>;
}

function TimeLimitPicker({ value, onChange }: { value: string; onChange: (next: string) => void }) {
  const selected = TIME_LIMITS.find(option => option.value === value) ?? TIME_LIMITS[0]!;
  return <DropdownMenu>
    <DropdownMenu.Trigger aria-label="Time limit" className="w-full">
      <Button type="button" variant="outline" className={`${FIELD} justify-between font-normal`}>
        <span>{selected.label}</span>
        <ChevronDown className="size-4 shrink-0 text-muted-foreground" />
      </Button>
    </DropdownMenu.Trigger>
    <DropdownMenu.Content side="bottom" align="start" sideOffset={4} className="w-44">
      {TIME_LIMITS.map(option => <DropdownMenu.Item key={option.value} onClick={() => onChange(option.value)}>{option.value === value ? `${option.label} ✓` : option.label}</DropdownMenu.Item>)}
    </DropdownMenu.Content>
  </DropdownMenu>;
}

export function CreateSwarmForm({ state, setState, knownTargets, knownBoxes }: { state: CreateSwarmState; setState: (update: (previous: CreateSwarmState) => CreateSwarmState) => void; knownTargets: readonly string[]; knownBoxes: readonly string[] }) {
  const { client, webFetchJson } = useBackendApi();
  const navigate = useNavigate();
  const catalog = useModelCatalog({ backendId: client.backendId, webFetchJson });
  const models = useMemo(() => (catalog.data?.models ?? []).map(model => ({ id: model.id, provider: model.provider })), [catalog.data]);
  const [laneDraft, setLaneDraft] = useState("");
  const [submitted, setSubmitted] = useState(false);
  const [starting, setStarting] = useState(false);
  const [launchError, setLaunchError] = useState("");
  const laneInput = useRef<HTMLInputElement>(null);
  const target = homeTarget(state.target, knownTargets);
  const nameError = submitted && !state.name.trim() ? "Give the swarm a name." : "";
  const modelError = submitted && (!state.m1 || !state.m2) ? "Pick M1 and M2." : "";
  const agentError = submitted && state.host + state.boxed === 0 ? "Add at least one agent." : "";

  /**
   * BEGIN LAUNCHES (Leader 2026-12-16): validate first (an incomplete form says what
   * is missing and never calls the backend), then submit the definition with
   * start=true to the proven define endpoint - it boots the coordinator, arms the
   * hunt clock, spawns the agents and creates the leader session. Success goes to
   * the swarm page; a failure keeps the page (and every form value, the state is
   * the parent's) and shows the backend's own sentence - never a silent no-op.
   */
  const begin = async () => {
    setSubmitted(true);
    setLaunchError("");
    if (!formComplete(state)) return;
    setStarting(true);
    try {
      await webFetchJson<{ ok: boolean; swarm: { id: string } }>("/api/ops/swarms", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(defineBody(state, true)),
      });
      navigate("/swarm");
    } catch (error) {
      setLaunchError(error instanceof Error ? error.message : "The swarm did not launch. Try again.");
    } finally {
      setStarting(false);
    }
  };

  const addLaneNow = () => {
    setState(previous => ({ ...previous, lanes: addLane(previous.lanes, laneDraft) }));
    setLaneDraft("");
    laneInput.current?.focus();
  };

  return <div className="flex w-full max-w-[520px] flex-col gap-2.5">
    <h1 className="mb-1 text-[34px] font-semibold tracking-[-0.03em]">Create Swarm</h1>

    <div className="flex flex-col gap-[5px]">
      <label htmlFor="swarm-name" className="text-[15px] font-medium text-muted-foreground">Name the swarm</label>
      <input id="swarm-name" className={FIELD} value={state.name} placeholder={DEFAULT_SWARM_NAME} spellCheck={false} autoComplete="off" onChange={event => setState(previous => ({ ...previous, name: event.target.value }))} />
      {nameError && <p role="alert" className="text-xs text-destructive">{nameError}</p>}
    </div>

    <div className="flex flex-col gap-[5px]">
      <span className="text-[15px] font-medium text-muted-foreground">Agent count</span>
      <div className="flex min-h-10 flex-wrap items-center gap-x-9 gap-y-2">
        <Stepper label="host" value={state.host} max={MAX_HOST} onChange={next => setState(previous => ({ ...previous, host: next }))} />
        <Stepper label="boxed" value={state.boxed} max={MAX_BOXED} onChange={next => setState(previous => ({ ...previous, boxed: next }))} />
      </div>
      {agentError && <p role="alert" className="text-xs text-destructive">{agentError}</p>}
    </div>

    <div className="flex flex-col gap-[5px]">
      <span className="text-[15px] font-medium text-muted-foreground">Model configuration</span>
      <div className="flex flex-col gap-1.5">
        <ModelPickerRow label="M1" value={state.m1} onChange={next => setState(previous => ({ ...previous, m1: next }))} models={models} pending={catalog.isPending} error={catalog.error ? String(catalog.error) : undefined} />
        <ModelPickerRow label="M2" value={state.m2} onChange={next => setState(previous => ({ ...previous, m2: next }))} models={models} pending={catalog.isPending} error={catalog.error ? String(catalog.error) : undefined} />
      </div>
      {modelError && <p role="alert" className="text-xs text-destructive">{modelError}</p>}
    </div>

    <div className="grid grid-cols-[110px_1fr] items-center gap-3">
      <label htmlFor="time-limit" className="text-[15px] font-medium text-muted-foreground">Time limit</label>
      <div id="time-limit"><TimeLimitPicker value={state.timeLimit} onChange={next => setState(previous => ({ ...previous, timeLimit: next }))} /></div>
    </div>

    <div className="grid grid-cols-[110px_1fr] items-center gap-3">
      <label htmlFor="api-spend" className="text-[15px] font-medium text-muted-foreground">API spend</label>
      <div className="relative">
        <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground/60">$</span>
        <input id="api-spend" className={`${FIELD} pl-7`} value={state.spend} inputMode="decimal" spellCheck={false} onChange={event => setState(previous => ({ ...previous, spend: event.target.value.replace(/[^0-9.]/g, "") }))} />
      </div>
    </div>

    <div className="grid grid-cols-[110px_1fr] items-center gap-3">
      <label htmlFor="swarm-target" className="text-[15px] font-medium text-muted-foreground">Target</label>
      <div className="relative">
        <input id="swarm-target" className={`${FIELD} ${target.existing ? "pr-16" : ""}`} value={state.target} spellCheck={false} autoComplete="off" onChange={event => setState(previous => ({ ...previous, target: event.target.value }))} onBlur={() => setState(previous => ({ ...previous, target: homeTarget(previous.target, knownTargets).value }))} />
        {target.existing && <span className="pointer-events-none absolute right-3 top-1/2 -translate-y-1/2 text-sm text-muted-foreground/60">existing</span>}
      </div>

      <label htmlFor="swarm-box" className="text-[15px] font-medium text-muted-foreground">Where it runs</label>
      <select id="swarm-box" className={FIELD} value={state.box} onChange={event => setState(previous => ({ ...previous, box: event.target.value }))}>
        <option value="">This host</option>
        {knownBoxes.map(box => <option key={box} value={box}>{box}</option>)}
      </select>
    </div>

    <div className="flex flex-col gap-[5px]">
      <span className="text-[15px] font-medium text-muted-foreground">Lanes of attack</span>
      <div className="flex flex-col gap-0.5">
        {state.lanes.map((lane, index) => <div key={`${lane}-${index}`} className="group flex h-[38px] items-center rounded-[var(--radius-control)] pl-3 pr-1.5 hover:bg-muted/50">
          <span className="flex-1 text-[15px]">{lane}</span>
          <button type="button" aria-label={`remove lane ${lane}`} onClick={() => setState(previous => ({ ...previous, lanes: removeLane(previous.lanes, index) }))} className="grid size-7 place-items-center rounded-md border border-border text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100 focus-visible:opacity-100">×</button>
        </div>)}
      </div>
      <div className="flex gap-2">
        <input ref={laneInput} aria-label="Add a lane" className={`${FIELD} min-w-0 flex-1`} value={laneDraft} placeholder="API, Web, Mobile…" autoComplete="off" onChange={event => setLaneDraft(event.target.value)} onKeyDown={event => { if (event.key === "Enter") { event.preventDefault(); addLaneNow(); } }} />
        <Tooltip content="Add lane"><Button type="button" aria-label="add lane" variant="outline" className="size-10 shrink-0" onClick={addLaneNow}><Plus className="size-4" /></Button></Tooltip>
      </div>
    </div>

    <div className="mt-auto flex items-center gap-3 pt-[18px]">
      <Button type="button" data-begin="" disabled={starting} className="h-10 bg-foreground px-5.5 text-base font-medium text-background hover:bg-foreground/90" onClick={() => void begin()}>{starting ? "Starting…" : "Begin"}</Button>
      {launchError && <p role="alert" className="min-w-0 flex-1 text-xs text-destructive">{launchError}</p>}
    </div>
    <span className="sr-only" aria-live="polite">{starting ? "Launching the swarm." : ""}</span>
  </div>;
}
