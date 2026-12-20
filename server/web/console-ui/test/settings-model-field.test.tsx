// @vitest-environment jsdom
/**
 * THE SETTINGS MODEL FIELD WRITES ONLY REAL CHOICES (baseline finding, 2026-12-16):
 * typing a partial value must produce NO request; picking a listed model (or typing
 * its exact id) produces exactly one. Fixtures are synthetic.
 */
import { createElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import { BackendApiContext } from "../src/backend-context";
import { BackendClient } from "../src/lib/backend-client";
import { SettingsControl } from "../src/components/console-control/settings-control";
import type { BackendApi } from "../src/api";

afterEach(() => { cleanup(); });
// jsdom has no layout: the page's anchor effect calls scrollIntoView.
Element.prototype.scrollIntoView = Element.prototype.scrollIntoView ?? (() => {});

const MODELS = [
  { value: "deepseek:deepseek-v4-flash", label: "deepseek-v4-flash", providerLabel: "DeepSeek", supported: true },
  { value: "zai:glm-5.3", label: "glm-5.3", providerLabel: "Z.ai", supported: true },
];
const SETTINGS = {
  settings: { model_1: "deepseek:deepseek-v4-flash", model_2: "", model_3: "" },
  definitions: [
    { key: "model_1", label: "M1 · Leader model", kind: "string", group: "agents", choices: [] },
    { key: "model_2", label: "M2 · Supervisor model", kind: "string", group: "agents", choices: [] },
    { key: "model_3", label: "M3 · Worker model", kind: "string", group: "agents", choices: [] },
  ],
  persisted: true,
};

function setup() {
  const patches: Array<{ key: string; value: unknown }> = [];
  const webFetchJson = vi.fn(async (path: string, init?: RequestInit) => {
    if (path === "/api/console/settings" && (!init || !init.method)) return SETTINGS;
    if (path === "/api/console/settings" && init?.method === "PATCH") {
      const body = JSON.parse(String(init.body)) as { key: string; value: unknown };
      patches.push(body);
      return { ...SETTINGS, settings: { ...SETTINGS.settings, [body.key]: body.value } };
    }
    if (path === "/api/console/available-models") return { models: MODELS, providers: [{ key: "deepseek", label: "DeepSeek" }, { key: "zai", label: "Z.ai" }] };
    return {};
  });
  const api = { client: new BackendClient("local", async () => new Response("{}")), webFetchJson } as unknown as BackendApi;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(createElement(BackendApiContext, { value: api }, createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, createElement(SettingsControl, { category: "agents" })))));
  return { patches };
}

describe("the settings model field", () => {
  it("typing a partial value character by character sends nothing", async () => {
    const { patches } = setup();
    const field = await screen.findAllByPlaceholderText("model — pick from the list or type it");
    const input = field[0]!;
    for (const text of ["e", "ex", "exa", "exam", "examp", "exampl", "example"]) fireEvent.change(input, { target: { value: text } });
    await new Promise(resolve => setTimeout(resolve, 50));
    expect(patches).toEqual([]);
    expect(input.getAttribute("aria-invalid")).toBe("true");
  });
  it("typing a listed model's exact id sends exactly one write", async () => {
    const { patches } = setup();
    const input = (await screen.findAllByPlaceholderText("model — pick from the list or type it"))[0]!;
    // the catalog must be in before an exact id can be known (the panel button enables with it)
    await waitFor(async () => expect((await screen.findAllByTestId("show-models"))[0]!.hasAttribute("disabled")).toBe(false));
    // the typed BARE id commits as the listed row's qualified value (provider rides inside)
    fireEvent.change(input, { target: { value: "glm-5.3" } });
    await waitFor(() => expect(patches).toEqual([{ key: "model_1", value: "zai:glm-5.3", scope: "global" }]));
  });
  it("picking from the panel sends exactly one write", async () => {
    const { patches } = setup();
    await waitFor(async () => expect((await screen.findAllByTestId("show-models"))[0]!.hasAttribute("disabled")).toBe(false));
    const buttons = await screen.findAllByTestId("show-models");
    fireEvent.click(buttons[0]!);
    const option = await screen.findByText("glm-5.3");
    fireEvent.click(option);
    // a catalog pick commits the qualified value; the box keeps showing the bare model
    await waitFor(() => expect(patches).toEqual([{ key: "model_1", value: "zai:glm-5.3", scope: "global" }]));
    const box = (await screen.findAllByPlaceholderText("model — pick from the list or type it"))[0] as HTMLInputElement;
    await waitFor(() => expect(box.value).toBe("glm-5.3"));
  });
});
