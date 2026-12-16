import { useRef, useState, type ClipboardEvent, type DragEvent } from "react";
import { FileCode, FileText, Paperclip, X } from "lucide-react";
import { addAttachments, attachmentCount, attachmentsSize, duplicateMessage, intakeFromTransfer, isImageFile, MAX_FILES, MAX_TOTAL, policyRefusalMessage, refusedByPolicy, removeAttachment, shortName, splitNew, type ComposerAcceptPolicy, type ComposerAttachment } from "./composer-attachment-model";
import { RenderBoundary } from "@/components/render-boundary";

export type { ComposerAttachment, ComposerAcceptPolicy } from "./composer-attachment-model";
const textExtension = /\.(txt|md|markdown|json|jsonl|csv|tsv|log|xml|html|css|js|jsx|ts|tsx|py|go|rs|java|c|h|cpp|yaml|yml|toml|ini|sh|sql|svg)$/i;
async function imageValue(file: File): Promise<string> {
  if (!/^image\/(png|jpeg|webp|gif|bmp)$/.test(file.type)) throw new Error("Use PNG, JPEG, WebP, GIF, or BMP images.");
  if (file.size > 25_000_000) throw new Error("Images must be under 25 MB.");
  const bitmap = await createImageBitmap(file);
  try {
    const scale = Math.min(1, 1600 / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale)); canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const context = canvas.getContext("2d"); if (!context) throw new Error("Image previews are unavailable in this browser.");
    context.fillStyle = "white"; context.fillRect(0, 0, canvas.width, canvas.height); context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    for (const quality of [0.82, 0.65, 0.45, 0.25]) { const value = canvas.toDataURL("image/jpeg", quality); if (value.length <= 200_000) return value; }
    const smaller = document.createElement("canvas"); smaller.width = Math.max(1, Math.round(canvas.width / 2)); smaller.height = Math.max(1, Math.round(canvas.height / 2));
    smaller.getContext("2d")!.drawImage(canvas, 0, 0, smaller.width, smaller.height);
    const value = smaller.toDataURL("image/jpeg", 0.6); if (value.length <= 200_000) return value;
    throw new Error("Image is too detailed. Try a smaller crop.");
  } finally { bitmap.close(); }
}
export async function readComposerFile(file: File): Promise<ComposerAttachment> {
  let kind: ComposerAttachment["kind"], value: string;
  if (isImageFile(file)) { kind = "image"; value = await imageValue(file); }
  else {
    if (!(file.type.startsWith("text/") || /^(application\/(json|xml|javascript))$/.test(file.type) || textExtension.test(file.name))) throw new Error("This file type isn't supported. Attach an image or a text/code file.");
    if (file.size > 64_000) throw new Error("Text files must be under 64 KB.");
    const bytes = await file.arrayBuffer();
    try { value = new TextDecoder("utf-8", { fatal: true }).decode(bytes); } catch { throw new Error("Text files must use UTF-8 encoding."); }
    if (/[\x00-\x08\x0e-\x1f]/.test(value)) throw new Error("This file contains binary data; attach a text file instead.");
    kind = "text"; value = `${file.name}\n${value}`;
  }
  return { id: crypto.randomUUID(), kind, value, name: file.name || "Pasted image" };
}
const codeExtension = /\.(json|jsonl|csv|tsv|xml|html|css|js|jsx|ts|tsx|py|go|rs|java|c|h|cpp|yaml|yml|toml|ini|sh|sql)$/i;
/** A card's icon: the image thumbnail is the picture itself; text files get their kind's glyph. */
const cardIcon = (item: ComposerAttachment) => item.kind === "image" ? null : codeExtension.test(typeof item.name === "string" ? item.name : "") ? FileCode : FileText;

/** One attachment card. Every field may be missing at runtime (a draft restored from older
 *  storage): the name falls back through shortName, an image without a usable value shows
 *  its glyph instead of a broken <img>. */
function AttachmentCard({ item, disabled, onRemove }: { item: ComposerAttachment; disabled: boolean; onRemove: () => void }) {
  const name = shortName(item.name);
  const Icon = cardIcon(item);
  const imageValue = item.kind === "image" && typeof item.value === "string" && item.value ? item.value : undefined;
  return <div className="relative flex min-w-0 max-w-40 flex-1 items-center gap-1.5 rounded-[var(--radius-control)] border border-border bg-muted/40 py-1 pl-6 pr-2">
    {imageValue ? <img src={imageValue} alt={name} className="size-8 shrink-0 rounded-[var(--radius-control)] object-cover" /> : Icon ? <Icon aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" /> : null}
    <span className="truncate text-[11px] leading-4" title={name}>{name}</span>
    <button type="button" aria-label={`Remove ${name}`} className="absolute -left-1.5 -top-1.5 rounded-[var(--radius-control)] border border-border bg-background p-0.5 shadow-sm disabled:opacity-50" disabled={disabled} onClick={onRemove}><X aria-hidden="true" className="size-2.5" /></button>
  </div>;
}
export function useComposerAttachments({ attachments, onChange, disabled = false, worker = false, policy = "full", accept }: { attachments: ComposerAttachment[]; onChange: (update: (previous: ComposerAttachment[]) => ComposerAttachment[]) => void; disabled?: boolean; worker?: boolean; policy?: ComposerAcceptPolicy; accept?: string }) {
  const input = useRef<HTMLInputElement>(null);
  const pending = useRef(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const addFiles = async (files: FileList | File[]) => {
    if (disabled || pending.current) return;
    if (worker) { setError("Attachments are available in the main chat. Switch back to attach a file."); return; }
    pending.current = true; setLoading(true); setError("");
    try {
      const incoming = Array.from(files);
      // THE POLICY TURNS FILES AWAY BEFORE READING (one opinion, composer-attachment-model):
      // an engagement's inbox takes text only, so images are skipped with the reason, not a
      // reader error after the fact.
      const turnedAway = refusedByPolicy(incoming, policy);
      const chosen = incoming.filter(file => !turnedAway.includes(file));
      if (turnedAway.length && !chosen.length) throw new Error(policyRefusalMessage(turnedAway.length));
      if (chosen.length + attachments.length > MAX_FILES) throw new Error(`Attach up to ${MAX_FILES} files per message.`);
      const added = await Promise.all(chosen.map(readComposerFile));
      // THE SAME FILE TWICE DEDUPES, HONESTLY (operator 2026-12-13): identical content is
      // refused with its name, not counted twice; different content under one name attaches.
      const { fresh, duplicates } = splitNew(attachments, added);
      if (fresh.length && attachmentsSize([...attachments, ...fresh]) > MAX_TOTAL) throw new Error("These attachments are too large together. Remove a file or use smaller images.");
      if (fresh.length) onChange(previous => addAttachments(previous, fresh));
      if (duplicates.length) setError(duplicateMessage(duplicates));
      if (turnedAway.length) setError(policyRefusalMessage(turnedAway.length));
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Couldn't read this file."); }
    finally { pending.current = false; setLoading(false); }
  };
  // THE ONE INTAKE (composer-attachment-model, rule 4): paste and drop ask the same
  // question — files attach, file:// uri-lists and unusable copies refuse with the exact
  // reason, and plain text (links, typed paths) is never swallowed: the default runs.
  const onPaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    const plan = intakeFromTransfer(event.clipboardData);
    if (plan.action === "add") { event.preventDefault(); void addFiles(plan.files); }
    else if (plan.action === "refuse") { event.preventDefault(); setError(plan.reason); }
  };
  const onDrop = (event: DragEvent<HTMLElement>) => {
    const plan = intakeFromTransfer(event.dataTransfer);
    if (plan.action === "add") { event.preventDefault(); void addFiles(plan.files); }
    else if (plan.action === "refuse") { event.preventDefault(); setError(plan.reason); }
  };
  const onDragOver = (event: DragEvent<HTMLElement>) => { if (event.dataTransfer.types.includes("Files")) event.preventDefault(); };
  // THE ONE ATTACH AFFORDANCE (operator 2026-12-16: "make it a paperclip attach button"):
  // every composer renders `attach` instead of drawing its own + / paperclip.
  const attach = <button
    type="button"
    aria-label="Attach files"
    title="Attach files (text or image)"
    data-attach-affordance=""
    disabled={disabled || loading}
    onClick={() => input.current?.click()}
    className="grid size-8 shrink-0 place-items-center rounded-[var(--radius-control)] text-muted-foreground transition-colors hover:bg-foreground/10 hover:text-foreground disabled:cursor-default disabled:opacity-40"
  >
    <Paperclip className="size-4" aria-hidden="true" />
  </button>;
  return { loading, addFiles, onPaste, onDrop, onDragOver, count: attachmentCount(attachments), maxFiles: MAX_FILES, attach, open: () => input.current?.click(), controls: <>
    <input ref={input} type="file" multiple hidden aria-label="Attach images or text files" accept={accept} disabled={disabled || loading} onChange={event => { if (event.target.files) void addFiles(event.target.files); event.target.value = ""; }} />
    {/* THE ROW SITS AT THE TOP OF THE INPUT BOX (operator 2026-12-13): small cards, the cross at the
        TOP-LEFT of each, wrapping, with a live count. An empty row renders nothing. */}
    {attachments.length > 0 && <div className="flex flex-wrap items-start gap-2 px-1 pb-2" aria-label="Attached files">
      {/* A malformed card (an old stored draft with no mime or name) is one bad card, never
          a dead composer: the boundary draws its card and the row keeps working. */}
      {attachments.map(item => <RenderBoundary key={item.id} label="Attachment" compact className="max-w-40">
        <AttachmentCard item={item} disabled={disabled} onRemove={() => onChange(previous => removeAttachment(previous, item.id))} />
      </RenderBoundary>)}
      <span aria-label={`${attachments.length} of ${MAX_FILES} files attached`} className="self-center pl-1 text-[11px] tabular-nums text-muted-foreground">{attachmentCount(attachments)}</span>
    </div>}
    {loading && <p role="status" className="px-1 pb-2 text-xs text-muted-foreground">Preparing attachments…</p>}
    {error && <p role="alert" className="px-1 pb-2 text-xs text-destructive">{error}</p>}
  </> };
}
