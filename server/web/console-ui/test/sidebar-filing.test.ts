/**
 * The sidebar's filing, pinned. It was inferred from screenshots before: a no-target run
 * that a journey expected to see although blank sessions are hidden by design.
 */
import { describe, expect, it } from "vitest";
import { sessionFolder } from "../src/console/sidebar-chat-order";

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

  it("files a boxed session under its box, agreeing with the location (2026-12-19)", () => {
    expect(folder({ kind: "engagement", box: "box-001", targetKey: "github", targetLabel: "GitHub" })).toEqual({ key: "box:box-001", label: "box-001", general: false });
    expect(folder({ kind: "chat", box: " box-001 ", targetKey: "" }).key).toBe("box:box-001");
    // an empty box changes nothing
    expect(folder({ kind: "engagement", box: "", targetKey: "github", targetLabel: "GitHub" }).key).toBe("github");
  });

  it("files a run about a target under that target", () => {
    expect(folder({ kind: "engagement", targetKey: "shop.example", targetLabel: "shop.example" })).toEqual({ key: "shop.example", label: "shop.example", general: false });
    expect(folder({ kind: "engagement", targetKey: "k", target: "shop.example" }).label).toBe("shop.example");
    expect(folder({ kind: "engagement", targetKey: "k" }).label).toBe("Unsorted target");
  });
});
