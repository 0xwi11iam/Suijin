import type { ToolCallState } from "./transcript";

/** Operator ruling, 2026-11-28 (after the mockups): a tool row is white Inter text that names
 * the tool — "Used CRT.sh", "Executed Terminal". Opening it shows the coloured JSON it ran.
 * Exactly two exceptions: a CONFIRMED exploit earns a simple box, and read/wrote file's dropdown
 * shows the path of the file. Nothing else is special. */

export type ToolLabels = Record<string, string>;

function short(name: string): string {
  return name.replace(/^.*[.:/]/, "").toLowerCase();
}

/** Pack tools carry an action suffix (nmap_scan, gobuster_dir) — the row names the TOOL
 *  (official-lowercase styling: nmap, sqlmap, nikto — operator convention). */
const TOOL_SUFFIXES = new Set(["scan", "probe", "search", "check", "dir", "dns", "brute", "recon", "hunt", "grab", "fetch", "enum", "audit", "info", "lookup"]);

function plain(name: string): string {
  const parts = short(name).split("_");
  if (parts.length > 1 && TOOL_SUFFIXES.has(parts.at(-1)!)) return parts.slice(0, -1).join("_");
  return short(name);
}

/** The one row line: verb + name, white, no colour, no icons beyond the one glyph. */
export function toolRowTitle(call: Pick<ToolCallState, "name" | "arguments" | "result"> & { isRunning?: boolean; status?: string }, labels: ToolLabels): string {
  // The boundary: a call with no name (an old journal record, a malformed event) is an
  // unknown tool, not a crash.
  const name = short(typeof call.name === "string" ? call.name : "");
  // NO VERB PREFIXES (operator 2026-12-03: "never use tool call. it should always be held open…
  // show it"). The row names the call itself; the body underneath always shows the JSON and the
  // output. Status is a suffix, never a replacement for the name.
  const status = call.status ?? "";
  const title = (name && (labels[name] ?? plain(name))) || "Unknown tool";
  if (status === "Error") return `${title} — failed`;
  if (status === "Stopped") return `${title} — stopped`;
  return title;
}

/** The file tools' dropdown: the path, nothing else. */

/** The cataloguer's verdict line, parsed — only a CONFIRMED verdict gets the box. */


/** The file tools' dropdown: the path, nothing else. */
export function filePathFromCall(call: Pick<ToolCallState, "name" | "arguments" | "result">): string | undefined {
  if (!/^(read_file|read|file_read|write_file|file_write)$/.test(short(call.name))) return undefined;
  try {
    const raw = call.arguments;
    const args = JSON.parse(typeof raw === "string" && raw.trim() ? raw : "{}") as Record<string, unknown>;
    const path = args.path ?? args.file_path ?? args.filename;
    return typeof path === "string" && path.trim() ? path.trim() : undefined;
  } catch {
    return undefined;
  }
}

export function engagementCardFromResult(result: unknown): EngagementCard | null {
  // the transcript may hand the result over as raw JSON text (seen on the walk: the
  // object branch matched nothing, so the card never rendered)
  let parsed: unknown = result;
  if (typeof result === "string") {
    try { parsed = JSON.parse(result); } catch { return null; }
  }
  if (!parsed || typeof parsed !== "object") return null;
  const record = parsed as Record<string, unknown>;
  if (record.ok !== true || typeof record.path !== "string" || typeof record.title !== "string") return null;
  return {
    title: record.title,
    target: typeof record.target === "string" ? record.target : "",
    path: record.path,
  };
}

/** The cataloguer's verdict line, parsed — only a CONFIRMED verdict gets the box. */
export function exploitBoxFromResult(result: unknown): ExploitBox | undefined {
  const text = typeof result === "string" ? result : result === undefined || result === null ? "" : JSON.stringify(result);
  const m = /((?:EXP|exp)[-_\s]?\d+)\s+CONFIRMED\s*[—–-]\s*(CRITICAL|HIGH|MEDIUM|LOW|INFO(?:RMATIONAL)?)\s+CVSS\s+([\d.]+)\s*:\s*(.+?)(?:\s*\(target\s+([^)]+)\))?(?:[.\n]|$)/i.exec(text);
  if (!m) return undefined;
  return { expId: m[1]!.toUpperCase().replace(/[\s_]/g, "-"), severity: m[2]!.toUpperCase(), cvss: m[3]!, title: m[4]!.trim(), target: m[5]?.trim() };
}

export interface EngagementCard {
  title: string;
  target: string;
  path: string;
}

export interface ExploitBox { expId: string; severity: string; cvss: string; title: string; target?: string }

/** The cataloguer's verdict line, parsed — only a CONFIRMED verdict gets the box. */
