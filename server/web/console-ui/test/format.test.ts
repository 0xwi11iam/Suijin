import { describe, expect, it } from "vitest";
import { ago } from "../src/lib/format";

describe("ago", () => {
  it("counts in the largest unit that still says something", () => {
    expect(ago(0)).toBe("just now");
    expect(ago(4_499)).toBe("just now");
    expect(ago(45_000)).toBe("45s ago");
    expect(ago(12 * 60_000)).toBe("12m ago");
    expect(ago((3 * 60 + 4) * 60_000)).toBe("3h 4m ago");
    expect(ago(2 * 24 * 60 * 60_000)).toBe("2d ago");
  });

  it("says so when a time is ahead of now, instead of counting backwards", () => {
    expect(ago(-1)).toBe("in the future");
  });
});
