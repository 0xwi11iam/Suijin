/**
 * The swarm pages' pure half (operator 2026-12-16): uptime wording, CVSS bands,
 * finding rows, newest-record stamps and sparkline paths. One opinion each, shared by
 * the This Swarm page and the agent detail page, out of the components so node tests
 * pin them.
 */

/** "2h 3m", "7d 4h", "45s" — the Uptime tile's one wording. */
export function uptimeLabel(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) return "—";
  const s = Math.floor(seconds);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ${m % 60}m`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
}

export type CvssBand = "critical" | "high" | "medium" | "low" | "none";

/** The CVSS colour band: 9.0+ critical, 7.0+ high, 4.0+ medium, >0 low, none unknown. */
export function cvssBand(score: number | null | undefined): CvssBand {
  if (score === null || score === undefined || !Number.isFinite(score) || score <= 0) return "none";
  if (score >= 9) return "critical";
  if (score >= 7) return "high";
  if (score >= 4) return "medium";
  return "low";
}

/** The band's dot colour (Tailwind-independent hex so tests can pin it). */
export const CVSS_COLORS: Record<CvssBand, string> = {
  critical: "#dc2626",
  high: "#f97316",
  medium: "#eab308",
  low: "#38bdf8",
  none: "#8b8b92",
};

export interface FindingRow {
  ref: string;
  cvss: number | null;
  title: string;
  band: CvssBand;
}

/** Findings as the sketches' rows: EXP-001 · CVSS 7.4 · title, CVSS coded. */
export function findingRows(findings: readonly { id: string; title: string; severity?: string; cvss?: number | null }[]): FindingRow[] {
  return findings.map((finding, index) => {
    const cvss = typeof finding.cvss === "number" ? finding.cvss : null;
    return {
      ref: `EXP-${String(index + 1).padStart(3, "0")}`,
      cvss,
      title: finding.title,
      band: cvssBand(cvss),
    };
  });
}

/** One journal record's timestamp: `ts` is ISO on the journal path but epoch seconds
 *  on the sqlite path, so a small number is read as epoch seconds. */
export function recordStamp(record: { ts?: string | number }): string {
  const raw = record.ts;
  if (raw === undefined || raw === null || raw === "") return "";
  const text = String(raw);
  if (/^\d+(\.\d+)?$/.test(text)) {
    const epoch = Number(text);
    return new Date(epoch < 1e12 ? epoch * 1000 : epoch).toISOString();
  }
  return text;
}

/** The newest timestamp among records of a kind ("tool.call", "finding", "mesh.message"):
 *  the agent page's three stamp cards. Empty when nothing matches. */
export function lastStamp(records: readonly { kind?: string; ts?: string | number }[], kind: string): string {
  let newest = "";
  let newestMs = -Infinity;
  for (const record of records) {
    if (record.kind !== kind) continue;
    const stamp = recordStamp(record);
    const ms = Date.parse(stamp);
    if (!stamp) continue;
    if (Number.isFinite(ms) ? ms > newestMs : !newest) { newest = stamp; newestMs = Number.isFinite(ms) ? ms : newestMs; }
  }
  return newest;
}

/** An SVG polyline path for a numeric series, bounded to w×h with a little inset so the
 *  line never clips. Empty for no points; a flat series draws the mid line honestly. */
export function seriesPath(values: readonly number[], width: number, height: number): string {
  if (!values.length || width <= 0 || height <= 0) return "";
  const finite = values.map(v => (Number.isFinite(v) ? v : 0));
  const min = Math.min(...finite);
  const max = Math.max(...finite);
  const span = max - min;
  const inset = 4;
  const usableW = Math.max(1, width - inset * 2);
  const usableH = Math.max(1, height - inset * 2);
  const point = (v: number, i: number): string => {
    const x = inset + (finite.length === 1 ? usableW / 2 : (i / (finite.length - 1)) * usableW);
    // a flat series sits mid-height; otherwise larger values ride higher (SVG y grows down)
    const y = span === 0 ? height / 2 : inset + usableH - ((v - min) / span) * usableH;
    return `${x.toFixed(1)} ${y.toFixed(1)}`;
  };
  return finite.map((v, i) => `${i === 0 ? "M" : "L"} ${point(v, i)}`).join(" ");
}
