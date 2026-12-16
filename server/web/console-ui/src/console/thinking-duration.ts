/**
 * The thinking block's duration: the REAL elapsed time between two journal stamps,
 * or nothing. A missing stamp is never a number (comments lie, tests don't — the
 * old code printed an invented "0.1s" whenever the stamps were absent).
 */

/** Real elapsed seconds between the thinking start and end stamps, or null when
 *  either is missing/unparseable or the end does not follow the start. EQUAL stamps
 *  are not a span (operator 2026-12-15: a one-chunk thought has started == ended and
 *  must read plain "Thought", never a fabricated 0.0s). */
export function thinkingSeconds(started?: string, ended?: string): number | null {
  const start = Date.parse(String(started || ""));
  const end = Date.parse(String(ended || ""));
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return null;
  return (end - start) / 1000;
}

/** The label's number: one decimal under a minute, minutes beyond. */
export function fmtSeconds(seconds: number): string {
  return seconds < 60 ? `${seconds.toFixed(1)}s` : `${Math.floor(seconds / 60)}m ${(seconds % 60).toFixed(1)}s`;
}
