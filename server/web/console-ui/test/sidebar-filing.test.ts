/**
 * The sidebar's filing and its disambiguation line, pinned. Both were inferred from screenshots
 * before: a row reading "undefined · 6 messages" (Suijin's `idle` status is not in 0's table), and
 * a no-target run that a journey expected to see although blank sessions are hidden by design.
 */
import { describe, expect, it } from "vitest";
import { sessionFolder, sidebarChatDetails, sortSidebarChats } from "../src/console/sidebar-chat-order";
import type { SessionRailRow } from "../src/console/session-rail-order";

type Session = Extract<SessionRailRow, { kind: "live" }>["session"];

function live(id: string, title: string, extra: Partial<Session> = {}, timestamp = 1): SessionRailRow {
  return { key: id, kind: "live", timestamp, session: { id, title, status: "idle", messageCount: 6, updatedAt: "2026-11-28T00:00:00Z", ...extra } as Session } as SessionRailRow;
}

function saved(id: string, timestamp: number, extra: Record<string, unknown> = {}): SessionRailRow {
  return { key: id, kind: "saved", timestamp, session: { id, savedAt: timestamp, cwd: "/tmp", messageCount: 6, preview: "", ...extra } } as SessionRailRow;
}

describe("where a session files", () => {
  const folder = (session: Record<string, unknown>) => sessionFolder(session as never);

  it("files a chat under General when it is about no target", () => {
    expect(folder({ kind: "chat", targetKey: "", targetLabel: "" })).toMatchObject({ key: "general", label: "General", general: true });
    expect(folder({ kind: "chat", targetKey: "  " }).general).toBe(true);
  });

  it("files the chat that started an engagement in that engagement's folder", () => {
    // operator 2026-11-28: it "stayed in general instead of joining or creating a new folder"
    expect(folder({ kind: "chat", targetKey: "example program", targetLabel: "Example program" })).toEqual({
      key: "example program",
      label: "Example program",
      general: false,
    });
    expect(folder({ kind: "chat", targetKey: "shop.example", targetLabel: "shop.example" })).toMatchObject({ general: false, label: "shop.example" });
  });

  it("files a run that is not about a target under General too", () => {
    expect(folder({ kind: "engagement", targetKey: "", targetLabel: "" })).toMatchObject({ key: "general", label: "General", general: true });
    expect(folder({ kind: "engagement", targetKey: "   ", targetLabel: "" }).general).toBe(true);
  });

  it("files a run about a target under that target", () => {
    expect(folder({ kind: "engagement", targetKey: "shop.example", targetLabel: "shop.example" })).toEqual({ key: "shop.example", label: "shop.example", general: false });
    expect(folder({ kind: "engagement", targetKey: "k", target: "shop.example" }).label).toBe("shop.example");
    expect(folder({ kind: "engagement", targetKey: "k" }).label).toBe("Unsorted target");
  });
});

describe("the line that tells two same-titled chats apart", () => {
  const NOW = Date.parse("2026-12-11T12:00:00Z");
  const MINUTE = 60_000;
  const line = (rows: SessionRailRow[], key: string) => sidebarChatDetails(rows, NOW).get(key);
  const status = (value: string) => ({ status: value as Session["status"] });

  it("says nothing when a title is unique", () => {
    expect(sidebarChatDetails([live("a", "one", {}, NOW), live("b", "two", {}, NOW)], NOW).size).toBe(0);
  });

  it("dates each one from the timestamp the list is already sorted by", () => {
    const today = live("what-is-suijin-2", "What is Suijin", { messageCount: 226 }, NOW - 31 * MINUTE);
    const lastWeek = live("what-is-suijin", "What is Suijin", { messageCount: 0 }, NOW - 2 * 24 * 60 * MINUTE);
    expect(line([today, lastWeek], "what-is-suijin-2")).toBe("31m ago");
    expect(line([today, lastWeek], "what-is-suijin")).toBe("2d ago");
    // The younger row is the one nearer the top, so the two lines read the way the list reads.
    expect(sortSidebarChats([lastWeek, today], "updated").map(row => row.key)).toEqual(["what-is-suijin-2", "what-is-suijin"]);
  });

  it("leaves out the count of messages and the start of the id — neither told the two apart", () => {
    // They used to read "Ready · 226 messages · what-is-" and "Ready · 0 messages · what-is-":
    // the same state, and the same eight characters of a slug-shaped id.
    const rows = [live("what-is-suijin-2", "What is Suijin", { messageCount: 226 }, NOW - MINUTE), live("what-is-suijin", "What is Suijin", { messageCount: 0 }, NOW - 2 * MINUTE)];
    for (const detail of sidebarChatDetails(rows, NOW).values()) {
      expect(detail).not.toMatch(/message/);
      expect(detail).not.toMatch(/what-is/);
    }
  });

  it("adds the workspace when two rows share a title and a time", () => {
    const rows = [saved("a", NOW - MINUTE, { cwd: "/work/client-a" }), saved("b", NOW - MINUTE, { cwd: "/work/client-b" })];
    expect(line(rows, "a")).toBe("1m ago · client-a");
    expect(line(rows, "b")).toBe("1m ago · client-b");
  });

  it("falls back to the first ask when time and workspace match", () => {
    // The title is the summary, so the previews below are only reachable as the last tie-breaker.
    const rows = [saved("a", NOW - MINUTE, { summary: "Same chat", preview: "scan shop.example for auth bugs" }), saved("b", NOW - MINUTE, { summary: "Same chat", preview: "review the report draft" })];
    expect(line(rows, "a")).toBe("1m ago · tmp · scan shop.example for auth bugs");
    expect(line(rows, "b")).toBe("1m ago · tmp · review the report draft");
  });

  it("names the state only when it is not the resting one", () => {
    const at = NOW - 5 * MINUTE;
    const resting = [live("idle", "Use the suijin_doctor tool", status("idle"), at), live("ready", "Use the suijin_doctor tool", status("ready"), at - MINUTE)];
    expect(line(resting, "idle")).toBe("5m ago");    // Suijin's word for a session waiting for its next message
    expect(line(resting, "ready")).toBe("6m ago");
    const exceptions: Array<[string, string]> = [["working", "Running"], ["waiting", "Needs you"], ["failed", "Error"], ["cancelling", "Stopping"]];
    for (const [state, word] of exceptions) {
      expect(line([...resting, live("x", "Use the suijin_doctor tool", status(state), at)], "x")).toBe(word);
    }
  });

  it("does not date a resting row when the other row of the same title carries an exception", () => {
    const rows = [live("a", "same title", status("working"), NOW - MINUTE), live("b", "same title", {}, NOW - 2 * MINUTE)];
    expect(line(rows, "a")).toBe("Running");
    expect(line(rows, "b")).toBeUndefined();
  });

  it("shows a status nobody has a word for as it is — never 'undefined'", () => {
    const rows = [live("a", "Use the suijin_doctor tool", status("paused"), NOW), live("b", "Use the suijin_doctor tool", status(""), NOW), live("c", "Use the suijin_doctor tool", { status: undefined }, NOW - MINUTE)];
    expect(line(rows, "a")).toBe("Paused");
    expect(line(rows, "b")).toBe("just now");
    expect(line(rows, "c")).toBe("1m ago");
  });

  it("appends the id suffix when even the day bucket cannot tell two rows apart", () => {
    // The day bucket is 24h wide: same day, same folder, no target, so only the id is left.
    const rows = [live("chat-alpha-11111111", "Same title", {}, NOW - 2 * 24 * 60 * MINUTE), live("chat-beta-22222222", "Same title", {}, NOW - 2 * 24 * 60 * MINUTE)];
    expect(line(rows, "chat-alpha-11111111")).toBe("2d ago · 11111111");
    expect(line(rows, "chat-beta-22222222")).toBe("2d ago · 22222222");
  });

  it("says only the state of a row that carries no usable time", () => {
    const rows = [live("a", "Use the suijin_doctor tool", {}, 0), live("b", "Use the suijin_doctor tool", status("waiting"), Number.NaN)];
    expect(sidebarChatDetails(rows, NOW).has("a")).toBe(false);
    expect(line(rows, "b")).toBe("Needs you");
  });
});
