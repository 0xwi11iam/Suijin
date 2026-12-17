/**
 * The Models page's custom-provider helpers (operator 2026-12-15: "the connect
 * custom provider is completely broken"). The rules pinned here:
 *  - a typed provider name is an id: [a-z0-9_-], and its key env derives from it;
 *  - the effort list comes from the TYPED model's own metadata, resolved even
 *    when models.dev does not list the provider (the custom-provider case).
 */
import { describe, expect, it } from "vitest";

import { effortOptionsFromMeta, envNameFor, modelMetaFor, sanitizeProviderName, supportsReasoning, type DevCatalog } from "../src/lib/model-effort";

const CATALOG: DevCatalog = {
  zai: {
    models: {
      "glm-5.3-flash": { reasoning: true, reasoning_options: [{ type: "effort", values: ["low", "high", "max"] }], limit: { context: 1_000_000 } },
      "glm-4.6": { reasoning: false },
    },
  },
  anthropic: {
    models: { "claude-sonnet-5-5": { reasoning: true, reasoning_options: [{ type: "toggle" }] } },
  },
};

describe("provider name → id", () => {
  it("sanitizes to [a-z0-9_-]", () => {
    expect(sanitizeProviderName("My Stack!")).toBe("my-stack");
    expect(sanitizeProviderName("  gw.example.com/v1 ")).toBe("gw-example-com-v1");
    expect(sanitizeProviderName("a_b-c")).toBe("a_b-c");
    expect(sanitizeProviderName("")).toBe("");
  });

  it("derives the key env from the name", () => {
    expect(envNameFor("my-stack")).toBe("MY_STACK_API_KEY");
    expect(envNameFor("gw.example")).toBe("GW_EXAMPLE_API_KEY");
    // an unnamed provider invents nothing
    expect(envNameFor("")).toBe("");
    expect(envNameFor("   ")).toBe("");
  });
});

describe("model metadata for a custom provider", () => {
  it("reads the provider's own node when models.dev lists it", () => {
    expect(modelMetaFor(CATALOG, "zai", "glm-5.3-flash")?.limit?.context).toBe(1_000_000);
    expect(modelMetaFor(CATALOG, "z-ai", "glm-5.3-flash")?.limit?.context).toBe(1_000_000); // alias
  });

  it("resolves the typed model id across the catalog when the provider is unknown", () => {
    // a custom gateway models.dev has never heard of, serving a known model
    const meta = modelMetaFor(CATALOG, "my-stack", "glm-5.3-flash");
    expect(meta?.limit?.context).toBe(1_000_000);
    expect(effortOptionsFromMeta(meta)).toEqual(["low", "high", "max"]);
  });

  it("has nothing for a model the catalog does not carry", () => {
    expect(modelMetaFor(CATALOG, "my-stack", "definitely-not-a-model")).toBeUndefined();
    expect(modelMetaFor(undefined, "zai", "glm-5.3-flash")).toBeUndefined();
  });
});

describe("effort options from metadata", () => {
  it("uses the declared effort values, never a generic ladder", () => {
    expect(effortOptionsFromMeta(modelMetaFor(CATALOG, "zai", "glm-5.3-flash"))).toEqual(["low", "high", "max"]);
  });

  it("maps a reasoning toggle to on/off", () => {
    expect(effortOptionsFromMeta(modelMetaFor(CATALOG, "anthropic", "claude-sonnet-5-5"))).toEqual(["on", "off"]);
  });

  it("is empty for a non-reasoning or unknown model", () => {
    expect(effortOptionsFromMeta(modelMetaFor(CATALOG, "zai", "glm-4.6"))).toEqual([]);
    expect(effortOptionsFromMeta(undefined)).toEqual([]);
  });

  it("knows reasoning capability from the metadata alone", () => {
    expect(supportsReasoning(modelMetaFor(CATALOG, "zai", "glm-5.3-flash"))).toBe(true);
    expect(supportsReasoning(modelMetaFor(CATALOG, "zai", "glm-4.6"))).toBe(false);
    expect(supportsReasoning(undefined)).toBe(false);
  });
});
