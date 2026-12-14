/**
 * The pure half of the composer's attachments: caps, the add/remove reducers, and the count.
 * Kept out of the React component so the rules are unit-testable without a DOM.
 */

/** One file riding a composer message: a bounded raster image data URL, or a text/code file's contents. */
export interface ComposerAttachment { id: string; kind: "image" | "text"; value: string; name: string }

/** At most ten files ride one message (operator ask, 2026-12-13). */
export const MAX_FILES = 10;
/** Total characters across one message's attachments; the per-file caps live with the file readers. */
export const MAX_TOTAL = 650_000;

/** Which files a composer takes before reading. "full" is the chat set — images and text/code.
 *  "text-only" is an engagement's inbox rule: the server's upload endpoint stores text scope
 *  documents only (console_api session_files_upload), so images are refused there. */
export type ComposerAcceptPolicy = "full" | "text-only";

/** The ONE image predicate: readComposerFile routes on it, the policy gate refuses on it.
 *  SVG is text with a text mime, so it is not an image here. */
export const isImageFile = (file: { type: string }): boolean =>
  file.type.startsWith("image/") && file.type !== "image/svg+xml";

/** The files a policy turns away, in order. */
export function refusedByPolicy(files: readonly File[], policy: ComposerAcceptPolicy): File[] {
  if (policy === "full") return [];
  return files.filter(isImageFile);
}

/** The honest refusal when a policy turns files away (the hero's engagement inbox). */
export const policyRefusalMessage = (skipped: number): string =>
  skipped === 1
    ? "That image was skipped: an engagement inbox takes text files only — the scope document must be text."
    : `${skipped} images were skipped: an engagement inbox takes text files only — the scope document must be text.`;

/** The visible counter, e.g. "3/10". */
export const attachmentCount = (attachments: readonly ComposerAttachment[], max = MAX_FILES): string => `${attachments.length}/${max}`;

/** A card's label: the base name, shortened in the middle so the extension survives.
 *  A card restored from old storage can carry no name at all — it says so, never throws. */
export function shortName(name: string, max = 24): string {
  if (typeof name !== "string") return "Attachment";
  const base = name.split(/[\\/]/).pop() || name;
  if (base.length <= max) return base;
  const dot = base.lastIndexOf(".");
  const extension = dot > 0 ? base.slice(dot) : "";
  const head = Math.max(1, max - extension.length - 1);
  return `${base.slice(0, head)}…${extension}`;
}

export const attachmentsSize = (attachments: readonly ComposerAttachment[]): number =>
  attachments.reduce((sum, item) => sum + item.value.length, 0);

/**
 * The add reducer: all-or-nothing. A batch that would cross the file cap or the total-size cap
 * leaves the row exactly as it was (same reference), so a race with a stale prop can never
 * push the row over a limit.
 */
export function addAttachments(previous: ComposerAttachment[], added: readonly ComposerAttachment[], caps: { maxFiles?: number; maxTotal?: number } = {}): ComposerAttachment[] {
  const maxFiles = caps.maxFiles ?? MAX_FILES;
  const maxTotal = caps.maxTotal ?? MAX_TOTAL;
  if (previous.length + added.length > maxFiles) return previous;
  const next = [...previous, ...added];
  if (attachmentsSize(next) > maxTotal) return previous;
  return next;
}

/** The remove reducer: drops one card by id; an unknown id is a no-op (a new array either way). */
export const removeAttachment = (previous: readonly ComposerAttachment[], id: string): ComposerAttachment[] =>
  previous.filter(item => item.id !== id);

/** The file content behind a text attachment, without the reader's `name\n` prefix — consumers
 *  that store the file itself (the engagement inbox) want the bytes, not the label. */
export const attachmentFileContent = (attachment: ComposerAttachment): string => {
  if (attachment.kind !== "text") return attachment.value;
  const prefix = `${attachment.name}\n`;
  return attachment.value.startsWith(prefix) ? attachment.value.slice(prefix.length) : attachment.value;
};

/* ── the one intake (operator 2026-12-13): what a paste or drop actually carried ─────────── */

/** Structural DataTransfer/ClipboardData: the real browser objects satisfy it, and node-env
 *  tests can synthesize it. */
export interface IntakePayload {
  files?: ArrayLike<File>;
  items?: ArrayLike<{ kind: string; type: string; getAsFile?: () => File | null }>;
  types?: ArrayLike<string>;
  getData?: (type: string) => string;
}

export type IntakePlan =
  | { action: "add"; files: File[] }
  | { action: "refuse"; reason: string }
  /** Plain text and links: the textarea keeps its default, nothing is swallowed. */
  | { action: "text" };

/** `text/uri-list` body → urls: `#comments` stripped, blanks dropped, order kept. */
export const parseUriList = (raw: string): string[] =>
  raw.split(/\r?\n/).map((line) => line.replace(/#.*$/, "").trim()).filter(Boolean);

const fileUriName = (uri: string): string => {
  try {
    return decodeURIComponent(new URL(uri).pathname.split("/").filter(Boolean).pop() || "the file");
  } catch {
    return uri;
  }
};

/** The file:// refusal: names the files AND the browser limitation (requirement: every refusal
 *  says exactly why). Never fetched — every browser blocks file:// fetch, so an attempt could
 *  only ever fail. */
export const uriListRefusal = (names: readonly string[]): string => {
  const list = names.length <= 3 ? names.join(", ") : `${names.slice(0, 3).join(", ")} and ${names.length - 3} more`;
  return `${list}: the browser copied only a file reference — pages cannot read a copied file's contents. Copy what is inside the file, or drag the file in.`;
};
/** The unusable-payload refusal: the browser surfaced neither files nor a usable list. */
export const UNUSABLE_COPY_REFUSAL =
  "This browser didn't hand over the copied item's contents (it copied only a reference). Copy the file's contents as text, or drag the file in.";

/** The ONE intake path (rule 4): both composers' paste and drop ask this, then act on the
 *  plan. Order: files → items-with-kind-file → uri-list → text → unusable → silent. */
export function intakeFromTransfer(payload: IntakePayload): IntakePlan {
  const files = payload.files ? Array.from(payload.files) : [];
  if (files.length) return { action: "add", files };
  const items = payload.items ? Array.from(payload.items) : [];
  const harvested = items
    .filter((item) => item.kind === "file")
    .map((item) => item.getAsFile?.() ?? null)
    .filter((file): file is File => file !== null);
  if (harvested.length) return { action: "add", files: harvested };
  const types = payload.types ? Array.from(payload.types) : [];
  // DataTransfer.getData throws "Illegal invocation" when called unbound — keep the payload
  // as `this` (the structural fakes in tests are plain functions and don't care).
  const read = payload.getData ? (type: string) => payload.getData?.call(payload, type) ?? "" : () => "";
  if (types.includes("text/uri-list")) {
    const uris = parseUriList(read("text/uri-list"));
    const fileUris = uris.filter((uri) => /^file:/i.test(uri));
    if (fileUris.length) return { action: "refuse", reason: uriListRefusal([...new Set(fileUris.map(fileUriName))]) };
    if (uris.length) return { action: "text" };
  }
  if (types.some((type) => type.startsWith("text/"))) return { action: "text" };
  if (types.length) return { action: "refuse", reason: UNUSABLE_COPY_REFUSAL };
  return { action: "text" };
}

/* ── duplicates: dedupe, honestly (operator 2026-12-13) ──────────────────────────────────── */

const attachmentKey = (item: ComposerAttachment): string => `${item.kind}\n${item.name}\n${item.value}`;

/** Splits a read batch into fresh files and duplicates of what the row (or the batch itself)
 *  already carries. Same name + different content is NOT a duplicate. */
export function splitNew(previous: readonly ComposerAttachment[], added: readonly ComposerAttachment[]): { fresh: ComposerAttachment[]; duplicates: ComposerAttachment[] } {
  const seen = new Set(previous.map(attachmentKey));
  const fresh: ComposerAttachment[] = [];
  const duplicates: ComposerAttachment[] = [];
  for (const item of added) {
    const key = attachmentKey(item);
    if (seen.has(key)) duplicates.push(item);
    else { seen.add(key); fresh.push(item); }
  }
  return { fresh, duplicates };
}

/** The duplicate refusal: names the files (short names, up to three, then the count). */
export const duplicateMessage = (duplicates: readonly ComposerAttachment[]): string => {
  const names = [...new Set(duplicates.map((item) => shortName(item.name)))];
  const list = names.length <= 3 ? names.join(", ") : `${names.slice(0, 3).join(", ")} and ${names.length - 3} more`;
  return `${list} ${names.length === 1 ? "is" : "are"} already attached.`;
};
