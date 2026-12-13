/**
 * Suijin Home — the new-chat landing.
 *
 * Ported from 0's native new-thread screen (0sec-labs/0, packages/web/src/console/conversation.tsx
 * @ 78d453c0, Apache-2.0 OR MIT): the layout wrappers, the context row, the composer card, the
 * gradient hairline, the textarea + overlay and the controls row all keep 0's markup and class
 * names, and every control is one of 0's prebuilt components (Button, Tooltip, DropdownMenu,
 * ModelCatalog, ModelIcon, LoadingDots).
 *
 * What Suijin changes is marked `suijin:` — content and wiring only:
 *   - the backdrop is asciify-engine's studio background (fluid stipple, blue-cyan ink)
 *   - 0's project selector (top context row) becomes Chat | Engagement — a chat by default
 *     (operator 2026-11-27); the engagement Mode sits beside it, Permissions in the composer,
 *     and both show only for an engagement
 *   - 0's autonomy selector (the "YOLO" control in the composer) becomes Permissions
 *   - 0's model catalog is fed from Suijin's own runtime + model list
 *   - submit hands the prompt to the console's create-at-submit path; it creates nothing itself
 *   - the composer is larger; the copy, the palette and the suggestions are Suijin's
 */
import { forwardRef, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState, type DragEvent, type KeyboardEvent } from "react";
import {
  Activity,
  ArrowUp,
  Bug,
  ChevronDown,
  ClipboardCheck,
  Crosshair,
  FileText,
  Flag,
  Flame,
  History,
  MessageSquare,
  Plus,
  Radar,
  Settings,
  ShieldCheck,
  Stethoscope,
  TriangleAlert,
  Zap,
  X,
} from "lucide-react";
import { Button } from "@/ui/components/button";
import { Tooltip } from "@/ui/components/tooltip";
import { DropdownMenu } from "@/ui/components/dropdown-menu";
import { ModelCatalog, type CatalogModel, type CatalogProvider } from "./model-picker";
import { ModelIcon } from "./provider-icon";
import { unconfiguredModelHint } from "../model-key-hint";
import { stripProvider } from "../model-source";
import { registerSuijinBrandImages } from "./brand-art";
import { LoadingDots } from "@/console/loading-state";
import { mountStudioBackground, type StudioBackgroundOptions } from "./studio-background";
import { heroQuote } from "./hero-quotes";
import {
  HERO_DEFAULT_KIND,
  HERO_DRAFT_KEY,
  HERO_MAX_FILES,
  HERO_MAX_TEXT,
  type HeroKind,
  type HeroMode,
  type HeroPermissions,
  type HeroSubmitMessage,
} from "./protocol";

export type { HeroSubmitMessage } from "./protocol";

/* ── suijin: native console contract ─────────────────────────────────────────────────── */

export interface SuijinHomeProps {
  permissions: HeroPermissions;
  mode: HeroMode;
  kind: HeroKind;
  busy: boolean;
  readOnly: boolean;
  onSubmit: (submission: HeroSubmitMessage) => void;
  onHistory: () => void;
  onNavigate: (to: string) => void;
  onSelect: (selection: { permissions: HeroPermissions; mode: HeroMode; kind: HeroKind }) => void;
}

/** THE CONSOLE'S HAND BACK INTO THE HERO (was postMessage over the iframe seam). The
 * console accepts a submission it created a session for, or rejects one it refused —
 * the same calls console-page has always made, now direct. */
export interface HeroBridge {
  accept(): void;
  reject(reason: string): void;
}

/* ── suijin: backdrop ────────────────────────────────────────────────────────────────────── */

/** Blue-cyan: bluer than the template's mint `#8fd3c7`, in the family of the Suijin mark. */
const INK = "#22d3ee";

/** How much of the field shows through. Kept low: the landing is a reading surface first. */
const BACKDROP_OPACITY = "0.35";

/** The template's own settings, with Suijin's ink and base. Typed against the engine's settings. */
const STUDIO_BACKGROUND: StudioBackgroundOptions = {
  pattern: "fluid",
  speed: 1,
  scene: "flow",
  settings: {
    style: "stipple",
    cellSize: 11,
    ink: INK,
    backdrop: { mode: "transparent" },
    dither: { algorithm: "bayer4", palette: "custom", colors: ["#0b0b0a", INK], amount: 0, scale: 11 },
    // The field stays put: it does not follow the pointer (operator 2026-11-27 — it was hard to read behind).
    hover: { effect: "none", strength: 0, radius: 0.3 },
  },
};

/**
 * The studio background, mounted on the landing's own root so it sizes with the hero and pointer
 * moves over the composer reach its hover field. The template pauses itself when the tab is
 * hidden, under reduced motion, or when the hero is off-screen.
 */
const MANUAL_EFFORTS = ["low", "medium", "high", "xhigh", "max", "ultracode"] as const;

function StudioBackdrop() {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const node = canvas.current;
    const host = node?.parentElement;
    if (!node || !host) return;
    const background = mountStudioBackground(host, node, STUDIO_BACKGROUND);
    return () => background.destroy();
  }, []);
  return <canvas ref={canvas} aria-hidden="true" data-suijin-home-backdrop="" className="pointer-events-none absolute inset-0 h-full w-full" style={{ opacity: BACKDROP_OPACITY }} />;
}

/* ── suijin: content ─────────────────────────────────────────────────────────────────────── */

/** The engagement inbox takes uncompressed, unencrypted text only (mirrors the server's upload rule). */
const ACCEPT = ".md,.txt,.json,.yaml,.yml,.xml,.csv,.html,.conf,.ini,.log,.scope,text/*";
const ACCEPT_EXTENSIONS = ACCEPT.split(",").filter((entry) => entry.startsWith("."));
const TEXTUAL_TYPES = ["application/json", "application/xml", "application/yaml", "application/x-yaml", "application/toml", "application/javascript", "application/x-sh"];
/** 1,000,000 UTF-8 bytes, the server's cap. */
const MAX_FILE_BYTES = 1_000_000;
const MIN_COMPOSER_HEIGHT = 128;
const MAX_COMPOSER_HEIGHT = 360;
/** How long the console has to confirm a session before the text is handed back (creation can take a few seconds). */
const ACCEPT_TIMEOUT_MS = 30_000;

interface Choice<T extends string> {
  id: T;
  label: string;
  hint: string;
  icon: typeof Radar;
}

/** Suijin's autonomy levels — the slot 0 gives its own autonomy selector in the composer. */
const PERMISSIONS: Choice<HeroPermissions>[] = [
  { id: "recon", label: "Recon", icon: Radar, hint: "Passive and read-only. Nothing that changes state on the target." },
  { id: "exploitation", label: "Exploitation", icon: Zap, hint: "Safe-harbour testing: trigger the bug, capture proof, no destruction." },
  { id: "maximum", label: "Maximum", icon: Flame, hint: "Everything except denial of service." },
];

/** What the engagement is for — the slot 0 gives the project selector above the composer. */
const MODES: Choice<HeroMode>[] = [
  { id: "bbp", label: "BBP", icon: Bug, hint: "Paid-program rules. Stricter — skip findings too small to submit." },
  { id: "vdp", label: "VDP", icon: ShieldCheck, hint: "The same rules as BBP; smaller findings are worth recording." },
  { id: "ctf", label: "CTF", icon: Flag, hint: "Hunt flags. Everything is dummy data, so it runs free." },
  { id: "pentest", label: "Pentest", icon: ClipboardCheck, hint: "Needs an uploaded scope document before it starts." },
];

/** What the send button starts — the slot 0 gives its project selector above the composer. */
const KINDS: Choice<HeroKind>[] = [
  { id: "chat", label: "Chat", icon: MessageSquare, hint: "Talk to Suijin. It answers, looks things up, runs tools, and starts an engagement when you ask." },
  { id: "engagement", label: "Engagement", icon: Crosshair, hint: "An autonomous hunt. Suijin works the target on its own and reports what it finds." },
];

type Suggestion = { label: string; hint: string; prompt: string; icon: typeof Radar };
const CHAT_SUGGESTIONS: Suggestion[] = [
  {
    label: "Check Suijin is healthy",
    hint: "Model connection, swarm, knowledge graph and config",
    prompt: "Run suijin_doctor and tell me, in plain language, what is healthy and what needs fixing.",
    icon: Stethoscope,
  },
  {
    label: "What's running?",
    hint: "Engagements, agents and the findings so far",
    prompt: "What engagements and agents are running right now, and what has been found so far?",
    icon: Activity,
  },
  {
    label: "Explain my top finding",
    hint: "What it is, why it matters, and whether it is worth submitting",
    prompt:
      "Find my highest-severity finding and explain it: what the bug is in plain language, the business impact, whether a program would pay for it, and what the write-up is missing.",
    icon: Bug,
  },
];
const ENGAGEMENT_SUGGESTIONS: Suggestion[] = [
  { label: "Recon a target", hint: "Passive recon — type the target after the prompt", prompt: "Run passive recon on ", icon: Radar },
  { label: "Map an attack surface", hint: "Subdomains, endpoints and technologies — type the target after the prompt", prompt: "Map the attack surface of ", icon: Crosshair },
  { label: "Hunt a login flow", hint: "Auth, session and access-control bugs — type the target after the prompt", prompt: "Hunt for authentication and access-control vulnerabilities in the login flow of ", icon: Bug },
];

/* ── suijin: Suijin's own API (the frame is same-origin with the console) ──────────────────── */

interface RuntimeModel {
  providerId?: string;
  model?: string;
}
/** GET /api/console/runtime. `runtime` is null until a model is configured. */
interface RuntimeResponse {
  runtime?: RuntimeModel | null;
  effort?: string;
}
/** PATCH /api/console/runtime answers `{ok, runtime, effort}`. */
interface RuntimePatchResponse {
  ok?: boolean;
  runtime?: RuntimeModel | null;
  effort?: string;
}
interface AvailableModel {
  value: string;
  label: string;
  provider: string;
  providerLabel: string;
  supported: boolean;
}
interface AvailableModelsResponse {
  models?: AvailableModel[];
  providers?: { key: string; label: string }[];
  /** maker → site icon, for makers the picker has no vector logo for */
  icons?: Record<string, string>;
}
interface Catalog {
  models: CatalogModel[];
  providers: CatalogProvider[];
  /** `provider:model` → display label, from the model list. */
  labels: Map<string, string>;
}
const EMPTY_CATALOG: Catalog = { models: [], providers: [], labels: new Map() };

async function requestJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { Accept: "application/json", ...(init.body ? { "Content-Type": "application/json" } : {}), ...init.headers },
  });
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}`.trim());
  return (await response.json()) as T;
}

/** Suijin's model list keys models as `provider:model`; 0's catalog wants the bare model id per provider
 *  — the split itself is stripProvider (../model-source, rule 4: one opinion). */
/** `deepseek/deepseek-v4.1-flash:free` → `deepseek-v4.1-flash:free`: the vendor half is already the provider icon. */
const displayName = (id: string) => id.slice(id.lastIndexOf("/") + 1) || id;

const readDraft = () => {
  try {
    return sessionStorage.getItem(HERO_DRAFT_KEY) ?? "";
  } catch {
    return "";
  }
};

const isTextual = (file: File) => {
  const name = file.name.toLowerCase();
  const dot = name.lastIndexOf(".");
  const extension = dot >= 0 ? name.slice(dot) : "";
  return file.type.startsWith("text/") || TEXTUAL_TYPES.includes(file.type) || ACCEPT_EXTENSIONS.includes(extension);
};

/* ── 0's two trigger styles, verbatim ────────────────────────────────────────────────────── */

/** Plain-text context trigger (components/backend-connection-picker.tsx, GHOST_TRIGGER): no fill, no border. */
const GHOST_TRIGGER =
  "-m-1 inline-flex max-sm:min-h-10 max-sm:px-2 min-w-0 max-w-64 items-center gap-1 rounded-[6px] border-[0.5px] border-transparent p-1 text-sm font-medium tracking-[-0.01em] [&_svg:first-of-type]:translate-y-[0.5px] text-muted-foreground-1 outline-none transition-colors duration-100 hover:text-foreground focus-visible:outline-ring-inset data-[popup-open]:text-foreground disabled:opacity-40";
/** Composer control trigger (the model / autonomy buttons in Conversation's controls row). */
const CONTROL_TRIGGER = "h-8 max-w-72 gap-1.5 px-2 text-[13px] font-[450] text-muted-foreground-1 hover:text-foreground";

/** The option list both selectors share. */
function Choices<T extends string>({ label, value, options, onChange, disabled, className }: { label: string; value: T; options: Choice<T>[]; onChange: (next: T) => void; disabled?: boolean; className?: string }) {
  return (
    <DropdownMenu.Content side="bottom" align="start" sideOffset={4} collisionPadding={12} className={`w-72 max-w-[calc(100vw-24px)] font-sans ${className ?? ""}`}>
      <DropdownMenu.Label>{label}</DropdownMenu.Label>
      {options.map((option) => {
        const Icon = option.icon;
        return (
          <DropdownMenu.Item key={option.id} selected={option.id === value} disabled={disabled} onClick={() => onChange(option.id)} className="items-start py-1.5">
            <Icon aria-hidden="true" strokeWidth={1} className="mt-0.5 size-3.5 shrink-0 text-icon-muted" />
            <span className="min-w-0 flex-1">
              <span className="block text-[13px] font-[450] tracking-[-0.01em]">{option.label}</span>
              <span className="block text-xs leading-4 text-muted-foreground-1/90">{option.hint}</span>
            </span>
          </DropdownMenu.Item>
        );
      })}
    </DropdownMenu.Content>
  );
}

/** 0's context selector, in 0's own context row: icon, label, chevron; plain text. */
function ContextSelector<T extends string>({ label, value, options, onChange, disabled }: { label: string; value: T; options: Choice<T>[]; onChange: (next: T) => void; disabled?: boolean }) {
  const selected = options.find((option) => option.id === value) ?? options[0];
  const SelectedIcon = selected.icon;
  return (
    <div className="flex min-w-0 shrink-0 items-center gap-1">
      <DropdownMenu>
        <DropdownMenu.Trigger aria-label={label} disabled={disabled} className={GHOST_TRIGGER}>
          <SelectedIcon aria-hidden="true" className="size-3.5 shrink-0" strokeWidth={1} />
          <span className="truncate">{selected.label}</span>
          <ChevronDown aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground-3" strokeWidth={1.5} />
        </DropdownMenu.Trigger>
        <Choices label={label} value={value} options={options} onChange={onChange} disabled={disabled} />
      </DropdownMenu>
    </div>
  );
}

export const SuijinHome = forwardRef<HeroBridge, SuijinHomeProps>(function SuijinHome(
  { permissions, mode, kind, busy, readOnly, onSubmit, onHistory, onNavigate, onSelect },
  ref,
) {
  const [draft, setDraft] = useState(readDraft);
  const [files, setFiles] = useState<File[]>([]);
  /** The submission waiting for the console's acknowledgment; the send control shows it as in flight. */
  const [submitting, setSubmitting] = useState<HeroSubmitMessage | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [runtime, setRuntime] = useState<RuntimeResponse | null>(null);
  const [catalog, setCatalog] = useState<Catalog>(EMPTY_CATALOG);
  const [catalogPending, setCatalogPending] = useState(true);
  const [catalogError, setCatalogError] = useState<string | undefined>();
  const [modelError, setModelError] = useState<string | undefined>();
  const textarea = useRef<HTMLTextAreaElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  /* ── console bridge (native: the parent calls these handles directly) ─────────────────── */

  useImperativeHandle(ref, () => ({
    // A session exists for the prompt now: clear the frame so nothing is sent twice.
    accept() {
      setSubmitting(null);
      setDraft("");
      setFiles([]);
      setNotice(null);
    },
    // Nothing was created: the prompt and its files stay exactly where they were.
    reject(reason: string) {
      setSubmitting(null);
      setNotice(reason || "The chat didn't start. Try again.");
    },
  }));

  useEffect(() => {
    if (!submitting) return;
    const timer = window.setTimeout(() => {
      // suijin: never eat what the operator typed — if the console didn't take it, hand it back.
      setDraft((current) => current || submitting.text);
      setSubmitting(null);
      setNotice("The console didn't take that. Try again.");
    }, ACCEPT_TIMEOUT_MS);
    return () => window.clearTimeout(timer);
  }, [submitting]);

  useEffect(() => {
    try {
      if (draft) sessionStorage.setItem(HERO_DRAFT_KEY, draft);
      else sessionStorage.removeItem(HERO_DRAFT_KEY);
    } catch {
      /* private mode: the draft simply doesn't survive a reload */
    }
  }, [draft]);

  /* ── suijin: model + effort for the next engagement ─────────────────────────────────── */

  useEffect(() => {
    let alive = true;
    // M1 can change in Settings while this page is open (operator 2026-12-05): re-read it
    // on a slow tick and whenever the window regains focus, not only on mount.
    const readRuntime = () => requestJson<RuntimeResponse>("/api/console/runtime")
      .then((next) => {
        if (alive) setRuntime(next);
      })
      .catch(() => {});
    readRuntime();
    const timer = window.setInterval(readRuntime, 8000);
    window.addEventListener("focus", readRuntime);
    requestJson<AvailableModelsResponse>("/api/console/available-models")
      .then((data) => {
        if (!alive) return;
        const available = data.models ?? [];
        // Makers without vector artwork (and the Numes connection) draw their site icon; register before the first render.
        registerSuijinBrandImages(data.icons);
        const models = available
          .filter((model) => model.supported !== false)
          .map((model) => ({ id: stripProvider(model.value, model.provider), provider: model.provider }));
        const labels = new Map(available.map((model) => [`${model.provider}:${stripProvider(model.value, model.provider)}`, model.label]));
        setCatalog({ models, providers: (data.providers ?? []).map((provider) => ({ id: provider.key, label: provider.label })), labels });
        setCatalogPending(false);
      })
      .catch((error: unknown) => {
        if (!alive) return;
        setCatalogPending(false);
        setCatalogError(error instanceof Error ? error.message : String(error));
      });
    return () => {
      alive = false;
      window.clearInterval(timer);
      window.removeEventListener("focus", readRuntime);
    };
  }, []);

  const pickModel = async (model: CatalogModel) => {
    setModelError(undefined);
    try {
      const next = await requestJson<RuntimePatchResponse>("/api/console/runtime", {
        method: "PATCH",
        body: JSON.stringify({ providerId: model.provider, model: model.id }),
      });
      if (next.ok === false || !next.runtime) throw new Error("runtime not switched");
      setRuntime((previous) => ({ runtime: next.runtime ?? null, effort: next.effort || previous?.effort }));
      refocusComposer();
    } catch {
      setModelError(`Couldn't switch to ${model.id}. It stays on the previous model.`);
    }
  };

  /* ── typing ─────────────────────────────────────────────────────────────────────────── */

  useEffect(() => {
    const focus = () => {
      if (!document.activeElement || document.activeElement === document.body) textarea.current?.focus({ preventScroll: true });
    };
    focus();
    window.addEventListener("focus", focus);
    return () => window.removeEventListener("focus", focus);
  }, []);

  // suijin: 0's composer autosizes between 64 and 224px; Suijin's composer is larger, so it sizes itself.
  useLayoutEffect(() => {
    const node = textarea.current;
    if (!node) return;
    node.style.height = "auto";
    const height = Math.min(Math.max(node.scrollHeight, MIN_COMPOSER_HEIGHT), MAX_COMPOSER_HEIGHT);
    node.style.height = `${height}px`;
    node.style.overflowY = node.scrollHeight > MAX_COMPOSER_HEIGHT ? "auto" : "hidden";
  }, [draft]);

  /** After a menu choice, typing should just continue: Base UI returns focus to the trigger button. */
  const refocusComposer = () => {
    window.setTimeout(() => textarea.current?.focus({ preventScroll: true }), 0);
  };
  /** The console owns the selection (it persists it); the choice lands here as new props. */
  const announce = (nextPermissions: HeroPermissions, nextMode: HeroMode, nextKind: HeroKind) => {
    onSelect({ permissions: nextPermissions, mode: nextMode, kind: nextKind });
  };
  const chooseMode = (next: HeroMode) => {
    announce(permissions, next, kind);
    refocusComposer();
  };
  const choosePermissions = (next: HeroPermissions) => {
    announce(next, mode, kind);
    refocusComposer();
  };

  const chooseKind = (next: HeroKind) => {
    announce(permissions, mode, next);
    refocusComposer();
  };
  const isEngagement = kind === "engagement";
  const sendLabel = isEngagement ? "Hack it" : "Send";
  const needsScope = isEngagement && mode === "pentest" && files.length === 0;
  const closed = busy || readOnly;
  const canSend = draft.trim().length > 0 && !closed && !submitting && !needsScope;

  const submit = () => {
    if (!canSend) return;
    const message: HeroSubmitMessage = { type: "suijin:hero:submit", text: draft.trim().slice(0, HERO_MAX_TEXT), permissions, mode, kind, files, model: current ? `${current.providerId}:${current.model}` : undefined };
    onSubmit(message);
    setSubmitting(message);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // IME composition (CJK input) commits with Enter — never send on that keystroke.
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  };

  const addFiles = (incoming: File[]) => {
    const accepted: File[] = [];
    let skipped = 0;
    for (const file of incoming) {
      if (isTextual(file) && file.size > 0 && file.size <= MAX_FILE_BYTES) accepted.push(file);
      else skipped += 1;
    }
    setFiles((currentFiles) => [...currentFiles, ...accepted].slice(0, HERO_MAX_FILES));
    setNotice(skipped ? `${skipped} file${skipped === 1 ? "" : "s"} skipped. The inbox takes uncompressed text files up to 1 MB.` : null);
  };

  const current = runtime?.runtime;
  const modelKey = current?.providerId && current.model ? `${current.providerId}:${current.model}` : "";
  const modelLabel = (modelKey && catalog.labels.get(modelKey)) || current?.model || "";
  const effort = runtime?.effort && runtime.effort !== "off" ? runtime.effort : "";
  // SAY IT BEFORE THE SEND (operator 2026-11-17): the chip names a model even when no
  // provider key is on file; the warning line says the key is missing first.
  const modelHint = catalogPending ? null : unconfiguredModelHint(current, catalog.models);
  // EFFORT FOR M1, HERE (operator 2026-12-02: "make sure there is an effort selector in the
  // hero and it just changes the m1 model"). The list is the model's own — glm accepts low/high/
  // max, others differ, and an unsupported level crashes the first call.
  const [efforts, setEfforts] = useState<string[]>([]);
  useEffect(() => {
    const model = runtime?.runtime?.model;
    if (!model) { setEfforts([]); return; }
    let alive = true;
    requestJson<{ efforts: string[] }>(`/api/console/model-efforts?model=${encodeURIComponent(model)}`)
      .then((data) => { if (alive) setEfforts(data.efforts ?? []); })
      .catch(() => { if (alive) setEfforts([]); });
    return () => { alive = false; };
  }, [runtime?.runtime?.model]);
  const pickEffort = async (level: string) => {
    setModelError(undefined);
    try {
      const next = await requestJson<RuntimePatchResponse>("/api/console/runtime", {
        method: "PATCH",
        body: JSON.stringify({ effort: level }),
      });
      if (next.ok === false) throw new Error("refused");
      setRuntime((previous) => (previous ? { runtime: previous.runtime ?? null, effort: level } : previous));
      refocusComposer();
    } catch {
      setModelError(`Couldn't set ${level} for this model.`);
    }
  };
  const PermissionsIcon = (PERMISSIONS.find((option) => option.id === permissions) ?? PERMISSIONS[0]).icon;
  const chooseSuggestion = (prompt: string, send = false) => {
    // A complete prompt asks for itself (2026-11-29 beta: the chat chips only
    // prefilled, which read as broken). Prompts that need a target stay drafts.
    if (send) {
      // send directly: submit() closes over `draft`, which the state update
      // above has not propagated yet (the chip sent an empty composer).
      const message: HeroSubmitMessage = { type: "suijin:hero:submit", text: prompt.slice(0, HERO_MAX_TEXT), permissions, mode, kind, files: [], model: current ? `${current.providerId}:${current.model}` : undefined };
      onSubmit(message);
      setSubmitting(message);
      return;
    }
    setDraft(prompt);
    requestAnimationFrame(() => {
      const node = textarea.current;
      if (!node) return;
      node.focus();
      node.setSelectionRange(prompt.length, prompt.length);
    });
  };
  const openHistory = () => onHistory();

  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragging(false);
    addFiles(Array.from(event.dataTransfer.files));
  };

  /* ── layout: 0's Home wrappers ─────────────────────────────────────────────────────── */

  return (
    <div className="relative flex min-h-0 flex-1 flex-col" aria-label="Home">
      <StudioBackdrop />
      <div className="relative h-full overflow-y-auto overscroll-contain">
        <section className="relative flex min-h-full items-center justify-center px-6 py-10">
          {/* suijin: 0's column is 712px; Suijin's composer is the whole surface. The foot padding
              grows by the mark's height so the composer stays where it was and the mark sits above. */}
          <div className="relative flex w-full min-w-0 flex-col pb-[calc(6dvh+6.75rem)]">
            {/* suijin: the hero's centre is a quote — no mark, no wordmark (operator 2026-11-28:
                "no more sui, just a big hero in the middle… a quote from a bank of 50") */}
            <header data-suijin-home-brand="" className="mb-10 flex items-center justify-center px-4">
              <h1 className="max-w-[21ch] text-balance text-center font-sans text-[2.17rem] font-semibold leading-[1.12] tracking-[-0.03em] text-foreground sm:text-[2.5rem]">
                {heroQuote()}
              </h1>
            </header>

            {/* 0's context row: plain-text selectors above the composer */}
            <div className="flex min-h-8 min-w-0 items-center justify-between gap-3 pb-1.5 pl-4 pr-4 text-muted-foreground">
              <div className="flex min-w-0 flex-1 items-center gap-3">
                <ContextSelector label="Start a" value={kind} options={KINDS} onChange={chooseKind} disabled={closed} />
                {isEngagement && (
                  <ContextSelector label="Mode" value={mode} options={MODES} onChange={chooseMode} disabled={closed} />
                )}
              </div>
              {needsScope && (
                <span role="status" className="shrink-0 text-xs text-warning">
                  Pentest needs a scope document — attach one with +
                </span>
              )}
            </div>

            {/* 0's composer card */}
            <div
              onDrop={onDrop}
              onDragOver={(event) => {
                event.preventDefault();
                if (!dragging) setDragging(true);
              }}
              onDragEnter={(event) => {
                event.preventDefault();
                setDragging(true);
              }}
              onDragLeave={(event) => {
                if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
              }}
              data-dragging={dragging || undefined}
              className="@container/composer relative flex flex-col rounded-[var(--radius-card,8px)] bg-card p-4 shadow-[var(--shadow-composer)]"
            >
              <span
                aria-hidden="true"
                className="pointer-events-none absolute inset-0 rounded-[inherit] border-[0.5px] border-transparent [background:linear-gradient(180deg,var(--border-2),var(--border-1))] [mask:linear-gradient(#000,#000)_padding-box_exclude,linear-gradient(#000,#000)_border-box]"
              />
              {dragging && (
                <div
                  role="status"
                  className="pointer-events-none absolute inset-0 z-40 flex items-center justify-center rounded-[inherit] border border-primary bg-card/90 text-[13px] font-[450] text-foreground"
                >
                  <FileText aria-hidden="true" strokeWidth={1.5} className="mr-2 size-3.5 text-primary-ink" />
                  Drop files to attach
                </div>
              )}
              {files.length > 0 && (
                <div aria-label="Attached files" className="relative mb-3 flex min-w-0 flex-wrap gap-1.5">
                  {files.map((file, index) => (
                    <span
                      key={`${file.name}-${index}`}
                      className="inline-flex max-w-64 min-w-0 items-center gap-1.5 rounded-md border-[0.5px] border-border-2 bg-secondary/40 py-1 pl-2 pr-1 text-xs text-muted-foreground-1"
                    >
                      <FileText aria-hidden="true" strokeWidth={1.5} className="size-3.5 shrink-0 text-icon-muted" />
                      <span className="truncate">{file.name}</span>
                      <button
                        type="button"
                        aria-label={`Remove ${file.name}`}
                        disabled={closed}
                        onClick={() => setFiles((currentFiles) => currentFiles.filter((_, position) => position !== index))}
                        className="inline-flex size-5 shrink-0 items-center justify-center rounded outline-none transition-colors hover:bg-secondary hover:text-foreground focus-visible:outline-ring-inset disabled:opacity-40"
                      >
                        <X aria-hidden="true" className="size-3" strokeWidth={1.5} />
                      </button>
                    </span>
                  ))}
                </div>
              )}
              <div className="relative">
                <textarea
                  data-composer-textarea=""
                  data-suijin-home-textarea=""
                  autoFocus
                  rows={4}
                  autoComplete="off"
                  data-1p-ignore
                  data-lpignore="true"
                  ref={textarea}
                  aria-label={isEngagement ? "What should we hack today?" : "Ask Suijin anything"}
                  className="block w-full resize-none overscroll-contain scroll-fade-y bg-transparent p-1 text-[16px] font-[450] leading-[1.35] tracking-[-0.014em] [--sf-size:32px] outline-none focus:outline-none focus-visible:outline-none supports-[animation-timeline:scroll()]:[scrollbar-width:none] placeholder:text-muted-foreground/60"
                  style={{ minHeight: MIN_COMPOSER_HEIGHT, maxHeight: MAX_COMPOSER_HEIGHT }}
                  value={draft}
                  disabled={closed}
                  onChange={(event) => {
                    setDraft(event.target.value.slice(0, HERO_MAX_TEXT));
                    setNotice(null);
                  }}
                  onKeyDown={onKeyDown}
                />
                {!draft && !closed && (
                  <span
                    aria-hidden="true"
                    className="pointer-events-none absolute left-1 top-1 text-[16px] font-[450] leading-[1.35] tracking-[-0.014em] text-muted-foreground"
                  >
                    {isEngagement ? "What should we hack today?" : "Ask Suijin anything"}
                    <span className="text-muted-foreground-3 @max-md/composer:hidden">{isEngagement ? ", or drop a scope file" : ", or drop a file for context"}</span>
                  </span>
                )}
              </div>

              {/* 0's controls row: + · autonomy · model · send */}
              <div className="-mx-1 -mb-1 flex items-center gap-2 pt-1">
                <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1">
                  <input
                    ref={fileInput}
                    type="file"
                    multiple
                    hidden
                    accept={ACCEPT}
                    data-suijin-home-file-input=""
                    onChange={(event) => {
                      addFiles(Array.from(event.target.files ?? []));
                      event.target.value = "";
                    }}
                  />
                  <Tooltip content="Attach files">
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      aria-label="Attach files"
                      data-suijin-home-attach=""
                      disabled={closed}
                      onClick={() => fileInput.current?.click()}
                      className="text-icon-muted"
                    >
                      <Plus className="size-4" strokeWidth={1.5} />
                    </Button>
                  </Tooltip>
                  {isEngagement && (
                    <DropdownMenu>
                      <Tooltip content="Permissions">
                        <DropdownMenu.Trigger aria-label="Permissions" data-suijin-home-permissions="" disabled={closed}>
                          <Button type="button" variant="ghost" size="sm" className={CONTROL_TRIGGER}>
                            <PermissionsIcon aria-hidden="true" strokeWidth={1.5} className="size-3.5 shrink-0" />
                            <span className="truncate">{(PERMISSIONS.find((option) => option.id === permissions) ?? PERMISSIONS[0]).label}</span>
                            <ChevronDown className="size-4 shrink-0 text-icon-muted" strokeWidth={1.5} />
                          </Button>
                        </DropdownMenu.Trigger>
                      </Tooltip>
                      <Choices label="Permissions" value={permissions} options={PERMISSIONS} onChange={choosePermissions} disabled={closed} />
                    </DropdownMenu>
                  )}
                  {/* READ-ONLY M1, AND A DOOR TO ITS SETTINGS (operator 2026-12-04): the chip shows what
                      Settings says and takes you to the M1/M2/M3 configuration when clicked. */}
                  <button
                    type="button"
                    data-suijin-home-model=""
                    aria-label={`Model ${modelLabel}. Open M1 M2 M3 settings.`}
                    className="inline-flex items-center gap-1.5 rounded-[var(--radius-control,8px)] px-2 py-1 text-[13px] text-muted-foreground-1 transition-colors hover:bg-muted hover:text-foreground"
                    onClick={() => onNavigate("/settings?section=conversation")}
                  >
                    {modelLabel && <ModelIcon modelId={current?.model ?? ""} providerId={current?.providerId ?? ""} className="size-4 shrink-0 text-icon-muted" />}
                    <span className="truncate">{catalogPending && !modelLabel ? "Loading" : displayName(modelLabel)}</span>
                    {modelHint && <TriangleAlert aria-hidden="true" strokeWidth={1.5} className="size-3.5 shrink-0 text-warning" />}
                  </button>
                  <DropdownMenu>
                    <Tooltip content="Effort (M1)">
                      <DropdownMenu.Trigger aria-label="Effort" disabled={closed || !current?.model || !efforts.length}>
                        <Button type="button" variant="ghost" size="sm" className={CONTROL_TRIGGER}>
                          <span className="truncate">{effort || "Effort"}</span>
                          <ChevronDown className="size-4 shrink-0 text-icon-muted" strokeWidth={1.5} />
                        </Button>
                      </DropdownMenu.Trigger>
                    </Tooltip>
                    <DropdownMenu.Content side="bottom" align="start" sideOffset={4} collisionPadding={12} className="w-40">
                      {(efforts.length ? efforts : MANUAL_EFFORTS).map((level) => (
                        /* onClick, not onSelect (beta/operator 2026-12-13): Kumo's menu item fires
                           clicks; onSelect is the DOM text-selection event and never fired, so the
                           pick died in the menu and the PATCH never left the page. */
                        <DropdownMenu.Item key={level} onClick={() => void pickEffort(level)}>
                          {level === effort ? `${level} ✓` : level}
                        </DropdownMenu.Item>
                      ))}
                      {!efforts.length && <p className="px-2 py-1.5 text-[11px] leading-4 text-muted-foreground">models.dev had no effort list for this model — pick one manually.</p>}
                    </DropdownMenu.Content>
                  </DropdownMenu>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  <span hidden={draft.length < 30000} className={`text-xs ${draft.length >= HERO_MAX_TEXT ? "text-destructive" : "text-muted-foreground"}`}>
                    {draft.length.toLocaleString()} / {HERO_MAX_TEXT.toLocaleString()}
                  </span>
                  <Tooltip content="Past chats">
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      data-suijin-home-history=""
                      onClick={openHistory}
                      className="h-8 gap-1.5 px-2 text-[13px] font-[450] text-muted-foreground-1 hover:text-foreground"
                    >
                      <History className="size-3.5" strokeWidth={1.5} />
                      <span>History</span>
                    </Button>
                  </Tooltip>
                  <Tooltip content={`${sendLabel}. Shift+Enter for a new line.`} shortcut="Enter">
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      data-suijin-home-submit=""
                      aria-label={sendLabel}
                      aria-busy={Boolean(submitting)}
                      disabled={!canSend}
                      onClick={submit}
                      className="h-8 gap-1.5 px-3 text-[13px] font-[450] border-[rgba(34,211,238,.45)] bg-black/60 text-[#22d3ee] hover:border-[#22d3ee] hover:bg-black/80 aria-expanded:bg-black/80 aria-expanded:text-[#22d3ee]"
                    >
                      {submitting ? <LoadingDots className="scale-75" /> : <span>{sendLabel}</span>}
                      <ArrowUp className="size-3.5 text-white" strokeWidth={2} />
                    </Button>
                  </Tooltip>
                </div>
              </div>
              {modelHint && (
                <p role="status" className="px-4 pt-1 text-xs text-warning">
                  {modelHint}
                </p>
              )}
            </div>

            {/* 0's suggestion row */}
            <div aria-label="Suggested prompts" className="flex w-full flex-wrap items-center justify-center gap-2 pt-5">
              {(isEngagement ? ENGAGEMENT_SUGGESTIONS : CHAT_SUGGESTIONS).map((suggestion) => {
                const Icon = suggestion.icon;
                return (
                  <Tooltip key={suggestion.label} content={suggestion.hint}>
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      data-suijin-home-suggestion={suggestion.label}
                      disabled={closed}
                      className="max-w-full bg-[var(--card)] !px-2.5" /* suijin: solid surface — the animated backdrop runs behind the row */
                      onClick={() => chooseSuggestion(suggestion.prompt, !isEngagement)}
                    >
                      <Icon aria-hidden="true" strokeWidth={1} className="shrink-0 text-icon-muted" />
                      <span className="truncate">{suggestion.label}</span>
                    </Button>
                  </Tooltip>
                );
              })}
            </div>
            {notice && (
              <p role="status" data-suijin-home-notice="" className="pt-3 text-center text-xs text-muted-foreground-1">
                {notice}
              </p>
            )}
          </div>
        </section>
      </div>
    </div>
  );
});
