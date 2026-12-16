import { describe, expect, it } from "vitest";
import {
  classifyResult,
  completeDraft,
  completionsFor,
  enterAction,
  helpEntries,
  inlineHint,
  jsonResult,
  navigateHistory,
  parseHelpCommands,
} from "../src/console/dev-console-model";

const HELP =
  "commands: sessions | msg <session> <text> | pause/resume/stop <session> | delete <session> | jobs | job <id> | kill <job> | agents [swarm] | findings | data <store> | scope | errors <session> | doctor | spawn <title> [target] | notify <text> | config [key] [value] | open <route> | py <expr>";
const COMMANDS = parseHelpCommands(HELP);

describe("parseHelpCommands", () => {
  it("reads the names straight off the backend's own help string", () => {
    expect(COMMANDS[0]).toBe("sessions");
    expect(COMMANDS).toContain("msg");
    expect(COMMANDS).toContain("py");
    expect(COMMANDS).toHaveLength(new Set(COMMANDS).size);
  });
  it("strips the argument placeholders", () => {
    expect(COMMANDS).not.toContain("<session>");
    expect(COMMANDS.every((command) => /^[a-z]+$/.test(command))).toBe(true);
  });
  it("collapses the pause/resume/stop triple into its first name", () => {
    expect(COMMANDS).toContain("pause");
    expect(COMMANDS).not.toContain("resume/stop");
  });
});

describe("completionsFor", () => {
  it("matches by case-insensitive prefix", () => {
    expect(completionsFor("se", COMMANDS)).toEqual(["sessions"]);
    expect(completionsFor("SE", COMMANDS)).toEqual(["sessions"]);
  });
  it("offers every match, in help order", () => {
    const matches = completionsFor("c", COMMANDS);
    expect(matches).toContain("config");
    expect(matches).not.toContain("sessions");
  });
  it("a space means the verb is chosen — nothing left to complete", () => {
    expect(completionsFor("msg ", COMMANDS)).toEqual([]);
  });
  it("an exact command or an empty draft offers nothing", () => {
    expect(completionsFor("help", COMMANDS)).toEqual([]);
    expect(completionsFor("", COMMANDS)).toEqual([]);
  });
});

describe("completeDraft", () => {
  it("completes the single match in full", () => {
    expect(completeDraft("se", COMMANDS)).toBe("sessions");
  });
  it("many matches complete to their common prefix", () => {
    expect(completeDraft("", COMMANDS)).toBeNull();
    expect(completeDraft("j", COMMANDS)).toBe("job");
  });
  it("nothing to complete stays null", () => {
    expect(completeDraft("zzz", COMMANDS)).toBeNull();
    expect(completeDraft("sessions ", COMMANDS)).toBeNull();
  });
});

describe("enterAction", () => {
  it("completes when the draft is a strict prefix of exactly one command", () => {
    expect(enterAction("se", COMMANDS)).toBe("complete");
  });
  it("runs a full command or an ambiguous prefix", () => {
    expect(enterAction("sessions", COMMANDS)).toBe("run");
    expect(enterAction("zzz", COMMANDS)).toBe("run");
    expect(enterAction("msg hi", COMMANDS)).toBe("run");
  });
});

describe("classifyResult", () => {
  it("reads results as ok", () => {
    expect(classifyResult("(no sessions)")).toBe("ok");
    expect(classifyResult("delivered to hello")).toBe("ok");
    expect(classifyResult("zai_model = 'glm-5.3' (written)")).toBe("ok");
  });
  it("reads refusals and failures as errors", () => {
    expect(classifyResult("unknown command 'sessoins' — try help")).toBe("error");
    expect(classifyResult("usage: msg <session> <text>")).toBe("error");
    expect(classifyResult("KeyError: 'swarm'")).toBe("error");
    expect(classifyResult("zai_model = 'x' (WRITE FAILED)")).toBe("error");
    expect(classifyResult("ping is not running")).toBe("error");
  });
});

describe("navigateHistory", () => {
  const history = ["help", "sessions", "doctor"];
  // The walk's state: cursor -1 = "not in history", draft = the stashed in-progress
  // text handed back at the bottom. Like the component, each call feeds the previous
  // call's state back in and the input text is whatever is on screen.
  const step = (walk: { cursor: number; draft: string }, direction: "up" | "down") =>
    navigateHistory(history, walk, direction, direction === "up" && walk.cursor < 0 ? "typed" : "");
  it("Up walks from the newest backwards", () => {
    const up = step({ cursor: -1, draft: "" }, "up");
    expect(up).toEqual({ text: "doctor", cursor: 2, draft: "typed" });
    expect(step(up, "up")).toEqual({ text: "sessions", cursor: 1, draft: "typed" });
    expect(step({ cursor: 1, draft: "typed" }, "up")).toEqual({ text: "help", cursor: 0, draft: "typed" });
  });
  it("Down comes back and hands the draft at the bottom", () => {
    expect(step({ cursor: 0, draft: "" }, "down")).toEqual({ text: "sessions", cursor: 1, draft: "" });
    expect(step({ cursor: 2, draft: "typed" }, "down")).toEqual({ text: "typed", cursor: -1, draft: "typed" });
    expect(step({ cursor: -1, draft: "typed" }, "down")).toEqual({ text: "", cursor: -1, draft: "typed" });
  });
  it("the in-progress draft survives a full round trip", () => {
    // Beta 2026-12-14: draft "ab" → Up → Down left the recalled command, not "ab".
    // The input now holds "doctor", so the walk must carry the draft itself.
    const up = navigateHistory(history, { cursor: -1, draft: "" }, "up", "ab");
    expect(up).toEqual({ text: "doctor", cursor: 2, draft: "ab" });
    expect(navigateHistory(history, up, "down", up.text)).toEqual({ text: "ab", cursor: -1, draft: "ab" });
  });
  it("the draft is stashed once, on the first Up", () => {
    let walk = navigateHistory(history, { cursor: -1, draft: "" }, "up", "ab");
    expect(walk).toEqual({ text: "doctor", cursor: 2, draft: "ab" });
    walk = navigateHistory(history, walk, "up", walk.text);
    expect(walk).toEqual({ text: "sessions", cursor: 1, draft: "ab" });
    walk = navigateHistory(history, walk, "up", walk.text);
    expect(walk).toEqual({ text: "help", cursor: 0, draft: "ab" });
    walk = navigateHistory(history, walk, "down", walk.text);
    expect(walk).toEqual({ text: "sessions", cursor: 1, draft: "ab" });
    walk = navigateHistory(history, walk, "down", walk.text);
    expect(walk).toEqual({ text: "doctor", cursor: 2, draft: "ab" });
    walk = navigateHistory(history, walk, "down", walk.text);
    expect(walk).toEqual({ text: "ab", cursor: -1, draft: "ab" });
  });
  it("an empty history is a no-op", () => {
    expect(navigateHistory([], { cursor: -1, draft: "" }, "up", "draft")).toEqual({ text: "draft", cursor: -1, draft: "draft" });
  });
});

describe("help entries with descriptions", () => {
  const DESCRIBED =
    "commands: sessions — list the chats | msg <session> <text> — deliver a message | pause/resume/stop <session> | py <expr> — backend python";
  it("keeps the usage and the backend's own description, deduped by name", () => {
    const entries = helpEntries(DESCRIBED);
    expect(entries.map(e => e.name)).toEqual(["sessions", "msg", "pause", "py"]);
    expect(entries[1]).toEqual({ name: "msg", usage: "msg <session> <text>", description: "deliver a message" });
  });
  it("a bare entry has no invented description", () => {
    expect(helpEntries(DESCRIBED).find(e => e.name === "pause")?.description).toBe("");
  });
  it("parseHelpCommands stays the names of the same list", () => {
    expect(parseHelpCommands(DESCRIBED)).toEqual(helpEntries(DESCRIBED).map(e => e.name));
  });
});

describe("inline hints while typing", () => {
  const entries = helpEntries("commands: sessions — list the chats | send <text> | scope");
  it("an empty draft gets the short tip", () => {
    expect(inlineHint("", entries).kind).toBe("tip");
  });
  it("an exact verb shows its usage line", () => {
    expect(inlineHint("sessions", entries)).toEqual({ kind: "usage", text: "sessions — list the chats" });
  });
  it("a prefix lists the matches with their descriptions", () => {
    const hint = inlineHint("se", entries);
    expect(hint.kind).toBe("list");
    expect(hint.text).toContain("sessions");
  });
  it("once arguments are typed, the hint steps back", () => {
    expect(inlineHint("send hello", entries).kind).toBe("tip");
  });
});

describe("JSON answers", () => {
  it("parses a JSON answer and prettifies it", () => {
    const got = jsonResult('{"a": 1, "b": [2]}');
    expect(got?.pretty.split("\n")).toEqual(['{', '  "a": 1,', '  "b": [', '    2', '  ]', '}']);
  });
  it("plain text is not JSON", () => {
    expect(jsonResult("(no sessions)")).toBeNull();
    expect(jsonResult("{not json")).toBeNull();
  });
});
