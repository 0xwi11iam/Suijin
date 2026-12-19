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

/** What a leader chat's own swarm is called, for the label: "To Swarm" when the
 *  session was started from a box (the swarm files under banner-<box>), "Leader"
 *  otherwise. box comes from the session's own metadata (operator 2026-12-18). */
export function leaderLabel(sessionId: string | null | undefined, box?: string | null): string {
  const swarm = leaderSwarmOf(sessionId);
  if (!swarm) return "";
  return (String(box || "").trim() || swarm.startsWith("banner-")) ? "To Swarm" : "Leader";
}

/** What a sidebar row or thread header calls the session: the leader label for a
 *  leader chat, the given title otherwise (empty titles fall back to the id). */
export function sessionLabel(sessionId: string | null | undefined, title?: string | null, box?: string | null): string {
  const leader = leaderLabel(sessionId, box);
  if (leader) return leader;
  return String(title || "").trim() || String(sessionId || "");
}
