/**
 * The chat-search snippet's pure half (operator 2026-12-13): the endpoint returns a
 * bounded snippet with the match's offsets (never HTML); the row renders three segments
 * with the middle one emphasized. Absent or out-of-range offsets mean a plain snippet.
 */

export interface SnippetSegment {
  text: string;
  match: boolean;
}

/** The snippet split at its match: [before, MATCH, after]. Offsets that don't land
 *  inside the text (a stale page, a fallback result) render as one plain segment. */
export function emphasizeSnippet(text: string, start?: number | null, end?: number | null): SnippetSegment[] {
  const value = String(text || "");
  const s = typeof start === "number" ? start : -1;
  const e = typeof end === "number" ? end : -1;
  if (s < 0 || e <= s || e > value.length || !Number.isFinite(s) || !Number.isFinite(e)) {
    return value ? [{ text: value, match: false }] : [];
  }
  return [
    { text: value.slice(0, s), match: false },
    { text: value.slice(s, e), match: true },
    { text: value.slice(e), match: false },
  ].filter((segment) => segment.text.length > 0);
}
