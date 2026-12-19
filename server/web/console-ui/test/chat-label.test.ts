import { describe, expect, it } from "vitest";
import { leaderSwarmOf, sessionLabel } from "../src/console/chat-label";

describe("the leader chat's label", () => {
  it("reads Leader for a leader session, whatever its stored title", () => {
    expect(sessionLabel("leader-swarm-qa-1", "Leader — QA Swarm")).toBe("Leader");
    expect(sessionLabel("leader-swarm-qa-1", "anything else")).toBe("Leader");
    expect(sessionLabel("leader-swarm-qa-1")).toBe("Leader");
  });
  it("leaves an ordinary chat its own title", () => {
    expect(sessionLabel("hello-regression", "hello regression")).toBe("hello regression");
  });
  it("falls back to the id when an ordinary chat has no title", () => {
    expect(sessionLabel("ping", "")).toBe("ping");
    expect(sessionLabel("ping", null)).toBe("ping");
  });
  it("reads To Swarm when the leader chat was started from a box (2026-12-18)", () => {
    // the box's swarm files under banner-<box>; a box on the session says so even before that
    expect(sessionLabel("leader-banner-box-001", "x")).toBe("To Swarm");
    expect(sessionLabel("leader-swarm-qa-1", "x", "box-001")).toBe("To Swarm");
    // an ordinary chat's box never changes its title
    expect(sessionLabel("hello", "hello", "box-001")).toBe("hello");
  });
  it("names the swarm behind a leader session", () => {
    expect(leaderSwarmOf("leader-swarm-qa-1")).toBe("swarm-qa-1");
    expect(leaderSwarmOf("hello-regression")).toBeNull();
    expect(leaderSwarmOf("leader-")).toBeNull();
    expect(leaderSwarmOf(undefined)).toBeNull();
  });
});
