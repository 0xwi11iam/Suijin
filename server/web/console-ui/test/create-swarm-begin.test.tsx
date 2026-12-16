// @vitest-environment jsdom
/**
 * BEGIN LAUNCHES (Leader 2026-12-16): the Create Swarm form's Begin submits the
 * definition with start=true to the proven define endpoint (POST /api/ops/swarms),
 * shows a pending state, navigates to /swarm on success and keeps the page with
 * the backend's own sentence on failure - never a silent no-op.
 *
 * The form is rendered with a COMPLETE controlled state (the parent owns it): the
 * model-picker dropdowns are Radix and cannot open in jsdom without pointer-capture
 * shims this suite does not have, so the test pins the Begin wiring, not the menus.
 */
import { createElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import { BackendApiContext } from "../src/backend-context";
import { BackendClient } from "../src/lib/backend-client";
import { CreateSwarmForm } from "../src/console/create-swarm/create-swarm-form";
import { EMPTY_SWARM, type CreateSwarmState } from "../src/console/create-swarm/create-swarm-model";
import type { BackendApi } from "../src/api";

const navigate = vi.fn();
vi.mock("react-router-dom", async importOriginal => {
  const actual = await importOriginal<typeof import("react-router-dom")>();
  return { ...actual, useNavigate: () => navigate };
});

afterEach(() => { cleanup(); navigate.mockReset(); });

const COMPLETE: CreateSwarmState = {
  ...EMPTY_SWARM, name: "exal", host: 2, boxed: 1, m1: "zai:glm-5.3", m2: "zai:glm-5.3",
  timeLimit: "6h", spend: "30", target: "Acme", lanes: ["API", "Web"],
};

type Call = { path: string; init?: RequestInit };
const backend = (answer: (path: string, init?: RequestInit) => unknown = () => ({})) => {
  const calls: Call[] = [];
  const webFetchJson = vi.fn(async (path: string, init?: RequestInit) => { calls.push({ path, init }); return answer(path, init); });
  const api = { client: new BackendClient("local", async () => new Response("{}")), webFetchJson };
  return { api: api as unknown as BackendApi, calls };
};

const renderForm = (api: BackendApi, state: CreateSwarmState = COMPLETE, setState = vi.fn()) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(createElement(BackendApiContext, { value: api },
    createElement(QueryClientProvider, { client },
      createElement(MemoryRouter, null,
        createElement(CreateSwarmForm, { state, setState, knownTargets: ["Acme"], knownBoxes: ["box-001"] })))));
};

describe("Begin", () => {
  it("submits the definition with start=true and navigates to the swarm page", async () => {
    const { api, calls } = backend(() => ({ ok: true, swarm: { id: "swarm-1" }, note: "launched" }));
    renderForm(api);
    fireEvent.click(screen.getByRole("button", { name: "Begin" }));
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/swarm"));
    const define = calls.find(call => call.path === "/api/ops/swarms");
    expect(define).toBeTruthy();
    expect(define!.init?.method).toBe("POST");
    expect(JSON.parse(String(define!.init?.body))).toMatchObject({
      target: "Acme", title: "exal", lanes: ["API", "Web"], host: 2, boxed: 1, start: true,
      brain: { m1: "zai:glm-5.3", m2: "zai:glm-5.3", time_limit: "6h", spend_cap: "30" },
    });
  });

  it("a failed launch keeps the page and shows the backend's own sentence", async () => {
    const { api } = backend(() => { throw new Error("the coordinator did not come up — see the coordinator log"); });
    renderForm(api);
    fireEvent.click(screen.getByRole("button", { name: "Begin" }));
    expect((await screen.findByRole("alert")).textContent).toContain("the coordinator did not come up");
    expect(navigate).not.toHaveBeenCalled();
  });

  it("an incomplete form refuses the click and says what is missing", async () => {
    const { api, calls } = backend();
    renderForm(api, { ...EMPTY_SWARM });
    fireEvent.click(screen.getByRole("button", { name: "Begin" }));
    expect((await screen.findByText("Give the swarm a name.")).textContent).toBe("Give the swarm a name.");
    expect(calls.some(call => call.path === "/api/ops/swarms")).toBe(false);
    expect(navigate).not.toHaveBeenCalled();
  });

  it("shows a pending state while the launch is in flight", async () => {
    let release: (value: unknown) => void = () => {};
    const { api } = backend(() => new Promise(resolve => { release = resolve; }));
    renderForm(api);
    fireEvent.click(screen.getByRole("button", { name: "Begin" }));
    const pending = await screen.findByRole("button", { name: "Starting…" });
    expect((pending as HTMLButtonElement).disabled).toBe(true);
    release({ ok: true, swarm: { id: "s" } });
    await waitFor(() => expect(navigate).toHaveBeenCalled());
  });
});
