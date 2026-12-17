/**
 * The mesh composer (plan section 5): bottom of the thread, an auto-growing textarea
 * capped in height, a send glyph, and a left "+" that attaches files to the message.
 * Enter sends, Shift+Enter is a newline. A failed send keeps the text and attachments
 * and says why — never a silent swallow.
 *
 * Attachments use the SAME machinery as the chat composers (useComposerAttachments):
 * the caps, the readers, the dedupe, the refusal sentences, the cards.
 *
 * The bottom edge carries the HandoffBeam light in the mesh's cyan: it listens while
 * you type, thinks while the message is in flight, and rests when idle.
 */
import { useRef, useState, type KeyboardEvent, type RefObject } from "react";
import { ArrowUp, Loader2, Paperclip } from "lucide-react";
import { useComposerAutosize } from "@/console/use-composer-autosize";
import { useComposerAttachments, type ComposerAttachment } from "@/console/composer-attachments";
import { HandoffBeam, type BeamPhase } from "@/components/ui/handoff-beam";

export type MeshAttachment = ComposerAttachment;

/** The one cyan ink the mesh uses for its light. */
const MESH_BEAM = ["#22d3ee"];

export function MeshComposer({ draft, onDraftChange, onSend, sending, error, disabled, attachments, onAttachmentsChange, placeholder = "Message the mesh…", inputRef }: {
  draft: string;
  onDraftChange: (value: string) => void;
  onSend: () => void;
  sending?: boolean;
  error?: string;
  disabled?: boolean;
  attachments?: ComposerAttachment[];
  onAttachmentsChange?: (update: (previous: ComposerAttachment[]) => ComposerAttachment[]) => void;
  placeholder?: string;
  inputRef?: RefObject<HTMLTextAreaElement | null>;
}) {
  const local = useRef<HTMLTextAreaElement>(null);
  const textarea = inputRef ?? local;
  // A host that does not track attachments yet still gets a working composer: it holds
  // its own row locally instead of crashing on a missing prop.
  const [ownAttachments, setOwnAttachments] = useState<ComposerAttachment[]>([]);
  const files = attachments ?? ownAttachments;
  const changeAttachments = onAttachmentsChange ?? ((update: (previous: ComposerAttachment[]) => ComposerAttachment[]) => setOwnAttachments(update));
  const attachmentUI = useComposerAttachments({ attachments: files, onChange: changeAttachments, disabled: Boolean(disabled) });
  const autosize = useComposerAutosize(textarea, draft);
  const canSend = !disabled && !sending && !attachmentUI.loading && (draft.trim().length > 0 || files.length > 0);
  const send = () => { if (canSend) onSend(); };
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      send();
    }
  };
  const phase: BeamPhase = sending ? "thinking" : draft.length > 0 || files.length > 0 ? "listening" : "idle";

  return <div className="shrink-0 px-3 pb-4 pt-1 sm:px-6">
    <HandoffBeam
      phase={phase}
      palette={MESH_BEAM}
      radius={16}
      reach={18}
      className="mx-auto w-full max-w-3xl"
    >
      {/* MATCHES THE CONSOLE COMPOSER (operator 2026-12-16): the printer bar's own
          metrics — 12px radius, white/25 hairline, near-black surface, tight vertical
          padding. The shared ChatInput is not a component (each composer carries its
          own markup), so a third copy would be duplication; matching by hand is the
          second branch of the instruction. */}
      <div data-mesh-composer="" className="flex w-full flex-col gap-1 rounded-xl border border-white/25 bg-black/70 px-3 py-1.5">
        {attachmentUI.controls}
        <div className="flex items-end gap-2">
          <button
            type="button"
            aria-label="Attach files"
            title="Attach files (text or image)"
            disabled={disabled || attachmentUI.loading}
            onClick={attachmentUI.open}
            className="grid size-8 shrink-0 place-items-center rounded-[var(--radius-control)] text-muted-foreground transition-colors hover:bg-foreground/10 hover:text-foreground disabled:cursor-default disabled:opacity-40"
          >
            <Paperclip className="size-4" aria-hidden="true" />
          </button>
          <textarea
            ref={textarea}
            data-mesh-composer-input=""
            aria-label="Message the mesh"
            value={draft}
            rows={1}
            disabled={disabled}
            placeholder={placeholder}
            onChange={event => onDraftChange(event.target.value)}
            onKeyDown={onKeyDown}
            onPaste={attachmentUI.onPaste}
            onDrop={attachmentUI.onDrop}
            onDragOver={attachmentUI.onDragOver}
            style={autosize}
            className="min-w-0 flex-1 resize-none bg-transparent py-1 text-[13.5px] leading-6 text-foreground outline-none placeholder:text-muted-foreground/60 disabled:cursor-not-allowed"
          />
          <button
            type="button"
            aria-label="Send message"
            title="Send (Enter)"
            disabled={!canSend}
            onClick={send}
            className="grid size-8 shrink-0 place-items-center rounded-[var(--radius-control)] text-primary transition-colors hover:bg-primary/10 disabled:cursor-default disabled:opacity-40"
          >
            {sending ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : <ArrowUp className="size-4" aria-hidden="true" />}
          </button>
        </div>
      </div>
    </HandoffBeam>
    {error && <p role="alert" className="mx-auto mt-2 w-full max-w-3xl text-xs text-destructive">{error}</p>}
  </div>;
}
