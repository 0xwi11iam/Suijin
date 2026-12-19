/**
 * The Starting Box screen's pure half (operator 2026-12-16): the bounded wait for a
 * summoned box to run. No fake progress: the screen says what it knows, and a box that
 * never starts (or never appears) ends in an honest error with a retry.
 */

export type BoxStartState =
  | { phase: "starting"; name: string; polls: number }
  | { phase: "running"; name: string }
  | { phase: "failed"; name: string; reason: string };

/** The poll's bounds: 2s apart, 45 polls ≈ 90s before the honest timeout. */
export const BOX_POLL_INTERVAL_MS = 2000;
export const BOX_POLL_LIMIT = 45;

/** One poll's outcome: the box's running flag when the route knows it (the backend names
 *  boxes itself, so `name` is the box's REAL name once it exists), "missing" when no box
 *  is there yet. */
export type BoxPoll = { found: true; running: boolean; name?: string } | { found: false };

/** The reducer: a running box wins; a box that exists but is not running is waited out
 *  until the limit; at the limit the reason is exact about what was actually seen.
 *  NEVER PUT A BOX'S NAME ON ANOTHER BOX'S STATE (2026-12-18): the operator's name is
 *  the label, only a poll of THAT box may promote it - a poll of some other pool member
 *  can never resolve or rename this wait. */
export function nextBoxState(state: BoxStartState, poll: BoxPoll): BoxStartState {
  if (state.phase !== "starting") return state;
  const name = (poll.found && poll.name) || state.name;
  if (poll.found && poll.running && poll.name && poll.name !== state.name) {
    // a different box running is not this box running: keep waiting for ours
    return { ...state, polls: state.polls + 1 };
  }
  if (poll.found && poll.running) return { phase: "running", name };
  const polls = state.polls + 1;
  if (polls >= BOX_POLL_LIMIT) {
    const seconds = (BOX_POLL_LIMIT * BOX_POLL_INTERVAL_MS) / 1000;
    return {
      phase: "failed",
      name,
      reason: poll.found ? `${name} exists but was not running within ${seconds}s.` : `No new box appeared within ${seconds}s.`,
    };
  }
  return { phase: "starting", name, polls };
}

/** A failed fetch is not a poll: the screen says so at once instead of pretending to wait. */
export function pollErrorState(state: BoxStartState, reason: string): BoxStartState {
  if (state.phase !== "starting") return state;
  return { phase: "failed", name: state.name, reason };
}

/** How many polls are left, for the screen's honest line. */
export function pollsLeft(state: BoxStartState): number {
  return state.phase === "starting" ? BOX_POLL_LIMIT - state.polls : 0;
}
