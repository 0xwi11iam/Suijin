import { describe, expect, it } from "vitest";
import { unconfiguredModelHint } from "@/console/model-key-hint";

/** The catalog as the connected hosts deliver it: only providers with a key on file are listed. */
const listed = [
  { id: "glm-5.3", provider: "z-ai" },
  { id: "deepseek-v4-flash", provider: "deepseek" },
];

describe("unconfiguredModelHint", () => {
  it("passes a model its provider lists", () => {
    expect(unconfiguredModelHint({ providerId: "deepseek", model: "deepseek-v4-flash" }, listed)).toBeNull();
  });

  it("names the provider whose key is missing, before the send", () => {
    expect(unconfiguredModelHint({ providerId: "deepseek", model: "deepseek-v4-flash" }, [{ id: "glm-5.3", provider: "z-ai" }]))
      .toBe("DeepSeek isn't connected yet — add its key in Settings.");
  });

  it("says no provider is connected when the catalog is empty", () => {
    expect(unconfiguredModelHint({ providerId: "deepseek", model: "deepseek-v4-flash" }, []))
      .toBe("No model provider is connected yet — add a key in Settings.");
  });

  it("does not credit a model listed under a different provider", () => {
    expect(unconfiguredModelHint({ providerId: "deepseek", model: "glm-5.3" }, listed))
      .toBe("DeepSeek isn't connected yet — add its key in Settings.");
  });

  it("accepts a prefixed catalog row for a bare runtime model (beta r10 false positive)", () => {
    expect(unconfiguredModelHint({ providerId: "deepseek", model: "deepseek-v4-flash" }, [{ id: "deepseek:deepseek-v4-flash", provider: "deepseek" }])).toBeNull();
  });

  it("accepts a bare catalog row for a prefixed runtime model", () => {
    expect(unconfiguredModelHint({ providerId: "deepseek", model: "deepseek:deepseek-v4-flash" }, listed)).toBeNull();
  });

  it("matches wire ids that carry their own suffix (…:free)", () => {
    expect(unconfiguredModelHint({ providerId: "deepseek", model: "deepseek-v4.1-flash:free" }, [{ id: "deepseek:deepseek-v4.1-flash:free", provider: "deepseek" }])).toBeNull();
  });

  it("still refuses a near-miss under a different provider", () => {
    expect(unconfiguredModelHint({ providerId: "deepseek", model: "deepseek-v4-flash" }, [{ id: "deepinfra:deepseek-v4-flash", provider: "deepinfra" }]))
      .toBe("DeepSeek isn't connected yet — add its key in Settings.");
  });

  it("stays quiet before anything is selected or when key state is unknowable", () => {
    expect(unconfiguredModelHint(null, listed)).toBeNull();
    expect(unconfiguredModelHint(undefined, listed)).toBeNull();
    expect(unconfiguredModelHint({ providerId: "deepseek" }, listed)).toBeNull();
    expect(unconfiguredModelHint({ model: "deepseek-v4-flash" }, [])).toBeNull();
  });
});
