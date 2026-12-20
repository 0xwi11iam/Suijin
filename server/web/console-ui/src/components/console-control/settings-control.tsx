import { Link, useLocation } from "react-router-dom";
import type { ConsoleExecutionStatus } from "@/engine/shared";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ChevronDown } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useWebTheme } from "@/lib/web-theme";
import { useTeamAccess } from "@/components/team-access";
import { useBackendApi } from "@/api";
import { Disclosure } from "@/components/ui/disclosure";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Feedback, QueryState, SubmitButton, jsonBody } from "./control-ui";
import { SettingsRow, SettingsSection } from "./settings-section";
import { Input } from "@/components/ui/input";
import { ProviderIcon } from "@/console/hero/provider-icon";
import { ModelCatalog } from "@/components/model-picker";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import type { SettingDefinition, SettingsResponse } from "./contracts";

export function useConsoleSettings() {
  const { client, webFetchJson } = useBackendApi();
  const team = useTeamAccess();
  const queryKey = ["console-settings", client.backendId, team.user?.workspaceId, team.user?.userId] as const;
  return { ...useQuery({ queryKey, queryFn: ({ signal }) => webFetchJson<SettingsResponse>("/api/console/settings", { signal }) }), queryKey };
}

export { settingsCategories, categoryFor, settingLabel, visibleWebSetting, type SettingsCategory } from "./web-settings";
import { settingsCategories, categoryFor, settingLabel, visibleWebSetting, webSettingDetails, settingChoiceLabel, sharedSettingKeys, type SettingsCategory } from "./web-settings";

const MODEL_KEYS = new Set(["model_1", "model_2", "model_3"]);
const stringValue = (v: unknown) => (typeof v === "string" ? v : v == null ? "" : String(v));

function ModelSelect({ definition, value, disabled, onChange }: { definition: SettingDefinition; value: string; disabled: boolean; onChange: (v: string) => void }) {
  const { webFetchJson } = useBackendApi();
  const list = useQuery({
    queryKey: ["available-models"],
    queryFn: () => webFetchJson<{ models: { value: string; label: string; providerLabel: string }[]; providers: { key: string; label: string }[] }>("/api/console/available-models"),
    staleTime: 300_000,
    retry: 1,
  });
  const options = list.data?.models ?? [];
  // ONLY A COMPLETE, VALID CHOICE WRITES (baseline finding 2026-12-16): the typed text is
  // local; the write fires when it names a model the catalog lists (or the current saved
  // value) — one request per real choice.
  const [typed, setTyped] = useState<string | null>(null);
  // THE BOX SHOWS ONLY THE MODEL (operator 2026-12-20: "no double subq-live... the box
  // jsut shows the model") - the provider rides internally in the stored provider:model
  // value; the field displays the bare id.
  const bare = (candidate: string) => candidate.includes(":") ? candidate.slice(candidate.indexOf(":") + 1) : candidate;
  const shown = typed ?? bare(value);
  const isKnown = (candidate: string) =>
    candidate === value
    || options.some(m => m.value === candidate)
    || options.some(m => m.label === candidate);
  const commit = (candidate: string) => {
    setTyped(null);
    // a bare id commits as the listed row's qualified value (provider rides inside)
    const row = options.find(m => m.label === candidate);
    const next = row ? row.value : candidate;
    if (next !== value) onChange(next);
  };
  const unmatched = typed !== null && typed.trim().length > 0 && !isKnown(typed.trim());
  // THE GOOD PICKER (operator 2026-12-20: "its not the fucking good picker"): the same
  // shared ModelCatalog every other surface carries - search, the provider rail with
  // icons, grouped rows, keyboard. The settings column is narrow, so the catalog opens
  // in the portalled panel (opens below, flips above).
  const [open, setOpen] = useState(false);
  // ONLY A COMPLETE, VALID CHOICE WRITES (baseline finding 2026-12-16): the typed text is
  // local; the write fires when it names a model the catalog lists (or the current saved
  // value) — one request per real choice.
  const [anchor, setAnchor] = useState<{ right: number; top: number; bottom: number } | null>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const syncAnchor = () => {
    const r = boxRef.current?.getBoundingClientRect();
    if (r) setAnchor({ right: r.right, top: r.bottom, bottom: window.innerHeight - r.bottom });
  };
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => { if (boxRef.current && !boxRef.current.contains(e.target as Node) && !(e.target as Element)?.closest?.("[data-model-panel]")) setOpen(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    const onScroll = () => syncAnchor();
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", onScroll);
    return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onKey); window.removeEventListener("resize", onScroll); };
  }, [open]);
  const toggle = () => { if (!open) syncAnchor(); setOpen(o => !o); };
  const panelStyle = anchor ? (() => {
    const width = 400;
    const left = Math.max(8, Math.min(anchor.right - width, window.innerWidth - width - 8));
    const below = anchor.bottom - 12;
    if (below >= 420) return { left, top: anchor.top + 4, width, maxHeight: Math.min(420, below) };
    const spaceAbove = anchor.top - 12;
    return { left, bottom: window.innerHeight - anchor.top + 4, width, maxHeight: Math.min(420, Math.max(200, spaceAbove)) };
  })() : { left: 8, top: 8, width: 400, maxHeight: 420 };
  const selectedBare = bare(value);
  return <div className="space-y-1" ref={boxRef}>
    <div className="flex gap-1.5">
      <Input value={shown} onChange={e => { const next = e.target.value; setTyped(next); if (isKnown(next.trim())) commit(next.trim()); }} onBlur={() => { if (typed !== null && isKnown(typed.trim())) commit(typed.trim()); }} onKeyDown={e => { if (e.key === "Enter" && typed !== null) { if (isKnown(typed.trim())) commit(typed.trim()); else setTyped(null); } }} disabled={disabled}
        title={shown} placeholder="model — pick from the list or type it" className="w-full" autoComplete="off" aria-invalid={unmatched || undefined} />
    </div>
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenu.Trigger data-testid="show-models" disabled={disabled || options.length === 0}
        className="inline-flex size-9 shrink-0 items-center justify-center rounded-[var(--radius-control,8px)] border border-transparent text-sm font-medium text-foreground transition-colors hover:bg-[var(--surface-hover)] data-[popup-open]:bg-[var(--surface-selected)] disabled:pointer-events-none disabled:opacity-50">
        <span className="sr-only">Show models</span>
        <ChevronDown aria-hidden="true" className="size-4" />
      </DropdownMenu.Trigger>
      <DropdownMenu.Content side="bottom" align="end" sideOffset={4} collisionPadding={12}
        className="console-model-picker ui-menu-surface flex w-[min(400px,calc(100vw-24px))] min-w-0 flex-col overflow-hidden font-sans max-h-[calc(100dvh-14rem)]">
        <ModelCatalog
          models={options.map(m => ({ id: m.label, provider: m.value.slice(0, m.value.indexOf(":")) }))}
          providers={(list.data?.providers ?? []).map(pr => ({ id: pr.key, label: pr.label }))}
          selected={{ providerId: value.includes(":") ? value.slice(0, value.indexOf(":")) : "", model: bare(value) }}
          onSelect={picked => { commit(`${picked.provider}:${picked.id}`); }}
          pending={list.isPending}
          error={list.isError ? "Model list unreachable — reopen to retry, or type the model id." : undefined}
          emptyMessage="No models available. Connect a provider to get started."
        />
      </DropdownMenu.Content>
    </DropdownMenu>
    <p className="flex items-center gap-1.5 text-xs leading-4 text-muted-foreground">
      {unmatched
        ? <span role="status" className="text-warning">{typed!.trim()} is not a model any provider lists — pick one from the list</span>
        : list.isPending ? "Fetching connected providers' models…"
          : list.isError ? "Model list unreachable — type the model id."
            : !value ? "Pick a model from the list, or type one" : null}
    </p>
  </div>;
}

/** The manual levels when models.dev cannot answer (operator 2026-12-03). Always available,
 *  never a silent empty switch. The write path still refuses a level the model rejects when
 *  models.dev DOES know the model — manual only fills the unknown. */
const MANUAL_EFFORTS = ["low", "medium", "high", "xhigh", "max", "ultracode"] as const;
/** Each effort belongs to its model's card (operator 2026-12-13): the map pairs the tier's
 *  effort setting with the model row that hosts its control. */
const EFFORT_FOR_MODEL: Record<string, string> = { model_1: "model_1_effort", model_2: "model_2_effort", model_3: "model_3_effort" };
const EFFORT_ROW_KEYS = new Set(Object.values(EFFORT_FOR_MODEL));

/** EFFORT IS READ FROM THE MODEL (operator 2026-12-02): each model accepts a different set
 *  (glm-5.3-flash: low/high/max; some have xhigh, some max). Picking one the model rejects
 *  crashes the first call, so the list comes from /api/console/model-efforts for the tier's
 *  actual model, never from a generic vocabulary. */
function EffortSelect({ modelKey, allValues, value, disabled, onChange, label = "Effort" }: { modelKey: string; allValues: Record<string, unknown>; value: string; disabled: boolean; onChange: (v: string) => void; label?: string }) {
  const { webFetchJson } = useBackendApi();
  const model = stringValue(allValues[modelKey]);
  const options = useQuery({
    queryKey: ["model-efforts", model],
    queryFn: () => webFetchJson<{ efforts: string[]; default: string }>(`/api/console/model-efforts?model=${encodeURIComponent(model)}`),
    enabled: Boolean(model),
    staleTime: 300_000,
    retry: 1,
  });
  if (!model) return <span className="text-xs text-muted-foreground">Pick a model first</span>;
  const known = options.data?.efforts ?? [];
  const levels = known.length ? known : [...MANUAL_EFFORTS];
  return <div className="space-y-1">
    <Select aria-label={label} className="w-full" value={value} onValueChange={onChange} disabled={disabled}
      options={[{ value: "", label: "Default" }, ...levels.map(e => ({ value: e, label: e }))]} />
    {!known.length && !options.isPending && <p className="text-[11px] leading-4 text-muted-foreground">models.dev had no effort list for this model — pick one manually.</p>}
    {options.isPending && <p className="text-[11px] leading-4 text-muted-foreground">Checking models.dev…</p>}
  </div>;
}

function SettingRow({ definition, value, scope, pending, apply, allValues, effortDef }: { definition: SettingDefinition; value: unknown; scope: "global" | "project"; pending: boolean; apply: (key: string, value: unknown, scope: "global" | "project") => void; allValues?: Record<string, unknown>; effortDef?: SettingDefinition }) {
  const label = settingLabel(definition);
  const description = webSettingDetails(definition.key)?.description ?? "";
  const enabledChoice = definition.kind === "enum" && definition.choices?.length === 2 && definition.choices.includes("off") ? definition.choices.find(choice => choice !== "off") : undefined;
  const isToggle = definition.kind === "boolean" || enabledChoice !== undefined;
  const applyValue = (next: unknown) => apply(definition.key, next, definition.operatorOnly ? "global" : scope);
  const control = isToggle ? <Switch aria-label={label} checked={definition.kind === "boolean" ? value === true : value === enabledChoice} disabled={pending} onCheckedChange={next => applyValue(definition.kind === "boolean" ? next : next ? enabledChoice : "off")} /> : MODEL_KEYS.has(definition.key)
    ? <ModelSelect definition={definition} value={stringValue(value)} disabled={pending} onChange={applyValue} />
    : definition.kind === "number" || (definition.choices?.length ?? 0) === 0 && typeof value === "number"
      // A NUMBER SETTING IS A NUMBER BOX (operator 2026-12-17: the empty select told
      // nothing): it shows the running value and commits on Enter or blur.
      ? <Input aria-label={label} type="number" className="w-full" defaultValue={String(value ?? definition.default ?? "")} disabled={pending} onBlur={event => { const next = Number(event.target.value); if (event.target.value !== "" && Number.isFinite(next) && next !== value) applyValue(next); }} onKeyDown={event => { if (event.key === "Enter") (event.target as HTMLInputElement).blur(); }} />
      : <Select aria-label={label} className="w-full" value={stringValue(value)} onValueChange={applyValue} disabled={pending} options={definition.choices?.map(choice => ({ value: choice, label: settingChoiceLabel(definition.key, choice) })) ?? []} />;
  // EFFORT LIVES ON ITS MODEL'S CARD (operator 2026-12-13): the tier's effort control renders
  // inside the model row it tunes — one card per tier, no separate effort rows.
  return <SettingsRow id={`setting-${definition.key}`} label={label} description={description} badge={definition.operatorOnly ? "This engine" : undefined}>
    {effortDef ? <div className="w-full space-y-2">{control}
      <div className="space-y-1"><p className="text-xs text-muted-foreground">Effort</p>
        <EffortSelect modelKey={definition.key} allValues={allValues ?? {}} value={stringValue(allValues?.[effortDef.key])} disabled={pending} label={`Effort for ${label}`} onChange={next => apply(effortDef.key, next, definition.operatorOnly ? "global" : scope)} />
      </div>
    </div> : control}
  </SettingsRow>;
}

function ExecutionControl() {
  const { client, webFetchJson } = useBackendApi();
  const status = useQuery({ queryKey: ["console-execution", client.backendId], queryFn: ({ signal }) => webFetchJson<ConsoleExecutionStatus>("/api/console/execution", { signal }), refetchInterval: 5000 });
  const execution = status.data;
  const isolated = execution?.profile === "smolvm";
  const ready = Boolean(execution && (!isolated || execution.configured && execution.runtimeReady && execution.imageApproved && execution.platformSupported !== false));
  return <div className="space-y-3 py-4">
    <QueryState pending={status.isPending} error={status.error} retry={status.refetch} />
  </div>;
}

export function SettingsControl({ presentationOnly = false, category = "general" }: { presentationOnly?: boolean; category?: SettingsCategory }) {
  const { webFetchJson } = useBackendApi();
  const settings = useConsoleSettings();
  const [appearance, setAppearance] = useWebTheme();
  const queryClient = useQueryClient();
  const location = useLocation();
  const scope = "global" as const;
  const [resetKeys, setResetKeys] = useState<string[] | null>(null);
  const resetTriggerRef = useRef<HTMLElement | null>(null);
  const openReset = (keys: string[]) => { reset.reset(); resetTriggerRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null; setResetKeys(keys); };
  const [message, setMessage] = useState<string | null>(null);
  const save = useMutation({ mutationFn: async (input: { key: string; value: unknown; scope: "global" | "project" }) => {
    if (!visibleWebSetting(input)) throw new Error("This preference is not managed by the web app.");
    const data = await webFetchJson<SettingsResponse>("/api/console/settings", { method: "PATCH", body: JSON.stringify(input) });
    if (data.persisted === false) throw new Error("Couldn't save this setting.");
    return data;
  }, onSuccess: data => { queryClient.setQueryData(settings.queryKey, data); setMessage("Saved."); } });
  const reset = useMutation({ mutationFn: async () => {
    const keys = sharedSettingKeys(resetKeys?.length ? resetKeys : allDefinitions.map(def => def.key));
    if (!keys.length) throw new Error("No shared agent preferences are available to reset.");
    const data = await webFetchJson<SettingsResponse>("/api/console/settings/reset", jsonBody({ keys }));
    if (data.persisted === false) throw new Error("Couldn't reset settings.");
    return data;
  }, onSuccess: data => { queryClient.setQueryData(settings.queryKey, data); setResetKeys(null); setMessage("Reset to defaults."); } });
  const allDefinitions = settings.data?.definitions.filter(def => visibleWebSetting(def) && !presentationOnly) ?? [];
  useEffect(() => {
    if (!settings.isSuccess || presentationOnly) return;
    let anchor = location.hash.slice(1);
    try { anchor = decodeURIComponent(anchor); } catch { return; }
    const id = anchor.startsWith("setting-") || anchor.startsWith("settings-") ? anchor : `settings-${category}`;
    const frame = requestAnimationFrame(() => { const target = document.getElementById(id); target?.scrollIntoView({ block: "start" }); if (anchor.startsWith("setting-")) target?.focus({ preventScroll: true }); });
    return () => cancelAnimationFrame(frame);
  }, [category, location.hash, settings.isSuccess, presentationOnly]);
  return <div className="space-y-4">
    <QueryState pending={settings.isPending} error={settings.error} retry={settings.refetch} />
    <Feedback error={save.error ?? (resetKeys === null ? reset.error : null)} message={message} />
    <Dialog open={resetKeys !== null} onOpenChange={open => { if (!open && !reset.isPending) setResetKeys(null); }}><DialogContent showCloseButton={!reset.isPending} onCloseAutoFocus={event => { event.preventDefault(); resetTriggerRef.current?.focus(); }}><DialogHeader><DialogTitle>Reset {resetKeys?.length ? settings.data?.definitions.find(def => def.key === resetKeys[0])?.label ?? "this setting" : "shared preferences"}?</DialogTitle><DialogDescription>Restore shared agent preferences. Appearance is unchanged.</DialogDescription></DialogHeader><Feedback error={reset.error} /><DialogFooter><Button variant="ghost" onClick={() => setResetKeys(null)} disabled={reset.isPending}>Cancel</Button><SubmitButton variant="destructive" pending={reset.isPending} onClick={() => reset.mutate()}>Reset</SubmitButton></DialogFooter></DialogContent></Dialog>
    {settingsCategories.map(section => {
      const definitions = allDefinitions.filter(def => categoryFor(def) === section.id);
      if (!definitions.length && section.id !== "appearance" && (section.id !== "agents" || presentationOnly)) return null;
      return <SettingsSection key={section.id} id={`settings-${section.id}`} title={section.label} description={section.id === "appearance" ? "Saved in this browser." : undefined} quiet={presentationOnly}>
        {section.id === "appearance" && <>
          <SettingsRow id="setting-web-theme" label="Theme"><Select aria-label="Web appearance" className="w-full" value={appearance} onValueChange={value => { if (value === "light" || value === "dark") setAppearance(value); }} options={[{ value: "light", label: "Light" }, { value: "dark", label: "Dark" }]} /></SettingsRow>
        </>}
        {definitions.map(def => {
          if (EFFORT_ROW_KEYS.has(def.key)) return null; // effort renders inside its model's card
          const effortKey = EFFORT_FOR_MODEL[def.key];
          const effortDef = effortKey ? definitions.find(candidate => candidate.key === effortKey) : undefined;
          return <SettingRow key={def.key} definition={def} value={settings.data!.settings[def.key]} allValues={settings.data!.settings} scope={scope} pending={save.isPending || reset.isPending} apply={(key, value, layer) => save.mutate({ key, value, scope: layer })} effortDef={effortDef} />;
        })}
        {!presentationOnly && section.id === "agents" && <ExecutionControl />}
      </SettingsSection>;
    })}
    {!presentationOnly && settings.data && <SettingsSection id="settings-reset" title="Reset settings"><SettingsRow id="setting-reset" label="Shared preferences" description="Appearance is unchanged."><Button variant="outline" disabled={save.isPending || reset.isPending || !allDefinitions.length} onClick={() => openReset([])}>Reset</Button></SettingsRow></SettingsSection>}
  </div>;
}
