import { describe, expect, it } from "vitest";
import { BOX_POLL_LIMIT, nextBoxState, pollErrorState, pollsLeft, type BoxStartState } from "../src/console/box-starting-model";

const starting = (polls = 0): BoxStartState => ({ phase: "starting", name: "box-001", polls });

describe("the starting box", () => {
  it("a running box finishes the wait", () => {
    expect(nextBoxState(starting(3), { found: true, running: true })).toEqual({ phase: "running", name: "box-001" });
  });
  it("an existing but not running box keeps waiting", () => {
    expect(nextBoxState(starting(3), { found: true, running: false })).toEqual(starting(4));
  });
  it("a missing box is waited out, not failed at once (a summon takes time to appear)", () => {
    expect(nextBoxState(starting(3), { found: false })).toEqual(starting(4));
  });
  it("the limit ends an unstarted box with the exact reason, under its real name", () => {
    const last = nextBoxState(starting(BOX_POLL_LIMIT - 1), { found: true, running: false, name: "suijin-sbx-pool-1" });
    expect(last.phase).toBe("failed");
    expect(last.phase === "failed" && last.reason).toContain("suijin-sbx-pool-1 exists but was not running");
  });
  it("the limit ends a never-appearing box with its own reason", () => {
    const last = nextBoxState(starting(BOX_POLL_LIMIT - 1), { found: false });
    expect(last.phase === "failed" && last.reason).toContain("No new box appeared");
  });
  it("the screen follows the backend's own box name once it exists", () => {
    const next = nextBoxState(starting(0), { found: true, running: false, name: "suijin-sbx-pool-9" });
    expect(next.phase === "starting" && next.name).toBe("suijin-sbx-pool-9");
  });
  it("another box running never resolves or renames this box's wait (2026-12-18)", () => {
    const next = nextBoxState(starting(3), { found: true, running: true, name: "some-other-box" });
    expect(next).toEqual(starting(4));
  });
  it("a fetch error fails at once with the route's own words", () => {
    const failed = pollErrorState(starting(2), "HTTP 500");
    expect(failed).toEqual({ phase: "failed", name: "box-001", reason: "HTTP 500" });
  });
  it("a settled state never moves again", () => {
    const running: BoxStartState = { phase: "running", name: "box-001" };
    expect(nextBoxState(running, { found: false })).toBe(running);
    expect(pollErrorState(running, "x")).toBe(running);
  });
  it("counts the polls left", () => {
    expect(pollsLeft(starting(5))).toBe(BOX_POLL_LIMIT - 5);
    expect(pollsLeft({ phase: "running", name: "box-001" })).toBe(0);
  });
});
