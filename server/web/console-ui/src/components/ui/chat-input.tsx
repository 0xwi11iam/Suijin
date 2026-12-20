"use client";

import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import { ArrowUp, ChevronDown, Loader2, Paperclip } from "lucide-react";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { Tooltip } from "@/components/ui/tooltip";
import { ModelIcon } from "@/console/hero/provider-icon";
import { ModelCatalog } from "@/components/model-picker";

/** The row's quiet control: no fill, no ring of its own, the tooltip says what it does. */
const CHAT_INPUT_CONTROL = "inline-flex size-7 shrink-0 items-center justify-center rounded-[var(--radius-control)] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:opacity-50";

/** ONE LINE OF THE MODEL PICKER: a provider icon and a label. */
export interface ChatInputModelOption {
  id: string;
  label: string;
  providerId: string;
}

export interface ChatInputModel {
  providerId?: string;
  model?: string;
  label: string;
  /** The effort levels this model accepts; fewer than two means no effort control. */
  efforts: readonly string[];
  /** What the NEXT call runs with. */
  effort?: string;
  /** What the IN-FLIGHT turn runs with, when it differs from `effort`. */
  runningEffort?: string;
  options?: readonly ChatInputModelOption[];
  pending?: boolean;
  hint?: string | null;
}

export interface ChatInputProps {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  placeholder: string;
  /** Extra animated placeholder tails; one shows at a time, rotating. */
  placeholders?: readonly string[];
  /** The model + effort control on the left, right of attach. Omit to hide it. */
  model?: ChatInputModel;
  onEffortChange?: (effort: string) => void;
  onModelChange?: (option: ChatInputModelOption) => void;
  /** HERO-LINK MODE (operator 2026-12-20: the hero's model+effort row is just a link
   *  to the M1/M2/M3 configuration): set = the whole row is one click to that place,
   *  and the inline pickers do not render. The chat composers keep their pickers. */
  onModelRowClick?: () => void;
  onAttach?: () => void;
  attachDisabled?: boolean;
  /** The attach button's accessible name, when the surface's picker takes more than files. */
  attachLabel?: string;
  onPaste?: (event: React.ClipboardEvent<HTMLTextAreaElement>) => void;
  onDrop?: (event: React.DragEvent<HTMLElement>) => void;
  onDragOver?: (event: React.DragEvent<HTMLElement>) => void;
  /** Attachment cards, errors and the hidden file input. */
  attachments?: ReactNode;
  /** Busy sending: the send control shows a spinner. */
  sending?: boolean;
  disabled?: boolean;
  canSend?: boolean;
  sendLabel?: string;
  /** The stop/pause control beside send, when a turn is live. */
  trailing?: ReactNode;
  /** The slash-command (or other) popup, above the field. */
  popup?: ReactNode;
  onKeyDown?: (event: KeyboardEvent<HTMLTextAreaElement>) => boolean | void;
  textareaRef?: React.RefObject<HTMLTextAreaElement | null>;
  /** Extra data attributes for the field (surface hooks such as data-suijin-home-textarea). */
  textareaData?: Record<`data-${string}`, string>;
  /** Extra data attributes for the send control (surface hooks such as data-suijin-home-submit). */
  sendData?: Record<`data-${string}`, string>;
  className?: string;
  autoFocus?: boolean;
  ariaLabel?: string;
  maxLength?: number;
  status?: ReactNode;
}

/** Rotates the animated placeholder through its lines, one per pause. */
export function usePlaceholderRotation(count: number, paused: boolean, reduced: boolean): number {
  const [index, setIndex] = useState(0);
  useEffect(() => {
    if (count < 2 || paused || reduced) return;
    const timer = window.setInterval(() => setIndex((current) => (current + 1) % count), 3200);
    return () => window.clearInterval(timer);
  }, [count, paused, reduced]);
  return count ? index % count : 0;
}

/** EVERY EFFORT CARRIES ITS OWN LOOK (operator 2026-12-19): a colour and weight per
 *  level, so the ladder reads at a glance - climbing from quiet grey to hot red.
 *  Unknown levels (a provider's own names) get the neutral middling style. */
export const EFFORT_STYLES: Record<string, { className: string; label?: string }> = {
  off: { className: "text-muted-foreground/60 font-normal" },
  low: { className: "text-foreground font-bold" },
  medium: { className: "text-[#60a5fa] font-medium" },
  high: { className: "text-[#22d3ee] font-semibold" },
  xhigh: { className: "text-[#fbbf24] font-bold" },
  max: { className: "text-[#f87171] font-extrabold" },
  ultracode: { className: "text-[#e879f9] font-extrabold" },
};
export const effortStyle = (level?: string) => EFFORT_STYLES[String(level || "").toLowerCase()] ?? { className: "text-muted-foreground-1 font-medium" };

/** The model + effort control: provider icon and the model name open the model list,
 *  the effort opens its own ladder - the one both the hero and a chat composer carry.
 *  A surface without pickers (no options / no change handler) keeps the plain display. */
function ModelEffortControl({ model, onModelChange, onEffortChange, onRowClick }: {
  model: ChatInputModel;
  onModelChange?: (option: ChatInputModelOption) => void;
  onEffortChange?: (effort: string) => void;
  onRowClick?: () => void;
}) {
  const effortShown = model.effort || "";
  const running = model.runningEffort || effortShown;
  const options = model.options ?? [];
  const canPickModel = Boolean(onModelChange) && options.length > 0;
  const canPickEffort = Boolean(onEffortChange) && model.efforts.length > 0;
  // THE LINK MODE: the whole row is one click (the hero's door to the M1/M2/M3 config).
  if (onRowClick) return (
    <button type="button" data-chat-input-model="" aria-label="Model and effort settings"
      onClick={onRowClick}
      className="flex min-w-0 shrink-0 items-center gap-2 px-1.5 py-1 text-[13px] text-muted-foreground transition-colors hover:text-foreground">
      {model.model && <ModelIcon modelId={model.model} providerId={model.providerId ?? ""} className="size-4 shrink-0" />}
      <span data-chat-input-model-name="" className="max-w-52 truncate">{model.pending && !model.label ? "Loading" : model.label || "Model"}</span>
      {effortShown && <span data-chat-input-effort="" className={`shrink-0 whitespace-nowrap text-xs ${effortStyle(effortShown).className}`}>{effortShown}</span>}
      <ChevronDown aria-hidden="true" className="size-3 shrink-0 text-muted-foreground-3" />
    </button>
  );
  const effort = <span data-chat-input-effort="" data-running-effort={running || undefined} className={`shrink-0 whitespace-nowrap text-xs ${effortStyle(effortShown).className}`}>{effortShown}</span>;
  const modelName = <span data-chat-input-model-name="" className="max-w-52 truncate">{model.pending && !model.label ? "Loading" : model.label || "Model"}</span>;
  return (
    <div className="flex min-w-0 items-center gap-2 px-1.5 py-1 text-[13px] text-muted-foreground" data-chat-input-model="">
      {model.model && <ModelIcon modelId={model.model} providerId={model.providerId ?? ""} className="size-4 shrink-0" />}
      {canPickModel ? (
        <DropdownMenu>
          <DropdownMenu.Trigger aria-label="Model" className="flex min-w-0 shrink-0 items-center gap-1 rounded-[var(--radius-control)] hover:text-foreground">{modelName}<ChevronDown aria-hidden="true" className="size-3 shrink-0 text-muted-foreground-3" /></DropdownMenu.Trigger>
          {/* THE SAME PICKER AS SETTINGS (operator 2026-12-19): the shared ModelCatalog -
              search, the provider rail with icons, grouped rows, keyboard - never a
              second, flatter list. */}
          <DropdownMenu.Content side="top" align="start" sideOffset={4} collisionPadding={12} className="console-model-picker ui-menu-surface flex w-[min(400px,calc(100vw-24px))] min-w-0 flex-col overflow-hidden font-sans">
            <ModelCatalog
              models={options.map(option => ({ id: option.id, provider: option.providerId }))}
              selected={{ providerId: model.providerId, model: model.model }}
              onSelect={(picked) => onModelChange?.({ id: picked.id, label: picked.id, providerId: picked.provider })}
              pending={model.pending}
              emptyMessage="No models available. Connect a provider to get started."
            />
          </DropdownMenu.Content>
        </DropdownMenu>
      ) : modelName}
      {effortShown && (canPickEffort ? (
        <DropdownMenu>
          <DropdownMenu.Trigger aria-label="Effort" className={`flex shrink-0 items-center gap-1 rounded-[var(--radius-control)] text-xs hover:text-foreground ${effortStyle(effortShown).className}`}>{effortShown}<ChevronDown aria-hidden="true" className="size-3" /></DropdownMenu.Trigger>
          <DropdownMenu.Content side="top" align="start" sideOffset={4} collisionPadding={12} className="w-44">
            <DropdownMenu.Label>Effort</DropdownMenu.Label>
            {model.efforts.map(level => <DropdownMenu.Item key={level} selected={level === effortShown} onClick={() => onEffortChange?.(level)}>
              <span className={`flex-1 ${effortStyle(level).className}`}>{level}</span>
              {level === running && <span className="shrink-0 text-[10px] text-muted-foreground">running</span>}
            </DropdownMenu.Item>)}
          </DropdownMenu.Content>
        </DropdownMenu>
      ) : effort)}
    </div>
  );
}

/**
 * THE ONE CHAT INPUT (operator 2026-12-15): the HextaUI AIChatInput rebuilt for the dark
 * console. Attach · model+effort on the left, send on the right, the animated placeholder
 * over an autosizing field, and the spring on the row as it grows and shrinks. No mic.
 */
export function ChatInput({
  value, onChange, onSubmit, placeholder, placeholders = [], model, onEffortChange, onModelChange, onModelRowClick,
  onAttach, attachDisabled, attachLabel = "Attach files", onPaste, onDrop, onDragOver, attachments, sending, disabled, canSend,
  sendLabel = "Send", trailing, popup, onKeyDown, textareaRef, textareaData, sendData, className, autoFocus, ariaLabel, maxLength, status,
}: ChatInputProps) {
  const ownRef = useRef<HTMLTextAreaElement>(null);
  const textarea = textareaRef ?? ownRef;
  const reduced = useReducedMotion() ?? false;
  const lines = [placeholder, ...placeholders.filter(line => line && line !== placeholder)];
  const index = usePlaceholderRotation(lines.length, value.length > 0, reduced);
  const shown = lines[index] ?? placeholder;
  const expanded = value.length > 0 || Boolean(attachments);
  const sendDisabled = disabled || !(canSend ?? value.trim().length > 0);

  // The field autosizes with its content (a fallback for browsers without field-sizing).
  useEffect(() => {
    const node = textarea.current;
    if (!node) return;
    node.style.height = "auto";
    node.style.height = `${Math.min(Math.max(node.scrollHeight, 36), 240)}px`;
  }, [value, textarea]);

  const spring = reduced ? { duration: 0 } : { type: "spring" as const, stiffness: 420, damping: 34, mass: 0.8 };
  return (
    <div
      onDrop={onDrop}
      onDragOver={onDragOver}
      data-chat-input=""
      className={`relative flex flex-col rounded-[var(--radius-composer)] border border-white/85 bg-[var(--field-surface)] text-foreground shadow-[0_0_0_1px_rgb(255_255_255_/_4%)] ${className ?? ""}`}
    >
      {popup}
      {attachments}
      <motion.div layout transition={spring} className="relative flex min-w-0 flex-col gap-1 px-3 pb-2 pt-3">
        <div className="relative min-w-0">
          <textarea
            ref={textarea}
            rows={1}
            {...textareaData}
            autoFocus={autoFocus}
            autoComplete="off"
            data-composer-textarea=""
            data-1p-ignore
            data-lpignore="true"
            aria-label={ariaLabel ?? placeholder}
            className="block max-h-60 w-full resize-none bg-transparent p-0 text-sm leading-6 outline-none placeholder:text-transparent"
            value={value}
            disabled={disabled}
            maxLength={maxLength}
            onChange={(event) => onChange(event.target.value)}
            onPaste={onPaste}
            onKeyDown={(event) => {
              if (onKeyDown?.(event)) return;
              if (event.nativeEvent.isComposing || event.keyCode === 229) return;
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                if (!sendDisabled) onSubmit();
              }
            }}
          />
          <AnimatePresence mode="wait" initial={false}>
            {!value && (
              <motion.span
                key={shown}
                aria-hidden="true"
                data-chat-input-placeholder=""
                initial={{ opacity: 0, y: reduced ? 0 : 4 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: reduced ? 0 : -4 }}
                transition={reduced ? { duration: 0 } : { duration: 0.18 }}
                className="pointer-events-none absolute left-0 top-0 block max-w-full truncate text-sm leading-6 text-muted-foreground"
              >
                {shown}
              </motion.span>
            )}
          </AnimatePresence>
        </div>
        <motion.div layout transition={spring} className="flex min-w-0 flex-wrap items-center gap-1">
          {onAttach && <Tooltip content={attachLabel}>
            <button type="button" aria-label={attachLabel} data-chat-input-attach="" disabled={attachDisabled || disabled} onClick={onAttach} className={CHAT_INPUT_CONTROL}>
              <Paperclip aria-hidden="true" className="size-4" />
            </button>
          </Tooltip>}
          {model && <ModelEffortControl model={model} onModelChange={onModelChange} onEffortChange={onEffortChange} onRowClick={onModelRowClick} />}
          <div className="ml-auto flex shrink-0 items-center gap-1">
            {trailing}
            <Tooltip content={`${sendLabel}. Shift+Enter for a new line.`} shortcut="Enter">
              <button type="button" aria-label={sending ? "Sending message" : sendLabel} aria-busy={sending || undefined} data-chat-input-send="" {...sendData} disabled={sendDisabled} onClick={onSubmit} className="inline-flex size-7 shrink-0 items-center justify-center rounded-full border border-white/85 text-foreground transition-colors hover:bg-foreground/10 disabled:opacity-40">
                {sending ? <Loader2 aria-hidden="true" className="size-4 animate-spin" /> : <ArrowUp aria-hidden="true" className="size-4" />}
              </button>
            </Tooltip>
          </div>
        </motion.div>
        {status}
      </motion.div>
      {/* The spring only runs while the row changes size; an empty box stays one line. */}
      <span aria-hidden="true" data-chat-input-expanded={expanded || undefined} className="sr-only" />
    </div>
  );
}
