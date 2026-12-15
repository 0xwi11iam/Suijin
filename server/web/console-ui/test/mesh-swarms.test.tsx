// @vitest-environment jsdom
/**
 * THE MESH RAIL'S SWARMS SECTION, wired: each swarm folder expands to its chat,
 * its agent DM rows and its swarm controls (pause / resume / steer / stop /
 * boxes), and every control is a real route press. Synthetic fixtures only.
 */
import { createElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import { BackendApiContext } from "../src/backend-context";
import { BackendClient } from "../src/lib/backend-client";
import { MeshSwarmFolder } from "../src/mesh/mesh-swarms";
import { FlashBar } from "../src/ops/ui";
import type { MeshSwarmFolder as FolderData } from "../src/mesh/types";
import type { BackendApi } from "../src/api";

afterEach(() => { cleanup(); });

const SWARM_ID = "swarm-20261215-101500";
const FOLDER: FolderData = {
  target: "acme",
  swarm_id: SWARM_ID,
  title: "acme hunt",
  threads: [{ id: `swarm:${SWARM_ID}`, title: "acme hunt", kind: "swarm", unread: 1, participants: ["operator", "agent-0001-host", { id: "agent-0002-box", role: "agent", color_idx: 2 }] }],
};

const backend = (answer: (path: string, init?: RequestInit) => unknown = () => ({ ok: true })) => {
  const calls: { path: string; init?: RequestInit }[] = [];
  const webFetchJson = vi.fn(async (path: string, init?: RequestInit) => { calls.push({ path, init }); return answer(path, init); });
  const api = { client: new BackendClient("local", async () => new Response("{}")), webFetchJson } as unknown as BackendApi;
  return { api, calls };
};
const wrap = (node: ReturnType<typeof createElement>, api: BackendApi) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(createElement(BackendApiContext, { value: api }, createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, node))));
};
const boards = (over: Record<string, unknown> = {}) => (path: string) => {
  if (path === "/api/ops/swarms") return { swarms: [{ id: SWARM_ID, target: "acme", title: "acme hunt", lanes: [], status: "running" }] };
  if (path === "/api/ops/boxes") return { engine: "running", sandboxes: [], pool: { size: 0, target: 0 } };
  return { ok: true, ...over };
};

describe("the swarm folder", () => {
  it("renders its chat row, one DM row per speaking agent, and the swarm state", async () => {
    const { api } = backend(boards());
    wrap(createElement(MeshSwarmFolder, { folder: FOLDER, onOpen: () => {} }), api);
    expect(document.querySelector(`[data-mesh-thread-id="swarm:${SWARM_ID}"]`)).toBeTruthy();
    expect(document.querySelector('[data-mesh-dm-agent="agent-0001-host"]')).toBeTruthy();
    expect(document.querySelector('[data-mesh-dm-agent="agent-0002-box"]')).toBeTruthy();
    expect(document.querySelector('[data-mesh-dm-agent="operator"]')).toBeNull();
    await waitFor(() => expect(document.querySelector('[data-swarm-state="running"]')).toBeTruthy());
  });

  it("opens the chat and a DM through onOpen", () => {
    const onOpen = vi.fn();
    const { api } = backend(boards());
    wrap(createElement(MeshSwarmFolder, { folder: FOLDER, onOpen }), api);
    fireEvent.click(document.querySelector(`[data-mesh-thread-id="swarm:${SWARM_ID}"]`)!);
    expect(onOpen).toHaveBeenCalledWith({ threadId: `swarm:${SWARM_ID}`, title: "acme hunt" });
    fireEvent.click(document.querySelector('[data-mesh-dm-agent="agent-0002-box"]')!);
    expect(onOpen).toHaveBeenCalledWith({ threadId: `swarm:${SWARM_ID}`, dm: { swarmId: SWARM_ID, agentId: "agent-0002-box" }, title: "agent-0002-box (DM)" });
  });

  it("collapses its thread rows", () => {
    const { api } = backend(boards());
    wrap(createElement(MeshSwarmFolder, { folder: FOLDER, onOpen: () => {} }), api);
    fireEvent.click(screen.getByRole("button", { name: "acme hunt folder" }));
    expect(document.querySelector(`[data-mesh-thread-id="swarm:${SWARM_ID}"]`)).toBeNull();
  });

  it("pauses the swarm through the fleet route", async () => {
    const { api, calls } = backend(boards({ note: "agents finish their current step, then hold" }));
    wrap(createElement("div", null, createElement(MeshSwarmFolder, { folder: FOLDER, onOpen: () => {} }), createElement(FlashBar)), api);
    fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
    await waitFor(() => expect(calls.find(call => call.path === "/api/ops/swarm/pause")?.init?.body).toBe(JSON.stringify({ swarm: SWARM_ID })));
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("agents finish their current step"));
  });

  it("resumes a paused swarm and stops it", async () => {
    const { api, calls } = backend(path => {
      if (path === "/api/ops/swarms") return { swarms: [{ id: SWARM_ID, target: "acme", title: "acme hunt", lanes: [], status: "paused" }] };
      if (path === "/api/ops/boxes") return { engine: "running", sandboxes: [] };
      return { ok: true };
    });
    wrap(createElement(MeshSwarmFolder, { folder: FOLDER, onOpen: () => {} }), api);
    fireEvent.click(await screen.findByRole("button", { name: "Resume" }));
    await waitFor(() => expect(calls.some(call => call.path === "/api/ops/swarm/resume")).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(calls.find(call => call.path === "/api/ops/swarm/stop")?.init?.body).toBe(JSON.stringify({ swarm: SWARM_ID })));
  });

  it("keeps Stop disabled when the swarm is already stopped", async () => {
    const { api } = backend(path => {
      if (path === "/api/ops/swarms") return { swarms: [{ id: SWARM_ID, target: "acme", title: "acme hunt", lanes: [], status: "stopped" }] };
      if (path === "/api/ops/boxes") return { engine: "running", sandboxes: [] };
      return { ok: true };
    });
    wrap(createElement(MeshSwarmFolder, { folder: FOLDER, onOpen: () => {} }), api);
    // The state comes from the polled swarm board: wait for it, then the button reflects it.
    await waitFor(() => expect((screen.getByRole("button", { name: "Stop" }) as HTMLButtonElement).disabled).toBe(true));
    expect(screen.getByRole("button", { name: "Stop" }).getAttribute("title")).toBe("This swarm is not running");
  });

  it("steers through the prompt", async () => {
    const { api, calls } = backend(boards());
    wrap(createElement(MeshSwarmFolder, { folder: FOLDER, onOpen: () => {} }), api);
    fireEvent.click(await screen.findByRole("button", { name: "Steer" }));
    fireEvent.change(await screen.findByRole("textbox", { name: "What should the agents know?" }), { target: { value: "tighten the sweep" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(calls.find(call => call.path === "/api/ops/swarm/steer")?.init?.body).toBe(JSON.stringify({ swarm: SWARM_ID, message: "tighten the sweep" })));
  });

  it("shows the swarm's boxes on demand", async () => {
    const { api } = backend(path => {
      if (path === "/api/ops/swarms") return { swarms: [{ id: SWARM_ID, target: "acme", title: "acme hunt", lanes: [], status: "running" }] };
      if (path === "/api/ops/boxes") return { engine: "running", sandboxes: [{ name: `suijin-sbx-${SWARM_ID}-agent-0002-box`, status: "Up 2 minutes", running: true, pooled: false, engagement: SWARM_ID, identity: "agent-0002-box" }], pool: { size: 0, target: 0 } };
      return { ok: true };
    });
    wrap(createElement(MeshSwarmFolder, { folder: FOLDER, onOpen: () => {} }), api);
    expect(document.querySelector("[data-swarm-boxes]")).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "Boxes" }));
    expect(await screen.findByText(`suijin-sbx-${SWARM_ID}-agent-0002-box`)).toBeTruthy();
  });

  it("shows the route's error when a press is refused", async () => {
    const { api } = backend(path => {
      if (path === "/api/ops/swarms") return { swarms: [{ id: SWARM_ID, target: "acme", title: "acme hunt", lanes: [], status: "running" }] };
      if (path === "/api/ops/boxes") return { engine: "running", sandboxes: [] };
      return { ok: false, note: "the mesh bus did not accept the command" };
    });
    wrap(createElement("div", null, createElement(MeshSwarmFolder, { folder: FOLDER, onOpen: () => {} }), createElement(FlashBar)), api);
    fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("did not accept"));
  });
});
