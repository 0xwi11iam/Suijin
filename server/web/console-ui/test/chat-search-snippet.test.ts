import { describe, expect, it } from "vitest";
import { emphasizeSnippet } from "../src/console/chat-search-snippet";

describe("emphasizeSnippet", () => {
  it("splits the snippet into before / match / after", () => {
    expect(emphasizeSnippet("the sso-bypass worked", 4, 14)).toEqual([
      { text: "the ", match: false },
      { text: "sso-bypass", match: true },
      { text: " worked", match: false },
    ]);
  });
  it("a match at the edges keeps two segments", () => {
    expect(emphasizeSnippet("sso-bypass worked", 0, 10)).toEqual([
      { text: "sso-bypass", match: true },
      { text: " worked", match: false },
    ]);
    expect(emphasizeSnippet("worked the sso-bypass", 11, 21)).toEqual([
      { text: "worked the ", match: false },
      { text: "sso-bypass", match: true },
    ]);
  });
  it("absent offsets render the snippet plain", () => {
    expect(emphasizeSnippet("plain preview", null, null)).toEqual([{ text: "plain preview", match: false }]);
    expect(emphasizeSnippet("plain preview", undefined, undefined)).toEqual([{ text: "plain preview", match: false }]);
  });
  it("out-of-range offsets render plain, never crash", () => {
    expect(emphasizeSnippet("short", 7, 99)).toEqual([{ text: "short", match: false }]);
    expect(emphasizeSnippet("short", 3, 1)).toEqual([{ text: "short", match: false }]);
    expect(emphasizeSnippet("", 0, 3)).toEqual([]);
  });
});
