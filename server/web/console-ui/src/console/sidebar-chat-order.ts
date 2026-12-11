import { ago } from "@/lib/format";
import type { SessionRailRow } from "./session-rail-order";

export function sidebarChatTitle(row: SessionRailRow): string {
  return row.kind === "live" ? row.session.title || row.session.target || "Untitled chat" : row.session.summary || row.session.target || row.session.preview || "Past chat";
}

export interface SidebarChatActivity {
  timestamp: number;
  messageCount: number | undefined;
}

/** Runtime handles and save timestamps change on opening; only new messages change rank. */
export function rememberSidebarActivity(rows: SessionRailRow[], activity: Map<string, SidebarChatActivity>): SessionRailRow[] {
  return rows.map(row => {
    const previous = activity.get(row.key);
    const count = row.session.messageCount;
    const observed = row.kind === "live" ? Date.parse(row.session.updatedAt) || row.timestamp : row.timestamp;
    const timestamp = previous
      ? count !== undefined && previous.messageCount !== undefined && count > previous.messageCount
        ? Math.max(previous.timestamp, observed)
        : previous.timestamp
      : Number.isFinite(row.timestamp) ? row.timestamp : 0;
    activity.set(row.key, {
      timestamp,
      // Retain the high-water mark through shortened/resumed transcript metadata.
      messageCount: count === undefined ? previous?.messageCount : previous?.messageCount === undefined ? count : Math.max(count, previous.messageCount),
    });
    return timestamp === row.timestamp ? row : { ...row, timestamp };
  });
}

/** Sort on remembered conversation activity, never a handle's last-opened timestamp. */
export function sortSidebarChats(rows: SessionRailRow[], sort: "updated" | "name", filter = ""): SessionRailRow[] {
  const needle = filter.trim().toLocaleLowerCase();
  return rows.filter(row => !needle || sidebarChatTitle(row).toLocaleLowerCase().includes(needle)).sort((a, b) => sort === "name" ? sidebarChatTitle(a).localeCompare(sidebarChatTitle(b)) || a.key.localeCompare(b.key) : b.timestamp - a.timestamp || a.key.localeCompare(b.key));
}

/** States worth a second line: the row is not resting, so the operator may need to act.
 *  Ready is the resting state and stays silent; Suijin spells it `idle` too. */
const STATUS_WORDS: Record<string, string> = {
  working: "Running",
  waiting: "Needs you",
  failed: "Error",
  paused: "Paused",
  cancelling: "Stopping",
};

const RESTING_STATUS = new Set(["ready", "idle", "closed"]);

/** The exception word for a row, or nothing when the row is merely waiting for its next message. */
function exceptionStatus(row: SessionRailRow): string | undefined {
  if (row.kind !== "live") return undefined;
  // A status nobody has a word for is shown as it is — never as "undefined".
  const status: string = row.session.status ?? "";
  if (!status || RESTING_STATUS.has(status)) return undefined;
  return STATUS_WORDS[status] ?? status;
}

function timeLabel(row: SessionRailRow, now: number): string {
  return Number.isFinite(row.timestamp) && row.timestamp > 0 ? ago(now - row.timestamp) : "";
}

/** The workspace a chat belongs to, from data the row already carries. Live sessions carry no
 *  cwd (the backend never sends one), so they fall back to the target folder. */
function workspaceLabel(row: SessionRailRow): string {
  const cwd = row.kind === "saved" ? row.session.cwd : "";
  if (cwd) return cwd.split(/[\\/]/).filter(Boolean).pop() ?? cwd;
  return row.session.target?.trim() ?? "";
}

/** A snippet of the first ask, when the row carries one. Only a stored transcript keeps it. */
function firstAskLabel(row: SessionRailRow): string {
  const text = row.kind === "saved" ? row.session.preview : "";
  return text.trim().replace(/\s+/g, " ").slice(0, 48).trim();
}

/** The second line of a history row: an exception status, or enough to tell equal titles apart.
 *  Message counts and truncated ids are deliberately absent: two rows of the same chat read the
 *  same in both, so they added noise without disambiguating anything. */
export function sidebarChatDetails(rows: SessionRailRow[], now = Date.now()): Map<string, string> {
  const details = new Map<string, string>();
  // Rows with an exception status already differ; only the resting ones need a tie-breaker.
  const byTitle = new Map<string, SessionRailRow[]>();
  for (const row of rows) {
    const exception = exceptionStatus(row);
    if (exception) { details.set(row.key, exception); continue; }
    const title = sidebarChatTitle(row).trim().toLocaleLowerCase();
    const group = byTitle.get(title);
    if (group) group.push(row); else byTitle.set(title, [row]);
  }
  for (const group of byTitle.values()) {
    if (group.length < 2) continue;
    // Relative time first, then workspace, then the first ask: the shortest prefix that is unique.
    const chains = group.map(row => [timeLabel(row, now), workspaceLabel(row), firstAskLabel(row)].filter(Boolean));
    const labels = group.map((_, index) => {
      const chain = chains[index];
      let depth = 1;
      while (depth < chain.length && chains.some((other, otherIndex) => otherIndex !== index && other.slice(0, depth).join(" · ") === chain.slice(0, depth).join(" · "))) depth++;
      return chain.slice(0, depth).join(" · ");
    });
    group.forEach((row, index) => {
      const label = labels[index];
      // The day bucket is 24h wide, so the chain can still run out: two rows of the same day,
      // folder and target would read alike. The id suffix stays hidden unless it is truly needed.
      const collision = labels.some((other, otherIndex) => otherIndex !== index && other === label);
      const detail = collision ? [label, row.key.slice(-8)].filter(Boolean).join(" · ") : label;
      if (detail) details.set(row.key, detail);
    });
  }
  return details;
}

/** Where a session files in the sidebar. Not about a target — a question, a tool test, a chat
 * that named no host and started no engagement — files together under one folder, General, so it
 * never clutters the target folders (operator 2026-11-27). Anything about a target files with it,
 * a chat included: the chat that started an engagement sits in that engagement's folder
 * (operator 2026-11-28: it "stayed in general instead of joining or creating a new folder").
 *  The backend decides what a session is about (targetKey); this only groups. */
export function sessionFolder(session: { targetKey?: string; targetLabel?: string; target?: string; kind?: string }): { key: string; label: string; general: boolean } {
  const general = !String(session.targetKey || "").trim();
  const label = general ? "General" : String(session.targetLabel || session.target || "Unsorted target");
  return { key: general ? "general" : String(session.targetKey || label.toLowerCase()), label, general };
}
