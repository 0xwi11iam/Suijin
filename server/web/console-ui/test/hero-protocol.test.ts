import { describe, expect, it } from "vitest";
import {
  HERO_KINDS,
  HERO_MAX_FILES,
  HERO_MAX_TEXT,
  HERO_PERMISSIONS,
  isHeroKind,
  isHeroMode,
  isHeroPermissions,
} from "../src/console/hero/protocol";

describe("selector guards", () => {
  it("accept exactly the documented values and nothing else", () => {
    for (const value of HERO_PERMISSIONS) expect(isHeroPermissions(value)).toBe(true);
    expect(isHeroPermissions("root")).toBe(false);
    expect(isHeroPermissions(undefined)).toBe(false);
    expect(isHeroMode("pentest")).toBe(true);
    for (const value of ["vdp ", "VDP", "", null, 0]) expect(isHeroMode(value)).toBe(false);
    expect(HERO_KINDS).toEqual(["chat", "engagement"]);
    expect(isHeroKind("engagement")).toBe(true);
    for (const value of ["hunt", "Engagement", "", null, 0]) expect(isHeroKind(value)).toBe(false);
  });
});
