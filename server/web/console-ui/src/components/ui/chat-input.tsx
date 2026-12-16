"use client";

import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import { ArrowUp, ChevronDown, Loader2, Plus } from "lucide-react";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { Tooltip } from "@/components/ui/tooltip";
import { ModelIcon } from "@/components/provider-icon";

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

/** The model + effort control: provider icon, model name, then the effort. The effort
 *  shows what is running; a pick mutates the NEXT call only. */
function ModelEffortControl({ model, disabled, onEffortChange, onModelChange }: {
  model: ChatInputModel;
  disabled: boolean;
  onEffortChange?: (effort: string) => void;
  onModelChange?: (option: ChatInputModelOption) => void;
}) {
  const effortShown = model.effort || "";
  const running = model.runningEffort || effortShown;
  const effortList = model.efforts;
  const hasEffort = effortList.length > 1;
  const options = model.options ?? [];
  return (
    <div className="flex min-w-0 items-center gap-0.5" data-chat-input-model="">
      <Tooltip content={model.hint ?? "Model"}>
        <DropdownMenu>
          <DropdownMenu.Trigger aria-label={`Model: ${model.label}. Choose model.`} disabled={disabled || !options.length} className="inline-flex min-w-0 items-center gap-1.5 rounded-[var(--radius-control)] px-1.5 py-1 text-[13px] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:opacity-50">
            {model.model && <ModelIcon modelId={model.model} providerId={model.providerId ?? ""} className="size-4 shrink-0" />}
            <span data-chat-input-model-name="" className="max-w-40 truncate">{model.pending && !model.label ? "Loading" : model.label || "Model"}</span>
            <ChevronDown aria-hidden="true" className="size-3 shrink-0 opacity-60" />
          </DropdownMenu.Trigger>
          <DropdownMenu.Content side="top" align="start" sideOffset={8} collisionPadding={12} className="max-h-80 w-64 overflow-y-auto">
            {options.map(option => <DropdownMenu.Item key={`${option.providerId}:${option.id}`} onClick={() => onModelChange?.(option)}>
              <span className="flex min-w-0 items-center gap-2"><ModelIcon modelId={option.id} providerId={option.providerId} className="size-3.5 shrink-0" /><span className="truncate">{option.label}</span></span>
            </DropdownMenu.Item>)}
          </DropdownMenu.Content>
        </DropdownMenu>
      </Tooltip>
      {hasEffort && <Tooltip content={running !== effortShown ? `Running: ${running}. Next message: ${effortShown}.` : "Effort"}>
        <DropdownMenu>
          <DropdownMenu.Trigger aria-label={`Effort: ${effortShown || "default"}. Choose effort for the next message.`} data-chat-input-effort="" data-running-effort={running || undefined} disabled={disabled} className="inline-flex items-center gap-1 rounded-[var(--radius-control)] px-1.5 py-1 text-xs text-muted-foreground/85 transition-colors hover:bg-muted hover:text-foreground disabled:opacity-50">
            <span className="truncate">{effortShown || "Effort"}</span>
            <ChevronDown aria-hidden="true" className="size-3 shrink-0 opacity-60" />
          </DropdownMenu.Trigger>
          <DropdownMenu.Content side="top" align="start" sideOffset={8} collisionPadding={12} className="w-44">
            {effortList.map(level => <DropdownMenu.Item key={level} aria-current={level === effortShown ? "true" : undefined} onClick={() => onEffortChange?.(level)}>
              <span className="flex w-full items-center justify-between gap-2"><span>{level}</span>{level === running && <span className="text-[11px] text-muted-foreground">running</span>}</span>
            </DropdownMenu.Item>)}
          </DropdownMenu.Content>
        </DropdownMenu>
      </Tooltip>}
    </div>
  );
}

/**
 * THE ONE CHAT INPUT (operator 2026-12-15): the HextaUI AIChatInput rebuilt for the dark
 * console. Attach · model+effort on the left, send on the right, the animated placeholder
 * over an autosizing field, and the spring on the row as it grows and shrinks. No mic.
 */
export function ChatInput({
  value, onChange, onSubmit, placeholder, placeholders = [], model, onEffortChange, onModelChange,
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
              <Plus aria-hidden="true" className="size-4" />
            </button>
          </Tooltip>}
          {model && <ModelEffortControl model={model} disabled={Boolean(disabled)} onEffortChange={onEffortChange} onModelChange={onModelChange} />}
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
