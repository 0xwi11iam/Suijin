import type { SessionRailRow } from "./session-rail-order";

import { leaderSwarmOf, sessionLabel } from "./chat-label";

export function sidebarChatTitle(row: SessionRailRow): string {
  // THE LEADER CHAT READS "Leader" / "To Swarm" (operator 2026-12-16, 2026-12-18): the
  // one label difference a leader has from an ordinary chat; everything else is a chat.
  const box = String((row.session as { box?: string }).box || "");
  const leader = sessionLabel(row.session.id, undefined, box);
  if (leaderSwarmOf(row.session.id)) return leader;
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

/** Where a session files in the sidebar. Not about a target — a question, a tool test, a chat
 * that named no host and started no engagement — files together under one folder, General, so it
 * never clutters the target folders (operator 2026-11-27). Anything about a target files with it,
 * a chat included: the chat that started an engagement sits in that engagement's folder
 * (operator 2026-11-28: it "stayed in general instead of joining or creating a new folder").
 *  The backend decides what a session is about (targetKey); this only groups. */
export function sessionFolder(session: { targetKey?: string; targetLabel?: string; target?: string; kind?: string; box?: string }): { key: string; label: string; general: boolean } {
  // A BOXED SESSION FILES UNDER ITS BOX (operator 2026-12-19): the location and the
  // folder must agree - a session stamped box-001 sat in a target folder while the
  // location read box-001. The box row owns the folder; target stays its own folder.
  const box = String(session.box || "").trim();
  if (box) return { key: `box:${box}`, label: box, general: false };
  const general = !String(session.targetKey || "").trim();
  const label = general ? "General" : String(session.targetLabel || session.target || "Unsorted target");
  return { key: general ? "general" : String(session.targetKey || label.toLowerCase()), label, general };
}
