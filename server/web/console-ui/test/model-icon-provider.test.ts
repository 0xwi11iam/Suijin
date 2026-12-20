import { describe, expect, it } from "vitest";
import { modelIconProvider } from "@/console/hero/provider-icon";

/** The icon-routing layer that decides brand art vs the generic glyph: known makers map to
 *  their brand, everything else falls back to the connection's provider id — which either
 *  has artwork or renders GenericProviderIcon (operator 2026-12-13: never a letter avatar). */
describe("modelIconProvider", () => {
  it("maps model families to their maker brand", () => {
    expect(modelIconProvider("claude-sonnet-5", "openrouter")).toBe("claude");
    expect(modelIconProvider("anthropic/claude-opus-4", "openrouter")).toBe("claude");
    expect(modelIconProvider("gemini-3-flash", "google")).toBe("gemini");
    expect(modelIconProvider("google/gemini-3-pro", "openrouter")).toBe("gemini");
    expect(modelIconProvider("gpt-6.2", "openai")).toBe("openai");
    expect(modelIconProvider("openai/gpt-6.2-mini", "openrouter")).toBe("openai");
    expect(modelIconProvider("deepseek-v4-flash", "deepseek")).toBe("deepseek");
    expect(modelIconProvider("qwen3-max", "qwen")).toBe("qwen");
    expect(modelIconProvider("kimi-k2", "kimi")).toBe("kimi");
    expect(modelIconProvider("moonshotai/kimi-r2", "openrouter")).toBe("kimi");
    expect(modelIconProvider("grok-5", "xai")).toBe("xai");
    expect(modelIconProvider("glm-5.3", "z-ai")).toBe("z-ai");
    expect(modelIconProvider("z-ai/glm-5.3-flash", "openrouter")).toBe("z-ai");
  });

  it("falls through to the connection provider for unknown families", () => {
    expect(modelIconProvider("sensenova/nova-pro", "deepseek")).toBe("deepseek");
    expect(modelIconProvider("totally-unknown-model", "mistral")).toBe("mistral");
    expect(modelIconProvider("", "zai")).toBe("zai");
  });
});
