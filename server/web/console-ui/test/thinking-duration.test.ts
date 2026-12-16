import { describe, expect, it } from "vitest";
import { fmtSeconds, thinkingSeconds } from "../src/console/thinking-duration";

describe("thinkingSeconds", () => {
  it("measures the real span between the stamps", () => {
    expect(thinkingSeconds("2026-12-13T22:00:00.000", "2026-12-13T22:00:07.500")).toBeCloseTo(7.5, 6);
  });
  it("returns null when either stamp is missing", () => {
    expect(thinkingSeconds(undefined, "2026-12-13T22:00:07.500")).toBeNull();
    expect(thinkingSeconds("2026-12-13T22:00:00.000", undefined)).toBeNull();
    expect(thinkingSeconds("", "")).toBeNull();
  });
  it("returns null when a stamp is unparseable", () => {
    expect(thinkingSeconds("not a time", "2026-12-13T22:00:07.500")).toBeNull();
    expect(thinkingSeconds("2026-12-13T22:00:00.000", "yesterday-ish")).toBeNull();
  });
  it("returns null when the end precedes the start (clock nonsense is not a number)", () => {
    expect(thinkingSeconds("2026-12-13T22:00:07.500", "2026-12-13T22:00:00.000")).toBeNull();
  });
  it("equal stamps are no span: a one-chunk thought shows no number", () => {
    expect(thinkingSeconds("2026-12-13T22:00:00.000", "2026-12-13T22:00:00.000")).toBeNull();
  });
});

describe("fmtSeconds", () => {
  it("renders one decimal under a minute", () => {
    expect(fmtSeconds(0)).toBe("0.0s");
    expect(fmtSeconds(7.5)).toBe("7.5s");
    expect(fmtSeconds(59.94)).toBe("59.9s");
  });
  it("renders minutes beyond a minute", () => {
    expect(fmtSeconds(75.25)).toBe("1m 15.3s");
  });
});
