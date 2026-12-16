// @vitest-environment jsdom
/**
 * MESH PAGE (plan P5 test bar): the rail's two sections and nesting, no dead rows,
 * bubble alignment and mention emphasis, composer send/grow/cap, optimistic send and
 * live append dedupe. Fixtures are synthetic (example ids only).
 */
import { createElement, type ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import { MeshRail } from "../src/mesh/mesh-rail";
import { MeshBubble } from "../src/mesh/mesh-bubble";
import { MeshComposer } from "../src/mesh/mesh-composer";
import type { ComposerAttachment } from "../src/console/composer-attachment-model";
import { MeshThreadView } from "../src/mesh/mesh-thread";
import { appendMeshMessage, meshEventEnvelope, meshStreamUrl, openMeshStream, sortMeshMessages, type MeshSocket } from "../src/mesh/live";
import { splitMentions, mentionedIds } from "../src/mesh/mentions";
import { normalizeMeshRail, normalizeMeshThread, type MeshApi } from "../src/mesh/api";
import type { MeshEnvelope, MeshRail as MeshRailData } from "../src/mesh/types";
import { BackendClient } from "../src/lib/backend-client";
import { BackendApiContext } from "../src/backend-context";
import { MeshPage } from "../src/pages/mesh-page";
import type { BackendApi } from "../src/api";

afterEach(() => { cleanup(); vi.useRealTimers(); });

/** The rail's swarm rows read the swarm and box boards, so every render is backend-bound. */
const backend = (webFetchJson: (path: string, init?: RequestInit) => Promise<unknown>) => ({
  client: new BackendClient("local", async () => new Response("{}")),
  webFetchJson,
});
const quietBackend = backend(async (path: string) => {
  if (path === "/api/ops/swarms") return { swarms: [] };
  if (path === "/api/ops/boxes") return { engine: "not running", sandboxes: [], pool: { size: 0, target: 0 } };
  throw new Error(`unexpected ${path}`);
});

const wrap = (node: ReactNode, api: unknown = quietBackend) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(createElement(BackendApiContext, { value: api as BackendApi }, createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, node))));
};

const RAIL: MeshRailData = {
  engagements: [
    { target: "acme", slug: "acme", threads: [{ id: "target:acme", title: "acme", kind: "target", last_ts: "2026-12-15T10:00:00Z", unread: true, participants: ["operator", "leader-a"] }] },
    { target: "empty-target", slug: "empty-target", threads: [] },
  ],
  swarms: [
    { target: "acme", swarm_id: "swarm-20261215-101500", title: "acme hunt", threads: [{ id: "swarm:swarm-20261215-101500", title: "acme hunt", kind: "swarm", unread: 2, participants: ["operator", "agent-0001-host", { id: "agent-0002-box", role: "agent", color_idx: 2 }] }] },
  ],
};

const envelope = (overrides: Partial<MeshEnvelope>): MeshEnvelope => ({ msg_id: "m1", ts_ms: 1765800000000, channel: "swarm:s1", from: "agent-0001-host", role: "agent", to: "channel", body: "hello", mentions: [], ...overrides });

describe("rail: two sections, nesting, no dead rows", () => {
  it("renders Engagements then Swarms, each target nested under its section", () => {
    wrap(createElement(MeshRail, { rail: RAIL, onOpen: () => {} }));
    const sections = screen.getAllByRole("heading", { level: 2 }).map(node => node.textContent);
    expect(sections).toEqual(["Engagements", "Swarms"]);
    expect(screen.getAllByText("acme").length).toBeGreaterThan(0);
    // the swarm folder header and its main chat row both carry the title
    expect(screen.getAllByText("acme hunt").length).toBe(2);
    // Nesting: the thread row sits inside the target folder's disclosure content.
    const row = document.querySelector('[data-mesh-thread-id="target:acme"]');
    expect(row?.closest("section[data-expanded]")).toBeTruthy();
  });

  it("does not render a row or folder with no thread behind it", () => {
    wrap(createElement(MeshRail, { rail: RAIL, onOpen: () => {} }));
    expect(screen.queryByText("empty-target")).toBeNull();
    // one target thread + one swarm chat + two agent DM rows
    expect(document.querySelectorAll("[data-mesh-thread-id], [data-mesh-dm-agent]").length).toBe(4);
  });

  it("shows the unread dot only on unread rows", () => {
    wrap(createElement(MeshRail, { rail: RAIL, onOpen: () => {} }));
    expect(document.querySelectorAll("[data-mesh-unread]").length).toBe(2);
  });

  it("opens a thread row and a DM agent row", () => {
    const onOpen = vi.fn();
    wrap(createElement(MeshRail, { rail: RAIL, onOpen }));
    fireEvent.click(document.querySelector('[data-mesh-thread-id="target:acme"]')!);
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ threadId: "target:acme" }));
    fireEvent.click(document.querySelector('[data-mesh-dm-agent="agent-0001-host"]')!);
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ threadId: "swarm:swarm-20261215-101500", dm: { swarmId: "swarm-20261215-101500", agentId: "agent-0001-host" } }));
  });

  it("says it honestly when the rail is empty, loading or failed", () => {
    wrap(createElement(MeshRail, { rail: { engagements: [], swarms: [] }, onOpen: () => {} }));
    expect(screen.getByText(/No mesh conversations yet/)).toBeTruthy();
    cleanup();
    wrap(createElement(MeshRail, { loading: true, onOpen: () => {} }));
    expect(screen.getByRole("status", { name: "Loading mesh" })).toBeTruthy();
    cleanup();
    const retry = vi.fn();
    wrap(createElement(MeshRail, { error: new Error("boom"), onRetry: retry, onOpen: () => {} }));
    expect(screen.getByRole("alert").textContent).toContain("boom");
    screen.getByRole("button", { name: "Try again" }).click();
    expect(retry).toHaveBeenCalledTimes(1);
  });
});

describe("bubbles: alignment and mention emphasis", () => {
  it("puts the operator right-aligned and labelled Operator, peers left with their name above", () => {
    wrap(createElement("div", null,
      createElement(MeshBubble, { envelope: envelope({ msg_id: "a", role: "operator", from: "operator", body: "on it" }) }),
      createElement(MeshBubble, { envelope: envelope({ msg_id: "b", role: "agent", from: "agent-0001-host", body: "done" }) }),
    ));
    const bubbles = [...document.querySelectorAll<HTMLElement>("[data-mesh-bubble]")];
    expect(bubbles.map(node => node.dataset.meshRole)).toEqual(["operator", "peer"]);
    expect(bubbles.map(node => node.className.includes("items-end"))).toEqual([true, false]);
    const operator = bubbles[0]!;
    // The name is a sibling ABOVE the bubble body, not inside it.
    const name = operator.querySelector("[data-mesh-sender]")!;
    expect(name.textContent).toBe("Operator");
    expect(name.compareDocumentPosition(operator.lastElementChild!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(bubbles[1]!.querySelector("[data-mesh-sender]")!.textContent).toBe("agent-0001-host");
  });

  it("emphasizes @mentions and @everyone in the one teal ink, and nothing else", () => {
    wrap(createElement(MeshBubble, { envelope: envelope({ body: "@agent-0002-box take the API, @everyone heads up. mail ops@acme.com" }) }));
    const marks = [...document.querySelectorAll<HTMLElement>("[data-mesh-mention]")];
    expect(marks.map(node => node.textContent)).toEqual(["@agent-0002-box", "@everyone"]);
    for (const mark of marks) expect(mark.className).toContain("text-primary");
    // The email stays plain text.
    expect(marks.some(mark => mark.textContent?.includes("acme.com"))).toBe(false);
  });

  it("splits mentions without losing a character", () => {
    const body = "hey @leader and @everyone, 2 spaces  here";
    expect(splitMentions(body).map(segment => segment.text).join("")).toBe(body);
    expect(mentionedIds(body)).toEqual(["leader", "everyone"]);
    expect(splitMentions("no mentions").map(segment => segment.mention)).toEqual([false]);
    expect(splitMentions(undefined as unknown as string)).toEqual([]);
  });
});

describe("composer: send, grow, cap", () => {
  const setup = (draft = "") => {
    const onSend = vi.fn();
    const onDraftChange = vi.fn();
    const view = wrap(createElement(MeshComposer, { draft, onDraftChange, onSend }));
    const textarea = screen.getByRole("textbox", { name: "Message the mesh" }) as HTMLTextAreaElement;
    return { onSend, onDraftChange, textarea, view };
  };

  it("Enter sends; Shift+Enter inserts a newline instead", () => {
    const { onSend, textarea } = setup("hello mesh");
    fireEvent.keyDown(textarea, { key: "Enter" });
    expect(onSend).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(textarea, { key: "Enter", shiftKey: true });
    expect(onSend).toHaveBeenCalledTimes(1);
  });

  it("does not send an empty or whitespace draft", () => {
    const { onSend, textarea } = setup("   ");
    fireEvent.keyDown(textarea, { key: "Enter" });
    expect(onSend).not.toHaveBeenCalled();
    expect((screen.getByRole("button", { name: "Send message" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("the send glyph sends and reports typing back", () => {
    const { onSend, onDraftChange, textarea } = setup("x");
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    expect(onSend).toHaveBeenCalledTimes(1);
    fireEvent.change(textarea, { target: { value: "xy" } });
    expect(onDraftChange).toHaveBeenCalledWith("xy");
  });

  it("grows with its text and stays capped at the max height", () => {
    const { textarea, view } = setup("one line");
    expect(textarea.style.maxHeight).toBe("240px");
    expect(textarea.style.minHeight).toBe("48px");
    // jsdom has no layout: scrollHeight is 0, so the browser-measured path is not
    // available here; the css cap (maxHeight + overflow) is what the test can hold.
    view.rerender(createElement(QueryClientProvider, { client: new QueryClient() }, createElement(MeshComposer, { draft: Array.from({ length: 40 }, (_, i) => `line ${i}`).join("\n"), onDraftChange: () => {}, onSend: () => {} })));
    const grown = screen.getByRole("textbox", { name: "Message the mesh" }) as HTMLTextAreaElement;
    expect(grown.style.maxHeight).toBe("240px");
    expect(grown.value.split("\n").length).toBe(40);
  });

  it("shows a send error instead of swallowing it", () => {
    wrap(createElement(MeshComposer, { draft: "x", onDraftChange: () => {}, onSend: () => {}, error: "thread not found" }));
    expect(screen.getByRole("alert").textContent).toBe("thread not found");
  });

  it("the + button is the shared attachment control and opens the hidden file input", () => {
    const onChange = vi.fn();
    wrap(createElement(MeshComposer, { draft: "", onDraftChange: () => {}, onSend: () => {}, attachments: [], onAttachmentsChange: onChange }));
    const input = document.querySelector("input[type=file]") as HTMLInputElement;
    expect(input).toBeTruthy();
    const click = vi.spyOn(input, "click").mockImplementation(() => {});
    fireEvent.click(screen.getByRole("button", { name: "Attach files" }));
    expect(click).toHaveBeenCalledTimes(1);
  });

  it("attachments render as the shared cards, removable, and enable sending with an empty draft", () => {
    const onSend = vi.fn();
    const onChange = vi.fn();
    const item: ComposerAttachment = { id: "a1", kind: "text", value: "notes.txt\nhello", name: "notes.txt" };
    wrap(createElement(MeshComposer, { draft: "", onDraftChange: () => {}, onSend, attachments: [item], onAttachmentsChange: onChange }));
    const sendBtn = screen.getByRole("button", { name: "Send message" }) as HTMLButtonElement;
    expect(sendBtn.disabled).toBe(false);
    fireEvent.click(sendBtn);
    expect(onSend).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Remove notes.txt" }));
    expect(onChange).toHaveBeenCalledTimes(1);
    const update = onChange.mock.calls[0][0] as (prev: ComposerAttachment[]) => ComposerAttachment[];
    expect(update([item])).toEqual([]);
  });

  it("drop and paste route through the one intake: a dropped file is read and added", async () => {
    const onChange = vi.fn();
    wrap(createElement(MeshComposer, { draft: "", onDraftChange: () => {}, onSend: () => {}, attachments: [], onAttachmentsChange: onChange }));
    const textarea = screen.getByRole("textbox", { name: "Message the mesh" });
    const file = new File(["hello"], "drop.txt", { type: "text/plain" });
    fireEvent.drop(textarea, { dataTransfer: { files: [file], types: ["Files"] } });
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    const update = onChange.mock.calls[0][0] as (prev: ComposerAttachment[]) => ComposerAttachment[];
    const added = update([]);
    expect(added).toHaveLength(1);
    expect(added[0].name).toBe("drop.txt");
  });

  it("an unsupported file shows the shared refusal sentence, not a swallowed error", async () => {
    wrap(createElement(MeshComposer, { draft: "", onDraftChange: () => {}, onSend: () => {}, attachments: [], onAttachmentsChange: () => {} }));
    const textarea = screen.getByRole("textbox", { name: "Message the mesh" });
    const weird = new File([new Uint8Array([0, 1, 2])], "thing.bin", { type: "application/octet-stream" });
    fireEvent.drop(textarea, { dataTransfer: { files: [weird], types: ["Files"] } });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/isn’t supported|isn't supported/));
  });
});

describe("live: append with dedupe", () => {
  it("appends a new message and ignores a repeated msg_id", () => {
    const first = envelope({ msg_id: "m1" });
    const once = appendMeshMessage([], first);
    expect(once).toHaveLength(1);
    expect(appendMeshMessage(once, first)).toBe(once);
    expect(appendMeshMessage(once, envelope({ msg_id: "m2" }))).toHaveLength(2);
  });

  it("falls back to the hash, then the body, when a message has no id", () => {
    const hashed = envelope({ msg_id: undefined, hash: "h1" });
    const once = appendMeshMessage([], hashed);
    expect(appendMeshMessage(once, hashed)).toBe(once);
    // A stored message never doubles by identity; without id or hash, two DIFFERENT
    // messages still both land (identity requires a pending bubble to absorb).
    const bare = envelope({ msg_id: undefined, hash: undefined, body: "same", from: "a", ts_ms: 1 });
    const bareOnce = appendMeshMessage([], bare);
    expect(appendMeshMessage(bareOnce, bare)).toHaveLength(2);
    const pending = envelope({ msg_id: "optimistic-1", hash: undefined, body: "same", from: "a", ts_ms: 1, pending: true });
    expect(appendMeshMessage([pending], { ...bare })).toHaveLength(1);
  });

  it("keeps the server order and slots a late-arriving older message first", () => {
    const sorted = sortMeshMessages([envelope({ msg_id: "b", ts_ms: 20 }), envelope({ msg_id: "a", ts_ms: 10 })]);
    expect(sorted.map(message => message.msg_id)).toEqual(["a", "b"]);
  });

  it("reads the envelope out of the broker frame and ignores other events", () => {
    const payload = envelope({ msg_id: "m9" });
    expect(meshEventEnvelope(JSON.stringify({ topic: "/mesh/s1", payload: { kind: "mesh.message", envelope: payload } }))?.msg_id).toBe("m9");
    expect(meshEventEnvelope(JSON.stringify({ topic: "/x", payload: { kind: "usage", calls: 1 } }))).toBeNull();
    expect(meshEventEnvelope("not json")).toBeNull();
    expect(meshEventEnvelope(JSON.stringify({ topic: "/y", payload: { body: "bare envelope" } }))?.body).toBe("bare envelope");
  });

  it("builds the ws url from the page origin, and reconnects after a drop", async () => {
    expect(meshStreamUrl("http://127.0.0.1:8799/mesh?thread=swarm:s1")).toBe("ws://127.0.0.1:8799/ws");
    expect(meshStreamUrl("https://console.example/")).toBe("wss://console.example/ws");
    const sockets: MeshSocket[] = [];
    const connect = (url: string) => { expect(url).toBe("ws://127.0.0.1:8799/ws"); const socket: MeshSocket = { onmessage: null, close: () => {} }; sockets.push(socket); return socket; };
    const received: MeshEnvelope[] = [];
    const client = new BackendClient("local", async () => new Response("{}"));
    const stop = openMeshStream(client, item => received.push(item), { connect, retryMs: 0, href: "http://127.0.0.1:8799/mesh" });
    expect(sockets).toHaveLength(1);
    sockets[0]!.onmessage!(new MessageEvent("message", { data: JSON.stringify({ payload: { kind: "mesh.message", envelope: envelope({ msg_id: "live-1" }) } }) }));
    expect(received.map(item => item.msg_id)).toEqual(["live-1"]);
    sockets[0]!.onclose!();
    await waitFor(() => expect(sockets).toHaveLength(2));
    stop();
  });
});

describe("the page: optimistic send", () => {
  /** The page builds its api from the backend context, so the fake is the transport. */
  const pageContext = (send: (path: string, init?: RequestInit) => Promise<unknown>) => ({
    client: new BackendClient("local", async () => new Response("{}")),
    webFetchJson: (path: string, init?: RequestInit) => {
      if (path.endsWith("/api/ops/mesh/rail")) return Promise.resolve(RAIL);
      if (path.includes("/api/ops/mesh/threads/")) return init?.method === "POST" ? send(path, init) : Promise.resolve(normalizeMeshThread({ messages: [envelope({ msg_id: "m1", ts_ms: 1, body: "first" })], has_more: false, participants: [] }));
      return Promise.reject(new Error(`unexpected ${path}`));
    },
  });

  it("shows the bubble at once, then drops it when the server has it", async () => {
    let land: (value: MeshEnvelope | null) => void = () => {};
    const sent = new Promise<MeshEnvelope | null>(resolve => { land = resolve; });
    const send = vi.fn(() => sent);
    wrap(createElement(BackendApiContext, { value: pageContext(send) as never }, createElement(MeshPage)));
    fireEvent.click(await screen.findByText("acme", { selector: "[data-mesh-thread-id] span" }));
    await screen.findByText("first");
    const input = await screen.findByRole("textbox", { name: "Message the mesh" });
    fireEvent.change(input, { target: { value: "operator here" } });
    fireEvent.keyDown(input, { key: "Enter" });
    // Optimistic: the bubble is on screen before the POST resolves.
    const optimistic = await screen.findByText("operator here");
    expect(optimistic.closest("[data-mesh-bubble]")?.getAttribute("data-mesh-optimistic")).toBe("true");
    expect(send).toHaveBeenCalledWith("/api/ops/mesh/threads/target%3Aacme", expect.objectContaining({ method: "POST", body: JSON.stringify({ body: "operator here" }) }));
    land(envelope({ msg_id: "m2", ts_ms: 2, body: "operator here", role: "operator", from: "operator" }));
    await waitFor(() => expect(document.querySelector("[data-mesh-optimistic]")).toBeNull());
  });

  it("keeps the text and says why when the send fails", async () => {
    const send = vi.fn(async () => { throw new Error("404 not found"); });
    wrap(createElement(BackendApiContext, { value: pageContext(send) as never }, createElement(MeshPage)));
    fireEvent.click(await screen.findByText("acme", { selector: "[data-mesh-thread-id] span" }));
    await screen.findByText("first");
    const input = await screen.findByRole("textbox", { name: "Message the mesh" }) as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "will fail" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("404 not found"));
    expect((screen.getByRole("textbox", { name: "Message the mesh" }) as HTMLTextAreaElement).value).toBe("will fail");
    expect(document.querySelector("[data-mesh-optimistic]")).toBeNull();
  });
});

describe("thread view: fixture data through the api boundary", () => {
  const apiFor = (thread: unknown): MeshApi => ({
    client: new BackendClient("local", async () => new Response("{}")),
    getRail: async () => normalizeMeshRail({}),
    getThread: async () => normalizeMeshThread(thread),
    sendMessage: async () => null,
  });

  it("renders a fixture page oldest-first with the participants line", async () => {
    wrap(createElement(MeshThreadView, {
      api: apiFor({ messages: [envelope({ msg_id: "m1", ts_ms: 1, body: "first" }), envelope({ msg_id: "m2", ts_ms: 2, body: "second" })], has_more: false, participants: [{ id: "agent-0001-host", role: "agent", color_idx: 0 }] }),
      threadId: "swarm:s1",
    }));
    await waitFor(() => expect(screen.getByText("first")).toBeTruthy());
    expect(screen.getByText("second")).toBeTruthy();
    expect(document.querySelector("[data-mesh-participants]")?.textContent).toBe("agent-0001-host");
  });

  it("pages backwards: has_more renders the control, a second page prepends", async () => {
    const getThread = vi.fn()
      .mockResolvedValueOnce(normalizeMeshThread({ messages: [envelope({ msg_id: "m3", ts_ms: 3, body: "newest" })], has_more: true, participants: [] }))
      .mockResolvedValueOnce(normalizeMeshThread({ messages: [envelope({ msg_id: "m1", ts_ms: 1, body: "oldest" })], has_more: false, participants: [] }));
    wrap(createElement(MeshThreadView, { api: { ...apiFor({}), getThread }, threadId: "swarm:s1" }));
    const loadMore = await screen.findByRole("button", { name: "Load earlier messages" });
    fireEvent.click(loadMore);
    await waitFor(() => expect(screen.getByText("oldest")).toBeTruthy());
    expect(getThread).toHaveBeenLastCalledWith("swarm:s1", { limit: 50, before: "m3" });
    expect(screen.queryByRole("button", { name: "Load earlier messages" })).toBeNull();
  });

  it("the DM view filters the same channel to one agent", async () => {
    wrap(createElement(MeshThreadView, {
      api: apiFor({ messages: [envelope({ msg_id: "m1", from: "agent-0001-host", to: "agent-0002-box", body: "for box" }), envelope({ msg_id: "m2", from: "agent-0001-host", to: "leader", body: "for leader" })], has_more: false, participants: [] }),
      threadId: "swarm:s1",
      dm: { swarmId: "s1", agentId: "agent-0002-box" },
    }));
    await waitFor(() => expect(screen.getByText("for box")).toBeTruthy());
    expect(screen.queryByText("for leader")).toBeNull();
  });

  it("a live envelope appears once, however many times it arrives", async () => {
    const live = envelope({ msg_id: "m2", ts_ms: 2, body: "live one" });
    const view = wrap(createElement(MeshThreadView, { api: apiFor({ messages: [envelope({ msg_id: "m1", ts_ms: 1, body: "first" })], has_more: false, participants: [] }), threadId: "swarm:s1", live: [live, live] }));
    await waitFor(() => expect(screen.getAllByText("live one")).toHaveLength(1));
    expect(view.container.querySelectorAll("[data-mesh-bubble]")).toHaveLength(2);
  });

  it("an empty thread says so; a broken response is an honest error", async () => {
    wrap(createElement(MeshThreadView, { api: apiFor({ messages: [], has_more: false, participants: [] }), threadId: "swarm:s1" }));
    await waitFor(() => expect(screen.getByText("No messages yet")).toBeTruthy());
    cleanup();
    wrap(createElement(MeshThreadView, { api: { ...apiFor({}), getThread: async () => { throw new Error("404 not found"); } }, threadId: "swarm:nope" }));
    await waitFor(() => expect(screen.getByText(/Something went wrong/)).toBeTruthy());
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });
});

describe("visual polish: sentence-case headers, deeper nesting, composer metrics", () => {
  it("section headers are sentence case with no uppercase transform", () => {
    wrap(createElement(MeshRail, { rail: RAIL, onOpen: () => {} }));
    for (const heading of document.querySelectorAll("[data-mesh-section]")) {
      expect(heading.textContent).toBe(heading.textContent === "Engagements" ? "Engagements" : "Swarms");
      expect(getComputedStyle(heading as Element).textTransform).not.toBe("uppercase");
      expect((heading as Element).className).not.toContain("uppercase");
    }
  });

  it("the swarm chat is one step under the folder and the agent rows one more", () => {
    wrap(createElement(MeshRail, { rail: RAIL, onOpen: () => {} }));
    const folderBody = document.querySelector("[data-mesh-folder-body]");
    const chatNest = folderBody?.querySelector("[data-mesh-chat-nest]");
    const chatRow = chatNest?.querySelector("[data-mesh-thread-id]");
    const agentRow = chatNest?.querySelector("[data-mesh-dm-agent]");
    // chat directly in the folder body's nest; agents inside the chat's own nested list
    expect(chatRow).toBeTruthy();
    expect(agentRow).toBeTruthy();
    expect(agentRow!.closest("[data-mesh-folder-body]")).toBe(folderBody);
    expect(agentRow!.parentElement?.className).toContain("ml-3");
    expect(chatRow!.parentElement).toBe(chatNest);
  });

  it("the composer keeps the console composer's height and radius", () => {
    wrap(createElement(MeshComposer, { draft: "", onDraftChange: () => {}, onSend: () => {} }));
    const box = document.querySelector("[data-mesh-composer]");
    expect(box?.className).toContain("rounded-xl");
    expect(box?.className).toContain("py-1.5");
    expect(box?.className).toContain("border-white/25");
  });
});
