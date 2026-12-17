import { describe, expect, it } from "vitest";
import { applyEvents, type Block, type PrinterEvent } from "../src/console/printer-blocks";
import { thinkingSeconds } from "../src/console/thinking-duration";

/** The transcript the printer actually draws, from a journal in order. */
const reduce = (events: PrinterEvent[]): Block[] => applyEvents([], events);

const thoughts = (blocks: Block[]) => blocks.filter((b): b is Extract<Block, { kind: "thinking" }> => b.kind === "thinking");
const errors = (blocks: Block[]) => blocks.filter((b): b is Extract<Block, { kind: "error" }> => b.kind === "error");

const delta = (text: string, at: string): PrinterEvent => ({ type: "reasoning-delta", text, occurredAt: at });
const record = (text: string, started: string, ended: string): PrinterEvent => ({
  type: "reasoning-delta",
  text,
  occurredAt: ended,
  started,
  ended,
});
const retry = (text: string): PrinterEvent => ({ type: "error", message: text, retry: true });

describe("a thought's duration is the real span", () => {
  it("two deltas seconds apart measure first to last", () => {
    const [thought] = thoughts(reduce([delta("first ", "2026-12-15T10:00:00.000Z"), delta("second", "2026-12-15T10:00:04.500Z")]));
    expect(thinkingSeconds(thought.started, thought.ended)).toBeCloseTo(4.5, 6);
  });

  it("a one-chunk thought shows no number", () => {
    const [thought] = thoughts(reduce([delta("all at once", "2026-12-15T10:00:00.000Z")]));
    expect(thinkingSeconds(thought.started, thought.ended)).toBeNull();
  });

  it("a one-chunk thought takes the record's stamps when it has them", () => {
    const [thought] = thoughts(reduce([record("all at once", "2026-12-15T10:00:00.000Z", "2026-12-15T10:00:03.200Z")]));
    expect(thinkingSeconds(thought.started, thought.ended)).toBeCloseTo(3.2, 6);
  });

  it("a second thought never extends the first", () => {
    const blocks = reduce([
      delta("one ", "2026-12-15T10:00:00.000Z"),
      delta("done", "2026-12-15T10:00:02.000Z"),
      record("one done", "2026-12-15T10:00:00.000Z", "2026-12-15T10:00:02.000Z"),
      delta("two", "2026-12-15T10:00:30.000Z"),
    ]);
    const [first, second] = thoughts(blocks);
    expect(thinkingSeconds(first.started, first.ended)).toBeCloseTo(2, 6);
    expect(second.text).toBe("two");
  });

  it("a record with only an end stamp keeps no live approximation of the start", () => {
    const blocks = reduce([
      delta("one ", "2026-12-15T10:00:00.000Z"),
      delta("done", "2026-12-15T10:00:02.000Z"),
      { type: "reasoning-delta", text: "one done", occurredAt: "2026-12-15T10:00:02.100Z", ended: "2026-12-15T10:00:02.100Z" },
    ]);
    expect(thinkingSeconds(thoughts(blocks)[0].started, thoughts(blocks)[0].ended)).toBeNull();
  });

  it("the record re-delivers once: its stamps win and its text never doubles", () => {
    const blocks = reduce([
      delta("look ", "2026-12-15T10:00:00.000Z"),
      delta("it up", "2026-12-15T10:00:01.000Z"),
      record("look it up", "2026-12-15T10:00:00.100Z", "2026-12-15T10:00:05.000Z"),
    ]);
    expect(thoughts(blocks)).toHaveLength(1);
    expect(thoughts(blocks)[0].text).toBe("look it up");
    expect([thoughts(blocks)[0].started, thoughts(blocks)[0].ended]).toEqual(["2026-12-15T10:00:00.100Z", "2026-12-15T10:00:05.000Z"]);
  });
});

describe("one red block per failure episode", () => {
  it("three retry attempts are one block carrying the latest text", () => {
    const blocks = reduce([
      retry("attempt 1 failed — retrying in 5s"),
      retry("attempt 2 failed — retrying in 10s"),
      retry("attempt 3 failed — retrying in 10s"),
    ]);
    expect(errors(blocks)).toHaveLength(1);
    expect(errors(blocks)[0].text).toBe("attempt 3 failed — retrying in 10s");
    // the delay rides along so the card can count down LIVE between records
    expect(errors(blocks)[0].retryInSecs).toBe(10);
  });

  it("a final error after retries is one final block", () => {
    const blocks = reduce([
      retry("attempt 1 failed — retrying in 5s"),
      retry("attempt 2 failed — retrying in 10s"),
      { type: "error", message: "Error: the provider refused the call" },
    ]);
    expect(errors(blocks)).toHaveLength(1);
    expect(errors(blocks)[0].text).toBe("Error: the provider refused the call");
  });

  it("the retry block stays one block once the turn succeeds, and a later failure is a new one", () => {
    const blocks = reduce([
      retry("attempt 1 failed — retrying in 5s"),
      delta("it worked this time", "2026-12-15T10:00:06.000Z"),
      retry("attempt 1 failed — retrying in 5s"),
    ]);
    expect(errors(blocks)).toHaveLength(2);
  });

  it("a later unrelated error starts a new block", () => {
    const blocks = reduce([
      retry("attempt 1 failed — retrying in 5s"),
      { type: "tool-start", call: { id: "t1", name: "shell" } },
      { type: "error", message: "the tool crashed" },
    ]);
    expect(errors(blocks).map(b => b.text)).toEqual(["attempt 1 failed — retrying in 5s", "the tool crashed"]);
  });
});
