import { describe, expect, it } from "vitest";
import {
  addLane,
  agentIndex,
  defineBody,
  EMPTY_SWARM,
  formComplete,
  homeTarget,
  MAX_LANES,
  previewLines,
  removeLane,
  shadeForAgent,
  stepCount,
  type CreateSwarmState,
} from "../src/console/create-swarm/create-swarm-model";

const state = (over: Partial<CreateSwarmState> = {}): CreateSwarmState => ({ ...EMPTY_SWARM, ...over });

describe("the preview subtree", () => {
  it("always carries the target, swarm, This Swarm and Leader", () => {
    const lines = previewLines(state({ name: "exal", target: "Google" }));
    expect(lines.map(l => l.text)).toEqual(["Google", "exal", "This Swarm", "Leader"]);
  });
  it("names an unnamed swarm engagement-hexcode and files a targetless one under General", () => {
    const lines = previewLines(state());
    expect(lines[0]!.text).toBe("General");
    expect(lines[1]!.text).toBe("engagement-hexcode");
  });
  it("lists host agents then boxed agents in order with four-digit numbers", () => {
    const lines = previewLines(state({ host: 2, boxed: 2 }));
    expect(lines.slice(4).map(l => l.text)).toEqual(["agent-0001-host", "agent-0002-host", "agent-0001-box", "agent-0002-box"]);
  });
  it("is the own subtree only: no model chips, no other swarms", () => {
    const lines = previewLines(state({ host: 1, boxed: 1 }));
    expect(lines.every(l => !/glm|deepseek|zai|Other Swarm/i.test(l.text))).toBe(true);
  });
});

describe("the agent shades", () => {
  it("is deterministic: the same index always reads the same", () => {
    expect(shadeForAgent(3)).toBe(shadeForAgent(3));
  });
  it("gives neighbours different shades from the teal family", () => {
    const shades = [0, 1, 2, 3].map(shadeForAgent);
    expect(new Set(shades).size).toBe(4);
    for (const shade of shades) expect(shade).toMatch(/^#[0-9a-f]{6}$/i);
  });
  it("counts host then boxed continuously", () => {
    expect(agentIndex("host-1", { host: 3 })).toBe(0);
    expect(agentIndex("host-3", { host: 3 })).toBe(2);
    expect(agentIndex("box-1", { host: 3 })).toBe(3);
    expect(agentIndex("target", { host: 3 })).toBe(-1);
  });
});

describe("lanes", () => {
  it("adds trimmed, deduped lanes", () => {
    expect(addLane(["API"], "  api ")).toEqual(["API"]);
    expect(addLane(["API"], " Web ")).toEqual(["API", "Web"]);
  });
  it("caps at the backend's sixteen", () => {
    const full = Array.from({ length: MAX_LANES }, (_, i) => `lane${i}`);
    const refused = addLane(full, "one more");
    expect(refused).toHaveLength(MAX_LANES);
    expect(refused).toEqual(full); // refused whole, nothing appended
  });
  it("removes per row", () => {
    expect(removeLane(["API", "Web", "Mobile"], 1)).toEqual(["API", "Mobile"]);
  });
});

describe("target homing", () => {
  it("homes to the canonical name of an existing target, case-insensitively", () => {
    expect(homeTarget("google", ["Google", "Meta"])).toEqual({ value: "Google", existing: true });
  });
  it("leaves a new target exactly as typed", () => {
    expect(homeTarget("example.org", ["Google"])).toEqual({ value: "example.org", existing: false });
  });
});

describe("steppers and the Begin gate", () => {
  it("never goes below zero or above the backend's caps", () => {
    expect(stepCount(0, -1, 8)).toBe(0);
    expect(stepCount(8, 1, 8)).toBe(8);
    expect(stepCount(3, 1, 8)).toBe(4);
  });
  it("a form is complete only with a name, an agent and both models", () => {
    expect(formComplete(state())).toBe(false);
    expect(formComplete(state({ name: "exal", host: 1, m1: "zai:glm-5.3", m2: "zai:glm-5.3" }))).toBe(true);
  });
});

describe("the define request", () => {
  it("uses the existing ops_swarm_define contract and never starts", () => {
    const body = defineBody(state({ name: "exal", target: "Google", host: 2, boxed: 1, lanes: ["API"], m1: "zai:glm-5.3", m2: "zai:glm-5.3", timeLimit: "6h", spend: "30" }));
    expect(body).toMatchObject({ target: "Google", title: "exal", lanes: ["API"], host: 2, boxed: 1, start: false });
    expect((body.brain as Record<string, string>)).toMatchObject({ m1: "zai:glm-5.3", time_limit: "6h", spend_cap: "30" });
  });
});


describe("the box choice", () => {
  it("rides the define body when picked, and is absent for this host", () => {
    const base = { ...EMPTY_SWARM, name: "exal", host: 1, m1: "zai:glm-5.3", m2: "zai:glm-5.3", target: "Google" };
    expect(defineBody(base)).not.toHaveProperty("box");
    expect(defineBody({ ...base, box: "box-001" }).box).toBe("box-001");
    expect(defineBody({ ...base, box: "  " })).not.toHaveProperty("box");
  });
});
