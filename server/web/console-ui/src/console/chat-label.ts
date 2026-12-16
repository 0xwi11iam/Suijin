/**
 * THE LEADER CHAT'S ONE DIFFERENCE FROM ANY CHAT (operator 2026-12-16): its label.
 * The leader is a normal chat in every other way (same transcript, composer,
 * attachments, send path); the backend marks it by the session id `leader-<swarm>`.
 */

const LEADER_SESSION = /^leader-(.+)$/;

/** The swarm a session is the leader of, or null for an ordinary chat. */
export function leaderSwarmOf(sessionId?: string | null): string | null {
  const match = LEADER_SESSION.exec(String(sessionId || ""));
  return match ? match[1]! : null;
}

/** What a sidebar row or thread header calls the session: "Leader" for a leader chat,
 *  the given title otherwise (empty titles fall back to the id). */
export function sessionLabel(sessionId: string | null | undefined, title?: string | null): string {
  if (leaderSwarmOf(sessionId)) return "Leader";
  return String(title || "").trim() || String(sessionId || "");
}
