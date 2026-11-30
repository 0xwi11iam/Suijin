/**
 * THE SAY-BEFORE-JSON DIALECT (operator 2026-11-30): every turn reads
 * thinking (hidden) → one short spoken line → the tool block. The say event
 * renders as speech, never as the answer, and survives the reducer round-trip.
 */
import { describe, expect, it } from "vitest";
import { reduceConversation } from "../src/console/transcript";
import type { DesktopConsoleEvent } from "@0/engine/shared";

const base = {
  schemaVersion: 1 as const,
  sessionId: "say-test",
};

const event = (sequence: number, payload: Record<string, unknown>): DesktopConsoleEvent =>
  ({ ...base, sequence, occurredAt: "2026-11-30T12:00:00Z", ...payload } as DesktopConsoleEvent);

const snapshotWith = (events: DesktopConsoleEvent[]) =>
  ({ session: { id: "say-test", status: "idle" }, events, cursor: events.length, messages: [], pendingDecisions: [], queuedMessages: [], workers: [] }) as never;

describe("the say line", () => {
  it("lands between the thinking and the tool block as its own segment", () => {
    const events = [
      event(1, { type: "user", text: "check the swarm" }),
      event(2, { type: "reasoning-delta", text: "I should query the registry" }),
      event(3, { type: "say", text: "Checking the swarm…" }),
      event(4, { type: "tool-start", call: { id: "c1", name: "swarm_status", arguments: {} } }),
      event(5, { type: "tool-result", call: { id: "c1", name: "swarm_status", arguments: {} }, result: { ok: true } }),
    ];
    const turn = reduceConversation(snapshotWith(events))[0];
    expect(turn.sayLines).toEqual(["Checking the swarm…"]);
    const types = (turn.segments ?? []).map(segment => segment.type);
    expect(types).toContain("say");
    expect(types.indexOf("say")).toBeLessThan(types.indexOf("tools"));
  });

  it("never counts a say line as the answer", () => {
    const events = [
      event(1, { type: "user", text: "check" }),
      event(2, { type: "say", text: "Checking…" }),
      event(3, { type: "tool-start", call: { id: "c1", name: "t", arguments: {} } }),
      event(4, { type: "tool-result", call: { id: "c1", name: "t", arguments: {} }, result: {} }),
      event(5, { type: "assistant-delta", text: "All good." }),
    ];
    const turns = reduceConversation(snapshotWith(events));
    expect(turns[0].assistantText).toBe("All good.");
    expect(turns[0].sayLines).toEqual(["Checking…"]);
  });
});
