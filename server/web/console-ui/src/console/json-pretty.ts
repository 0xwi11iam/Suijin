/**
 * JSON, made readable: find the JSON in what a tool printed, pretty-print it, colour it, and keep
 * secrets off the screen. Pure functions only — the viewer lives in ./json-view.tsx.
 */

/** Dev builds keep the reason for a guarded failure visible; production stays quiet. */
const isDev = (() => { try { return Boolean(import.meta.env?.DEV); } catch { return false; } })();

export type JsonToken =
  | { type: "key" | "string" | "number" | "boolean" | "null" | "punct" | "whitespace"; value: string };

export interface ParsedJson {
  value: unknown;
  /** Where the JSON sits in the original text, so a prefix and a trailing note can be kept. */
  start: number;
  end: number;
}

const isContainer = (value: unknown): value is Record<string, unknown> | unknown[] =>
  typeof value === "object" && value !== null && (Array.isArray(value) || Object.getPrototypeOf(value) === Object.prototype);

const tryParse = (text: string): unknown => {
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
};

/** Index of the bracket that closes the one at `open`, skipping brackets inside strings. -1 when unbalanced. */
function matchingEnd(text: string, open: number): number {
  let depth = 0;
  let inString = false;
  let escaped = false;
  for (let i = open; i < text.length; i++) {
    const char = text[i];
    if (inString) {
      if (escaped) escaped = false;
      else if (char === "\\") escaped = true;
      else if (char === '"') inString = false;
      continue;
    }
    if (char === '"') inString = true;
    else if (char === "{" || char === "[") depth++;
    else if (char === "}" || char === "]") {
      depth--;
      if (depth === 0) return i;
    }
  }
  return -1;
}

/**
 * The JSON container in `text`, wherever a tool put it: bare, in a fenced block, behind a prefix
 * such as `RESULT: `, or with a trailing note. Null when there is no JSON container — plain prose
 * and bare scalars are left exactly as they are.
 */
export function parseJsonText(text: string): ParsedJson | null {
  if (typeof text !== "string") return null;
  const leading = text.length - text.trimStart().length;
  const trimmed = text.trim();
  if (!trimmed) return null;

  const whole = tryParse(trimmed);
  if (isContainer(whole)) return { value: whole, start: leading, end: leading + trimmed.length };

  const fenced = /```(?:json)?\s*\n?([\s\S]*?)```/i.exec(trimmed);
  if (fenced) {
    const inner = fenced[1].trim();
    const value = tryParse(inner);
    if (isContainer(value)) {
      const start = leading + trimmed.indexOf(inner);
      return { value, start, end: start + inner.length };
    }
  }

  // JSON inside other text (a `RESULT:` prefix, a trailing note) counts only when the container is
  // the substance of the text. Source code is not JSON: `read("a")["rows"]` is a balanced, valid
  // array, and it turned a Python snippet into a one-item tree (2026-11-28).
  for (let i = 0; i < trimmed.length; i++) {
    if (trimmed[i] !== "{" && trimmed[i] !== "[") continue;
    const end = matchingEnd(trimmed, i);
    if (end < 0) continue;
    const inner = trimmed.slice(i, end + 1);
    if (inner.length < 12 || inner.length < trimmed.length * 0.3) continue;
    const value = tryParse(inner);
    if (isContainer(value)) return { value, start: leading + i, end: leading + end + 1 };
  }
  return null;
}

/** Containers deeper than this print a marker instead of recursing: a tool can hand over
 *  a 10,000-deep payload, and both JSON.stringify and the tree renderer would blow the
 *  stack on it. */
export const MAX_JSON_DEPTH = 64;
/** Nodes one value may print before the rest is a marker: a shared-reference DAG can
 *  expand exponentially, so depth alone is not a bound. */
const MAX_JSON_NODES = 200_000;

/**
 * JSON text for ANY value, for display: never throws. BigInts print as `10n`, a true
 * cycle as a marker (ancestors are tracked, so a merely shared reference still prints
 * in full), nesting past {@link MAX_JSON_DEPTH} and output past the node budget as
 * markers. Two-space indentation, keys in the order they were given.
 */
export function safeJsonText(value: unknown, space: number = 2): string {
  const parents = new WeakMap<object, object>();
  const depths = new WeakMap<object, number>();
  let budget = MAX_JSON_NODES;
  try {
    const text = JSON.stringify(value, function (this: unknown, _key: string, child: unknown) {
      if (typeof child === "bigint") return `${child}n`;
      if (typeof child === "object" && child !== null) {
        if (--budget < 0) return "[… output limit]";
        const holder = typeof this === "object" && this !== null ? this as object : undefined;
        const depth = (holder ? depths.get(holder) ?? 0 : 0) + 1;
        if (depth > MAX_JSON_DEPTH) return "[… depth limit]";
        for (let ancestor = holder; ancestor; ancestor = parents.get(ancestor)) {
          if (ancestor === child) return "[… circular reference]";
        }
        if (holder) parents.set(child, holder);
        depths.set(child, depth);
      }
      return child;
    }, space);
    return text === undefined ? String(value) : text;
  } catch (cause) {
    // The fallback is honest, but the reason must not vanish: a developer sees it.
    if (isDev) console.warn("[json] serialising for display failed; showing the value's string form:", cause);
    try { return String(value); } catch { return "[unserializable value]"; }
  }
}

/** Two-space indentation, keys in the order they were given. Never throws. */
export function toJsonText(value: unknown): string {
  return safeJsonText(value, 2);
}

/**
 * Splits pretty-printed JSON into colourable tokens. A string is a KEY when a colon follows it;
 * whitespace is kept as tokens so the pieces reassemble into the original text.
 */
export function tokenizeJson(source: string): JsonToken[] {
  const tokens: JsonToken[] = [];
  const isSpace = (char: string) => char === " " || char === "\n" || char === "\t" || char === "\r";
  let i = 0;
  while (i < source.length) {
    const char = source[i];
    if (char === '"') {
      let j = i + 1;
      while (j < source.length && source[j] !== '"') {
        if (source[j] === "\\") j++;
        j++;
      }
      j = Math.min(j + 1, source.length);
      let k = j;
      while (k < source.length && isSpace(source[k])) k++;
      tokens.push({ type: source[k] === ":" ? "key" : "string", value: source.slice(i, j) });
      i = j;
    } else if (char === "{" || char === "}" || char === "[" || char === "]" || char === ":" || char === ",") {
      tokens.push({ type: "punct", value: char });
      i++;
    } else if (char === "-" || char === "+" || char === "." || (char >= "0" && char <= "9")) {
      let j = i + 1;
      while (j < source.length && /[0-9eE+\-.]/.test(source[j])) j++;
      tokens.push({ type: "number", value: source.slice(i, j) });
      i = j;
    } else if (/[A-Za-z]/.test(char)) {
      let j = i + 1;
      while (j < source.length && /[A-Za-z]/.test(source[j])) j++;
      const word = source.slice(i, j);
      tokens.push({ type: word === "true" || word === "false" ? "boolean" : word === "null" ? "null" : "string", value: word });
      i = j;
    } else {
      let j = i + 1;
      while (j < source.length && isSpace(source[j])) j++;
      tokens.push({ type: "whitespace", value: source.slice(i, j) });
      i = j;
    }
  }
  return tokens;
}

/** The viewer's header line. */
export function summarizeJson(value: unknown): { kind: "object" | "array" | "scalar"; label: string } {
  if (Array.isArray(value)) return { kind: "array", label: value.length ? `${value.length} ${value.length === 1 ? "item" : "items"}` : "empty" };
  if (isContainer(value)) {
    const count = Object.keys(value).length;
    return { kind: "object", label: count ? `${count} ${count === 1 ? "key" : "keys"}` : "empty" };
  }
  return { kind: "scalar", label: value === null ? "null" : typeof value };
}

const MASK = "••••••";
/**
 * A key is a secret when its whole name, or its last `_`/`-` separated part, is a secret word:
 * `password`, `neo4j_password`, `api_key`. Words that merely contain "key" or "token" are settings
 * — `max_tokens`, `token_count`, `keyEnv`, `keyboard`, `model_key`. A bare lowercase `key` is a
 * name (a registry key such as `zai`); an upper-case or camel-case one (`KEY`, `apiKey`) is not.
 */
const SECRET_KEY =
  /^(?:.*[_-])?(?:api[-_]?key|apikey|access[-_]?token|refresh[-_]?token|id[-_]?token|auth[-_]?token|token|secret|client[-_]?secret|secret[-_]?key|password|passwd|pwd|credential|credentials|authorization|proxy[-_]?authorization|cookie|cookies|set[-_]?cookie|bearer|private[-_]?key|session[-_]?key|extraheaders|identity[-_]?headers)$/i;
const SECRET_KEY_EXACT = /^(KEY|Key)$/;
const SECRET_ENV_KEY = /^[A-Z0-9_]*(_KEY|_TOKEN|_SECRET|_PASSWORD|_PWD)$/;

/** Masks the secrets inside one string: bearer and basic headers, cookies, key=value credentials, JWTs. */
export function maskSecretText(text: string): string {
  return text
    .replace(/\b(Bearer|Basic|Token)\s+[A-Za-z0-9\-_=+.\/]{8,}/gi, `$1 ${MASK}`)
    .replace(/\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\b/g, MASK)
    .replace(/(Cookie:\s*)([^\n]+)/gi, (_match, head: string, cookie: string) =>
      head + cookie.split(/;\s*/).map((part) => /^([^=\s]+)=/.test(part) ? `${part.slice(0, part.indexOf("="))}=${MASK}` : part).join("; "))
    .replace(/\b((?:x-)?api[-_]?key|access[-_]?token|refresh[-_]?token|id[-_]?token|client[-_]?secret|secret|password|passwd|authorization)\b(["']?\s*[:=]\s*["']?)((?!(?:Bearer|Basic|Token)\b)[^\s,"'}&\]]{6,})/gi,
      (_match, name: string, glue: string) => `${name}${glue}${MASK}`)
    .replace(/\bsk-[A-Za-z0-9_-]{12,}\b/g, MASK);
}

function maskKey(name: string): boolean {
  return SECRET_KEY.test(name) || SECRET_ENV_KEY.test(name) || SECRET_KEY_EXACT.test(name);
}

/** Masking walks a copy recursively; past this depth a payload is not a document any
 *  more, and the stack is the next thing to go. Deep trees print with a marker instead. */
const MAX_MASK_DEPTH = 1000;

function maskValue(value: unknown, key: string, ancestors: WeakSet<object>, depth: number): unknown {
  if (typeof value === "string") return maskKey(key) ? MASK : maskSecretText(value);
  // Scalars pass through untouched: a bigint, symbol or function is not JSON, but the
  // viewer downstream prints it safely — masking must never be the thing that throws.
  if (typeof value !== "object" || value === null) return value;
  if (depth > MAX_MASK_DEPTH) return "[… depth limit]";
  // A true cycle (an ANCESTOR, not merely a value seen before) is cut; a shared
  // reference is copied again, because erasing its second occurrence silently
  // dropped data the operator was looking at.
  if (ancestors.has(value)) return "[… circular reference]";
  ancestors.add(value);
  try {
    if (Array.isArray(value)) return value.map((item) => maskValue(item, key, ancestors, depth + 1));
    const out: Record<string, unknown> = {};
    for (const [name, item] of Object.entries(value as Record<string, unknown>)) out[name] = maskValue(item, name, ancestors, depth + 1);
    return out;
  } finally {
    ancestors.delete(value);
  }
}

/**
 * A copy of `value` with credential-shaped KEYS masked wherever they are nested, and with the
 * secrets inside strings masked (a bearer header, a cookie, a `key=value` credential, a JWT).
 * Settings that merely contain the word "token" or "key" — `max_tokens`, `model_key`, `keyEnv` —
 * are left alone: the mask matches credential names, not substrings.
 */
export function maskSecrets<T>(value: T): T {
  return maskValue(value, "", new WeakSet<object>(), 0) as T;
}
