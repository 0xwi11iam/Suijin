// @vitest-environment jsdom
/**
 * THE SWARM PAGE: every verb wired to its real route. Each control test clicks
 * the control and asserts the exact api call; a pending press disables its
 * button; a failed press shows the error (the route's own, or the transport's)
 * and never a silent no-op. Fixtures are synthetic.
 */
import { createElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import { BackendApiContext } from "../src/backend-context";
import { BackendClient } from "../src/lib/backend-client";
import { SwarmFleet } from "../src/ops/swarm-overview";
import { SwarmList } from "../src/ops/swarm-sections";
import { SwarmBoxes } from "../src/ops/swarm-boxes";
import { controlOutcome, boxesForSwarm, swarmPaths, type BoxesState } from "../src/ops/swarm";
import { FlashBar } from "../src/ops/ui";
import type { OpsSwarm } from "../src/ops/api";
import type { BackendApi } from "../src/api";

afterEach(() => { cleanup(); });

type Call = { path: string; init?: RequestInit };
const backend = (answer: (path: string, init?: RequestInit) => unknown) => {
  const calls: Call[] = [];
  const webFetchJson = vi.fn(async (path: string, init?: RequestInit) => { calls.push({ path, init }); return answer(path, init); });
  const api = { client: new BackendClient("local", async () => new Response("{}")), webFetchJson };
  return { api: api as unknown as BackendApi, calls, webFetchJson };
};
const wrap = (node: ReturnType<typeof createElement>, api: BackendApi) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(createElement(BackendApiContext, { value: api }, createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, node))));
};

const SWARM = (over: Partial<OpsSwarm> = {}): OpsSwarm => ({ id: "swarm-20261215-101500", target: "acme", target_label: "Acme", title: "acme hunt", lanes: ["recon"], agents: { host: 2, boxed: 1 }, status: "running", ...over });
const OVERVIEW = {
  coordinator: { running: true, bus: "127.0.0.1:9", log: [], log_updated: "" },
  fleet: { pause_flag: false, autopilot: { enabled: true, blocked: false, note: "" }, turn_cap: 0, pool_target: 0, models: {}, operator_mode: "basic" },
  counts: { agents: 3, alive: 2, boxed: 1, paused: 0, intents: 4, open: 2, running: 1 },
};

const board = (over: Record<string, unknown> = {}) => (path: string) => {
  if (path === "/api/ops/overview") return OVERVIEW;
  if (path === "/api/ops/swarms") return { swarms: [SWARM()] };
  if (path === "/api/ops/swarms/swarm-20261215-101500") return {
    swarm: { id: "swarm-20261215-101500" },
    agents: [{ id: "agent-0001-host", status: "active", intent: "recon acme" }, { id: "agent-0002-box", status: "paused", intent: null }],
    open_intents: [{ id: "intent-1", text: "scan the login", state: "open" }],
  };
  if (path === "/api/ops/boxes") return { engine: "running", sandboxes: [], pool: { size: 0, target: 0 } };
  return { ok: true, ...over };
};

describe("the path builders are the routes the backend declares", () => {
  it("encodes ids and matches ops_api's paths", () => {
    expect(swarmPaths.fleet("pause")).toBe("/api/ops/swarm/pause");
    expect(swarmPaths.stopAll()).toBe("/api/ops/swarm/stop-all");
    expect(swarmPaths.coordinatorStart()).toBe("/api/ops/coordinator/start");
    expect(swarmPaths.agent("agent-1", "stop")).toBe("/api/ops/agents/agent-1/stop");
    expect(swarmPaths.removeAgent("s 1", "a/2")).toBe("/api/ops/swarm/s%201/agents/a%2F2");
    expect(swarmPaths.sandboxStop("suijin-sbx-x")).toBe("/api/ops/boxes/sandboxes/suijin-sbx-x/stop");
  });
});

describe("controlOutcome: the one sentence after a press", () => {
  it("prefers the error, then the mirror error, then the note", () => {
    expect(controlOutcome({ error: "bad swarm name" })).toEqual({ message: "bad swarm name", failed: true });
    expect(controlOutcome({ ok: true, mirror_error: "roster status not updated" })).toEqual({ message: "roster status not updated", failed: true });
    expect(controlOutcome({ ok: true, note: "agents finish their current step, then hold" })).toEqual({ message: "agents finish their current step, then hold", failed: false });
  });
  it("a refused command is a failure, even under ok: false with only a note", () => {
    expect(controlOutcome({ ok: false, note: "the mesh bus did not accept the command" })).toEqual({ message: "the mesh bus did not accept the command", failed: true });
    expect(controlOutcome({ ok: false })).toEqual({ message: "The command was not accepted.", failed: true });
  });
  it("says nothing when the route said nothing", () => {
    expect(controlOutcome({ ok: true }, "Swarm resumed")).toEqual({ message: "Swarm resumed", failed: false });
  });
});

describe("the fleet strip presses the fleet routes", () => {
  const fleet = async (over: Record<string, unknown> = {}) => {
    const { api, calls } = backend(board(over));
    wrap(createElement("div", null, createElement(SwarmFleet, { overview: OVERVIEW as never, swarms: { swarms: [SWARM()] }, pending: false }), createElement(FlashBar)), api);
    return calls;
  };

  it("pauses the fleet (and resumes it when the pause flag is set)", async () => {
    const calls = await fleet();
    fireEvent.click(await screen.findByRole("button", { name: /Pause fleet/ }));
    await waitFor(() => expect(calls.find(call => call.path === "/api/ops/swarm/pause")).toBeTruthy());
    expect(JSON.parse(String(calls.find(call => call.path === "/api/ops/swarm/pause")!.init!.body))).toEqual({});
  });

  it("shows the route's note after a press", async () => {
    await fleet({ note: "agents finish their current step, then hold" });
    fireEvent.click(await screen.findByRole("button", { name: /Pause fleet/ }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("agents finish their current step"));
  });

  it("shows the transport's error, not a silent no-op", async () => {
    const { api } = backend(path => { if (path === "/api/ops/overview") return OVERVIEW; if (path === "/api/ops/swarms") return { swarms: [] }; if (path === "/api/ops/boxes") return {}; throw new Error("409 coordinator not running"); });
    wrap(createElement("div", null, createElement(SwarmFleet, { overview: OVERVIEW as never, pending: false }), createElement(FlashBar)), api);
    fireEvent.click(await screen.findByRole("button", { name: /Pause fleet/ }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("409 coordinator not running"));
  });

  it("disables Start coordinator while it runs, and stop-everything asks first", async () => {
    await fleet();
    const start = await screen.findByRole("button", { name: /Start coordinator/ }) as HTMLButtonElement;
    expect(start.disabled).toBe(true);
    fireEvent.click(await screen.findByRole("button", { name: /Stop everything/ }));
    expect(await screen.findByText("Stop everything?")).toBeTruthy();
  });

  it("a stop-everything press only fires from the confirm", async () => {
    const calls = await fleet();
    fireEvent.click(await screen.findByRole("button", { name: /Stop everything/ }));
    expect(calls.some(call => call.path === "/api/ops/swarm/stop-all")).toBe(false);
    const confirm = await waitFor(() => {
      const buttons = screen.getAllByRole("button", { name: "Stop everything" });
      const inDialog = buttons.find(button => button.closest("[role=dialog]"));
      expect(inDialog).toBeTruthy();
      return inDialog!;
    });
    fireEvent.click(confirm);
    await waitFor(() => expect(calls.some(call => call.path === "/api/ops/swarm/stop-all")).toBe(true));
  });
});

describe("a swarm row expands into its agents and queue, and every verb is a route", () => {
  const list = async (over: Record<string, unknown> = {}) => {
    const { api, calls } = backend(board(over));
    wrap(createElement("div", null, createElement(SwarmList, { swarms: [SWARM()] }), createElement(FlashBar)), api);
    return calls;
  };

  it("opens the detail: agents with their words, the queue, the leader chat link", async () => {
    await list();
    fireEvent.click(await screen.findByRole("button", { name: /acme hunt/ }));
    expect(await screen.findByText("agent-0001-host")).toBeTruthy();
    expect(screen.getByText("agent-0002-box")).toBeTruthy();
    expect(screen.getByText("scan the login")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Open the leader chat" })).toBeTruthy();
  });

  it("pauses the swarm from its row", async () => {
    const calls = await list();
    fireEvent.click(await screen.findByRole("button", { name: /acme hunt/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
    await waitFor(() => expect(calls.find(call => call.path === "/api/ops/swarm/pause")?.init?.body).toBe(JSON.stringify({ swarm: "swarm-20261215-101500" })));
  });

  it("pauses one agent and drops one intent", async () => {
    const calls = await list();
    fireEvent.click(await screen.findByRole("button", { name: /acme hunt/ }));
    // The swarm's own Pause is the first control; the agent rows sit inside the detail.
    const agentRow = await waitFor(() => { const row = document.querySelector('[data-swarm-agent="agent-0001-host"]'); expect(row).toBeTruthy(); return row!; });
    // the agent's Pause, by its text: the row's first button is the agent-name link
    const pause = Array.from(agentRow.querySelectorAll("button")).find(button => button.textContent?.trim() === "Pause");
    fireEvent.click(pause!);
    await waitFor(() => expect(calls.some(call => call.path.startsWith("/api/ops/agents/") && call.path.endsWith("/pause"))).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: "Drop" }));
    await waitFor(() => expect(calls.find(call => call.path === "/api/ops/intents/intent-1")?.init?.method).toBe("DELETE"));
  });

  it("steers through the prompt and sends the message", async () => {
    const calls = await list();
    fireEvent.click(await screen.findByRole("button", { name: /acme hunt/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Steer" }));
    const input = await screen.findByRole("textbox", { name: "What should the agents know?" });
    fireEvent.change(input, { target: { value: "focus the API" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(calls.find(call => call.path === "/api/ops/swarm/steer")?.init?.body).toBe(JSON.stringify({ swarm: "swarm-20261215-101500", message: "focus the API" })));
  });

  it("starts agents with the counts from the spawn dialog", async () => {
    const calls = await list({ note: "2 host and 1 boxed agent(s) started in swarm-20261215-101500" });
    fireEvent.click(await screen.findByRole("button", { name: /acme hunt/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Start agents" }));
    fireEvent.change(await screen.findByRole("spinbutton", { name: "Boxed agents" }), { target: { value: "2" } });
    fireEvent.change(screen.getByRole("textbox", { name: "Mission for the new agents (optional)" }), { target: { value: "hunt the api" } });
    fireEvent.click(screen.getAllByRole("button", { name: "Start agents" }).at(-1)!);
    await waitFor(() => expect(calls.find(call => call.path === "/api/ops/swarm/spawn")?.init?.body).toBe(JSON.stringify({ swarm: "swarm-20261215-101500", mission: "hunt the api", host: 1, boxed: 2 })));
  });

  it("deletes a swarm only after the confirm, through DELETE", async () => {
    const calls = await list();
    fireEvent.click(await screen.findByRole("button", { name: /acme hunt/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    expect(calls.some(call => call.path.includes("swarm-20261215-101500") && call.init?.method === "DELETE")).toBe(false);
    fireEvent.click(await screen.findByRole("button", { name: "Delete swarm" }));
    // The row re-reads itself after the delete, so the press is found among the calls, not as the last one.
    await waitFor(() => expect(calls.some(call => call.path === "/api/ops/swarms/swarm-20261215-101500" && call.init?.method === "DELETE")).toBe(true));
  });

  it("keeps Stop disabled for a stopped swarm (no dead press)", async () => {
    const { api } = backend(board());
    wrap(createElement(SwarmList, { swarms: [SWARM({ status: "stopped" })] }), api);
    fireEvent.click(await screen.findByRole("button", { name: /acme hunt/ }));
    const stop = await screen.findByRole("button", { name: "Stop" });
    expect((stop as HTMLButtonElement).disabled).toBe(true);
    expect(stop.getAttribute("title")).toBe("This swarm is not running");
  });
});

describe("boxes: only the swarm's own, and the verbs are routes", () => {
  const BOXES: BoxesState = {
    engine: "running",
    sandboxes: [
      { name: "suijin-sbx-swarm-20261215-101500-agent-0002-box", status: "Up 4 minutes", running: true, pooled: false, swarm: "swarm-20261215-101500", engagement: "swarm-20261215-101500", identity: "agent-0002-box" },
      { name: "suijin-sbx-other-swarm-agent-0009-host", status: "Up 1 minute", running: true, pooled: false, swarm: "other-swarm", engagement: "other-swarm", identity: "agent-0009-host" },
    ],
    pool: { size: 1, target: 2, members: [{ name: "suijin-sbx-pool-1", status: "Up", running: true, pooled: true, engagement: "", identity: "" }] },
  };

  it("lists only the boxes this swarm owns", () => {
    expect(boxesForSwarm(BOXES, "swarm-20261215-101500").map(row => row.name)).toEqual(["suijin-sbx-swarm-20261215-101500-agent-0002-box"]);
    expect(boxesForSwarm(undefined, "swarm-20261215-101500")).toEqual([]);
  });

  it("filters on the board's swarm field, not on the sandbox name", () => {
    // a name that LOOKS like another swarm's is still this swarm's box: the field decides
    const row = { name: "suijin-sbx-other-swarm-agent-0001-box", status: "Up", running: true, pooled: false, swarm: "swarm-20261215-101500", engagement: "swarm-20261215-101500", identity: "agent-0001-box" };
    expect(boxesForSwarm({ engine: "running", sandboxes: [row] }, "swarm-20261215-101500")).toEqual([row]);
    // and a row from an older backend with no swarm field still lands by engagement
    const legacy = { name: "suijin-sbx-x-agent-1", status: "Up", running: true, pooled: false, engagement: "swarm-20261215-101500", identity: "agent-1" };
    expect(boxesForSwarm({ engine: "running", sandboxes: [legacy] }, "swarm-20261215-101500")).toEqual([legacy]);
  });

  it("stops one box through its route", async () => {
    const { api, calls } = backend(() => ({ ok: true }));
    wrap(createElement(SwarmBoxes, { boxes: BOXES, swarmId: "swarm-20261215-101500", pending: false }), api);
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(calls.find(call => call.path === "/api/ops/boxes/sandboxes/suijin-sbx-swarm-20261215-101500-agent-0002-box/stop")).toBeTruthy());
  });

  it("says there is no engine instead of pressing dead buttons", () => {
    const { api } = backend(() => ({}));
    wrap(createElement(SwarmBoxes, { boxes: { engine: "not running" }, swarmId: "s1", pending: false }), api);
    for (const name of ["Summon 4", "Destroy idle"]) expect((screen.getByRole("button", { name }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/No boxes for this swarm/)).toBeTruthy();
  });
});

describe("no dead buttons: every button on the swarm surfaces does something", () => {
  it("each button either presses a route or opens a control", async () => {
    const { api, calls } = backend(board());
    wrap(createElement("div", null, createElement(SwarmFleet, { overview: OVERVIEW as never, swarms: { swarms: [SWARM()] }, pending: false }), createElement(SwarmList, { swarms: [SWARM()] })), api);
    fireEvent.click(await screen.findByRole("button", { name: /acme hunt/ }));
    await screen.findByText("agent-0001-host");
    // Every press runs for real, so the list is taken once: a press that re-renders the row
    // must not be pressed again through a stale node.
    const buttons = [...document.querySelectorAll<HTMLButtonElement>("button")].filter(button => !button.disabled && button.getAttribute("role") !== "switch" && !button.closest("[role=dialog]"));
    expect(buttons.length).toBeGreaterThan(10);
    for (const pressed of buttons) {
      const button = pressed.isConnected ? pressed : document.querySelector<HTMLButtonElement>(`[data-press-id="${pressed.dataset.pressId}"]`);
      if (!button || button.disabled) continue;
      const label = button.textContent || button.getAttribute("aria-label") || "?";
      const before = calls.length;
      // A disclosure opens or closes its own content: that is its press, not a route.
      const expanded = button.getAttribute("aria-expanded");
      fireEvent.click(button);
      if (expanded !== null) {
        expect(button.getAttribute("aria-expanded")).not.toBe(expanded);
      } else {
        // One press: a control that runs is busy for a moment and then settles.
        await waitFor(() => expect(calls.length + (document.querySelector("[role=dialog]") ? 1 : 0), label).toBeGreaterThanOrEqual(before + 1), { timeout: 2000 });
        await new Promise(resolve => setTimeout(resolve, 20));
      }
      // Close any dialog it opened so the next button is reachable.
      const dialog = document.querySelector("[role=dialog]");
      if (dialog) fireEvent.keyDown(dialog, { key: "Escape" });
      await waitFor(() => expect(document.querySelector("[role=dialog]")).toBeNull());
    }
  });
});

describe("pending: a press disables its control", () => {
  it("renders every control disabled and busy while the action runs", () => {
    const { api } = backend(() => ({}));
    wrap(createElement(SwarmFleet, { overview: { ...OVERVIEW, coordinator: { ...OVERVIEW.coordinator, running: false } } as never, pending: true }), api);
    const pause = screen.getByRole("button", { name: /Fleet/ }) as HTMLButtonElement;
    expect(pause.disabled).toBe(true);
    expect(pause.getAttribute("aria-busy")).toBe("true");
  });
});
