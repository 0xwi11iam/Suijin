/**
 * Mention emphasis (plan section 5): `@agent-0001-host`, `@leader`, `@everyone` render in
 * the one teal ink. One parser, shared by the bubble renderer and the tests.
 *
 * A mention is an `@` at the start of the body or after whitespace, followed by an id
 * character run. An email address (`ops@acme.com`) is NOT a mention.
 */

export type MeshTextSegment = { text: string; mention: boolean };

const MENTION = /(^|\s)@([A-Za-z0-9][A-Za-z0-9_.-]*)/g;

/** Split a message body into plain and mention segments, preserving every character. */
export function splitMentions(body: string): MeshTextSegment[] {
  const text = typeof body === "string" ? body : "";
  const segments: MeshTextSegment[] = [];
  let cursor = 0;
  for (const match of text.matchAll(MENTION)) {
    const start = (match.index ?? 0) + match[1]!.length;
    const end = start + 1 + match[2]!.length;
    if (start > cursor) segments.push({ text: text.slice(cursor, start), mention: false });
    segments.push({ text: text.slice(start, end), mention: true });
    cursor = end;
  }
  if (cursor < text.length) segments.push({ text: text.slice(cursor), mention: false });
  return segments;
}

/** The ids a body mentions, deduped in order of appearance (`everyone` stays itself). */
export function mentionedIds(body: string): string[] {
  const ids: string[] = [];
  for (const segment of splitMentions(body)) {
    if (!segment.mention) continue;
    const id = segment.text.slice(1);
    if (!ids.includes(id)) ids.push(id);
  }
  return ids;
}
