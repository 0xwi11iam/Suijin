import { describe, expect, it } from "vitest";
import { cvssBand, findingRows, lastStamp, seriesPath, uptimeLabel } from "../src/ops/swarm-page-model";

describe("uptimeLabel", () => {
  it("speaks in the largest two units", () => {
    expect(uptimeLabel(45)).toBe("45s");
    expect(uptimeLabel(125)).toBe("2m");
    expect(uptimeLabel(3 * 3600 + 4 * 60)).toBe("3h 4m");
    expect(uptimeLabel(7 * 86400 + 4 * 3600)).toBe("7d 4h");
  });
  it("an unknown uptime is a dash, never a zero", () => {
    expect(uptimeLabel(null)).toBe("—");
    expect(uptimeLabel(undefined)).toBe("—");
    expect(uptimeLabel(Number.NaN)).toBe("—");
    expect(uptimeLabel(-5)).toBe("—");
  });
});

describe("cvssBand", () => {
  it("bands at the standard cutoffs", () => {
    expect(cvssBand(9.8)).toBe("critical");
    expect(cvssBand(9)).toBe("critical");
    expect(cvssBand(7.4)).toBe("high");
    expect(cvssBand(4)).toBe("medium");
    expect(cvssBand(2.1)).toBe("low");
    expect(cvssBand(0)).toBe("none");
    expect(cvssBand(null)).toBe("none");
  });
});

describe("findingRows", () => {
  it("numbers rows EXP-001… and carries the band", () => {
    const rows = findingRows([
      { id: "a", title: "Unauthenticated admin panel leading to SSRF", cvss: 7.4 },
      { id: "b", title: "Header leak", severity: "low", cvss: null },
    ]);
    expect(rows[0]).toMatchObject({ ref: "EXP-001", cvss: 7.4, band: "high" });
    expect(rows[1]).toMatchObject({ ref: "EXP-002", cvss: null, band: "none" });
  });
  it("an empty list is an empty list", () => {
    expect(findingRows([])).toEqual([]);
  });
});

describe("lastStamp", () => {
  it("returns the newest timestamp of a kind", () => {
    expect(lastStamp([
      { kind: "tool.call", ts: "2026-12-04T18:03:45Z" },
      { kind: "tool.call", ts: "2026-12-04T17:00:00Z" },
      { kind: "assistant.message", ts: "2026-12-05T00:00:00Z" },
    ], "tool.call")).toBe("2026-12-04T18:03:45Z");
  });
  it("nothing of that kind is empty, never a guess", () => {
    expect(lastStamp([{ kind: "user.message", ts: "x" }], "mesh.message")).toBe("");
  });
  it("reads epoch-second stamps as the sqlite path writes them", () => {
    expect(lastStamp([{ kind: "tool.call", ts: 1733373825 }, { kind: "tool.call", ts: 1733370000 }], "tool.call"))
      .toBe(new Date(1733373825 * 1000).toISOString());
  });
});

describe("seriesPath", () => {
  it("is a valid M/L path inside the box", () => {
    const path = seriesPath([1, 5, 3, 8], 100, 40);
    expect(path.startsWith("M ")).toBe(true);
    expect((path.match(/L /g) ?? [])).toHaveLength(3);
    for (const [, x, y] of path.matchAll(/(\d+\.\d+) (\d+\.\d+)/g)) {
      expect(Number(x)).toBeGreaterThanOrEqual(0);
      expect(Number(x)).toBeLessThanOrEqual(100);
      expect(Number(y)).toBeGreaterThanOrEqual(0);
      expect(Number(y)).toBeLessThanOrEqual(40);
    }
  });
  it("a flat series sits mid-height instead of dividing by zero", () => {
    const path = seriesPath([7, 7, 7], 100, 40);
    expect(path).not.toContain("NaN");
    const ys = [...path.matchAll(/(\d+\.\d+) (\d+\.\d+)/g)].map(m => Number(m[2]));
    expect(new Set(ys)).toEqual(new Set([20]));
  });
  it("no points is no path", () => {
    expect(seriesPath([], 100, 40)).toBe("");
  });
  it("non-finite samples never poison the path", () => {
    expect(seriesPath([1, Number.NaN, 3], 100, 40)).not.toContain("NaN");
  });
});
