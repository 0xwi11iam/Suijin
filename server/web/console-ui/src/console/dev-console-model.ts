/**
 * The dev console's pure half (operator 2026-12-13): what the command line offers as
 * you type, whether an answer is a failure, and how the history walks — out of the
 * component so node tests can pin them. The command list has ONE source: the backend's
 * own help string, parsed here.
 */

/** The command names in the backend's `commands: a | b <x> | c` help line, in order,
 *  args stripped, deduped. This is the ONE completion source — no second list. A `/`
 *  triple ("pause/resume/stop") yields its first name. */
export function parseHelpCommands(help: string): string[] {
  const body = help.split(":").slice(1).join(":");
  const seen = new Set<string>();
  const out: string[] = [];
  for (const entry of body.split("|")) {
    const name = entry.trim().split(/[\s/]+/)[0]?.trim() ?? "";
    if (name && !seen.has(name)) {
      seen.add(name);
      out.push(name);
    }
  }
  return out;
}

/** Commands the current draft could still become: the FIRST token's case-insensitive
 *  prefix matches. Once the draft has a space a verb is chosen — nothing to complete. */
export function completionsFor(draft: string, commands: readonly string[]): string[] {
  const first = draft.trim().split(/\s+/)[0]?.toLowerCase() ?? "";
  if (!first || draft.trim().includes(" ")) return [];
  return commands.filter((command) => command.toLowerCase().startsWith(first) && command.toLowerCase() !== first);
}

/** Tab's completion: the single match in full, otherwise the longest common prefix of
 *  the matches, otherwise null (nothing to do). */
export function completeDraft(draft: string, commands: readonly string[]): string | null {
  const matches = completionsFor(draft, commands);
  if (!matches.length) return null;
  if (matches.length === 1) return matches[0] ?? null;
  let prefix = matches[0] ?? "";
  for (const match of matches.slice(1)) {
    let i = 0;
    while (i < prefix.length && i < match.length && prefix[i] === match[i]) i += 1;
    prefix = prefix.slice(0, i);
  }
  return prefix.length > draft.trim().length ? prefix : null;
}

/** Enter's behavior: a strict prefix of exactly one longer command COMPLETES (the
 *  operator discovers commands without docs); anything else runs. */
export function enterAction(draft: string, commands: readonly string[]): "complete" | "run" {
  return completionsFor(draft, commands).length === 1 && !draft.trim().includes(" ") ? "complete" : "run";
}

/** Whether an answer is a failure the operator must see as one: unknown commands,
 *  usage lines, Python exceptions, refused writes, dead sessions. */
export function classifyResult(result: string): "ok" | "error" {
  const text = String(result || "");
  return /^(unknown command|usage:|no job|.* is not running|.*WRITE FAILED|([A-Za-z_]+(Error|Exception)):)/.test(text.trim())
    ? "error"
    : "ok";
}

/** The history walk's state: `cursor` -1 = "not in history"; `draft` is the in-progress
 *  text stashed on the first Up, handed back when Down leaves the history. */
export interface HistoryWalk { cursor: number; draft: string }

/** The history walk: Up moves into past commands, Down comes back; at the bottom the
 *  in-progress draft returns. The draft is CARRIED in the state, not re-read from the
 *  input: the input already holds the recalled command by the time Down runs (Beta
 *  2026-12-14: draft "ab" → Up → Down left the recalled command, not "ab"). */
export function navigateHistory(history: readonly string[], walk: HistoryWalk, direction: "up" | "down", text: string): { text: string; cursor: number; draft: string } {
  if (!history.length) return { text, cursor: -1, draft: text };
  if (direction === "up") {
    // The first Up is the only moment the typed draft is still on screen: stash it.
    const draft = walk.cursor < 0 ? text : walk.draft;
    const next = walk.cursor < 0 ? history.length - 1 : Math.max(0, walk.cursor - 1);
    return { text: history[next] ?? text, cursor: next, draft };
  }
  if (walk.cursor < 0) return { text, cursor: -1, draft: walk.draft };
  if (walk.cursor >= history.length - 1) return { text: walk.draft, cursor: -1, draft: walk.draft };
  return { text: history[walk.cursor + 1] ?? text, cursor: walk.cursor + 1, draft: walk.draft };
}
