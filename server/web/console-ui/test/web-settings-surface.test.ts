import { describe, expect, it } from "vitest";
import { settingSurface, visibleWebSetting, sharedSettingKeys } from "@/components/console-control/web-settings";

describe("web settings surface", () => {
  it("no longer manages the engagement model selector (operator 2026-12-13)", () => {
    expect(settingSurface("routing_worker_model")).toBe("unsupported");
    expect(visibleWebSetting({ key: "routing_worker_model" })).toBe(false);
  });

  it("still manages the M1/M2/M3 models and their efforts", () => {
    for (const key of ["model_1", "model_2", "model_3", "model_1_effort", "model_2_effort", "model_3_effort"]) {
      expect(visibleWebSetting({ key }), key).toBe(true);
    }
  });

  it("keeps resets on the shared keys only — the removed selector drops out", () => {
    expect(sharedSettingKeys(["routing_worker_model", "model_1", "model_1_effort"])).toEqual(["model_1", "model_1_effort"]);
  });
});
