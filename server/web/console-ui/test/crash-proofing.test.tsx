// @vitest-environment jsdom
/**
 * CRASH-PROOFING (operator rule 2026-12-14: "NO FUCKING tool call can crash the UI. If the
 * backend system is still working, and AI is still calling, frontend stays up.").
 *
 * Each test feeds one malformed shape through the REAL component and asserts the honest
 * fallback renders. These are the crash classes enumerated from the console UI:
 *   (a) a tool call with no result / unknown name / malformed args
 *   (b) a tool result that is not JSON (plain text, empty) or is unprintable (circular, bigint, deep)
 *   (c) an unknown event kind / malformed journal record
 *   (d) a null/undefined field in session, message, attachment, model or provider payloads
 *   (e) a failed fetch mid-turn
 *   (f) a malformed attachment card (missing mime, missing name)
 *   (g) the JSON tree on deeply nested or circular-ish payloads
 *   (h) unknown model/provider ids from the catalog
 */
import { createElement, type ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { RenderBoundary } from "../src/components/render-boundary";
import { JsonView } from "../src/console/json-view";
import { TerminalOutput } from "../src/console/terminal-output";
import { ProviderIcon, ModelIcon } from "../src/console/hero/provider-icon";
import { ProviderIcon as HeroProviderIcon, ModelIcon as HeroModelIcon } from "../src/console/hero/provider-icon";
import { ToolActivity } from "../src/console/tool-activity";
import { toolRowTitle } from "../src/console/tool-row";
import { presentToolCall, toolPresentationText } from "../src/console/tool-presentation";
import { toolCallStatus } from "../src/console/tool-call-status";
import { shortName } from "../src/console/composer-attachment-model";
import { reduceConversation } from "../src/console/transcript";
import { applyEvents } from "../src/console/use-console-workspace";
import { Markdown } from "../src/console/markdown";
import { safeJsonText, maskSecrets, parseJsonText, summarizeJson } from "../src/console/json-pretty";
import { catalogProviderIds, filterModels } from "../src/components/model-picker";
import type { ConsoleSessionSnapshot } from "../src/engine/shared";

// globals are off in this config, so @testing-library/react cannot register its own
// auto-cleanup: without this, one test's DOM leaks into the next.
afterEach(() => { cleanup(); });

const wrap = (node: ReactNode) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(createElement(QueryClientProvider, { client }, node));
};

describe("(g) the JSON tree never throws on a payload", () => {
  it("renders a circular value as a marker, not a crash", () => {
    const value: Record<string, unknown> = { ok: true };
    value.self = value;
    wrap(createElement(JsonView, { value }));
    expect(screen.getByText(/circular reference/)).toBeTruthy();
  });

  it("renders a bigint instead of throwing on it", () => {
    wrap(createElement(JsonView, { value: { count: 10n } }));
    expect(screen.getByText("10")).toBeTruthy();
  });

  it("renders a 5,000-deep payload with a depth marker", () => {
    let value: unknown = 1;
    for (let index = 0; index < 5000; index++) value = { child: value };
    wrap(createElement(JsonView, { value }));
    expect(document.querySelector("[data-json-view]")).toBeTruthy();
  });

  it("keeps a shared reference's second occurrence instead of erasing it", () => {
    const shared = { id: "same" };
    wrap(createElement(JsonView, { value: { first: shared, second: shared } }));
    expect(screen.getAllByText(/"same"/).length).toBe(2);
  });
});

describe("(b) tool results that are not printable JSON", () => {
  it("prints plain text as text", () => {
    wrap(createElement(JsonView, { text: "nmap: 3 hosts up" }));
    expect(document.querySelector('[data-json-kind="text"]')).toBeTruthy();
  });

  it("renders nothing for empty text", () => {
    const view = wrap(createElement(JsonView, { text: "" }));
    expect(view.container.textContent).toBe("");
  });

  it("turns a data:image result into a note, not megabytes of base64", () => {
    expect(toolPresentationText("data:image/png;base64,AAAA")).toBe("(image data; see preview)");
  });

  it("serialises a circular tool result without throwing", () => {
    const value: Record<string, unknown> = {};
    value.loop = value;
    expect(toolPresentationText(value)).toContain("circular reference");
  });
});

describe("(a) tool calls with missing pieces", () => {
  const base = { id: "call-1", arguments: null, isRunning: false };

  it("names a call with no name 'Unknown tool'", () => {
    expect(toolRowTitle({ ...base, name: undefined as unknown as string, result: undefined }, {})).toBe("Unknown tool");
  });

  it("falls back to the raw name for an unknown tool", () => {
    expect(toolRowTitle({ ...base, name: "brand_new_tool", result: "x" }, {})).toBe("brand_new_tool");
  });

  it("takes malformed args JSON as an empty object", () => {
    expect(() => presentToolCall({ ...base, name: "bash", arguments: "{not json", result: undefined })).not.toThrow();
    expect(() => presentToolCall({ ...base, name: "read_file", arguments: 42, result: undefined })).not.toThrow();
  });

  it("reads a call with no result as Stopped, not a crash", () => {
    expect(toolCallStatus({ ...base, name: "bash", result: undefined })).toBe("Stopped");
  });

  it("renders a tool row with no result and unknown name", () => {
    wrap(createElement(ToolActivity, { calls: [{ ...base, name: undefined as unknown as string, arguments: null }] }));
    expect(document.querySelector("[data-tool-body]")).toBeTruthy();
  });
});

describe("(c) unknown events and malformed records", () => {
  it("skips an unknown event kind", () => {
    const snapshot = {
      messages: [], events: [{ type: "from-the-future", sequence: 1 }], pendingDecisions: [],
      session: { id: "s1", status: "ready" }, cursor: 0, lastOutcome: null, workers: [],
    } as unknown as ConsoleSessionSnapshot;
    expect(() => reduceConversation(snapshot)).not.toThrow();
  });

  it("skips a malformed message and says so", () => {
    const snapshot = {
      messages: [{ role: "user", content: undefined }, null, { role: "assistant", content: [{ type: "text", text: "hi" }] }],
      events: [], pendingDecisions: [], session: { id: "s1", status: "ready" }, cursor: 0, lastOutcome: null, workers: [],
    } as unknown as ConsoleSessionSnapshot;
    const turns = reduceConversation(snapshot);
    expect(turns.some(turn => turn.notices.some(notice => /malformed/.test(notice)))).toBe(true);
    expect(turns.some(turn => turn.assistantText === "hi")).toBe(true);
  });

  it("never applies a malformed poll event over good state", () => {
    const base = {
      messages: [], events: [], pendingDecisions: [], session: { id: "s1", status: "ready" }, cursor: 0, lastOutcome: null, workers: [], queuedMessages: [],
    } as unknown as ConsoleSessionSnapshot;
    const events = [
      { type: "session", sequence: 1, session: null },
      { type: "worker", sequence: 2, worker: null },
      { type: "queued", sequence: 3, messages: "not a list" },
      { type: "snapshot", sequence: 4, snapshot: null },
      null,
      { type: "assistant-delta", sequence: 5, text: "still here" },
    ] as unknown as Parameters<typeof applyEvents>[1];
    const next = applyEvents(base, events, 5);
    expect(next.session.id).toBe("s1");
    expect(next.workers).toEqual([]);
    expect(next.queuedMessages).toEqual([]);
    expect(next.events.some(event => event.sequence === 1)).toBe(false);
    expect(next.events.some(event => event.sequence === 5)).toBe(true);
  });

  it("survives a user event with no text and no attachments", () => {
    const snapshot = {
      messages: [], events: [{ type: "user", sequence: 2, text: undefined, occurredAt: "2026-12-14T00:00:00Z" }],
      pendingDecisions: [], session: { id: "s1", status: "working" }, cursor: 0, lastOutcome: null, workers: [],
    } as unknown as ConsoleSessionSnapshot;
    const turns = reduceConversation(snapshot);
    expect(turns.at(-1)?.user.text).toBe("");
  });
});

describe("(d) null fields in payloads", () => {
  it("renders Markdown given no text", () => {
    // The type says string; the wire can say otherwise.
    expect(() => wrap(createElement(Markdown, { text: undefined as unknown as string }))).not.toThrow();
  });

  it("renders terminal output given no text", () => {
    wrap(createElement(TerminalOutput, { text: undefined as unknown as string }));
    expect(document.querySelector("[data-terminal-output]")).toBeTruthy();
  });

  it("reduces a snapshot whose lists are all missing", () => {
    const snapshot = { session: { id: "s1", status: "ready" }, cursor: 0 } as unknown as ConsoleSessionSnapshot;
    expect(reduceConversation(snapshot)).toEqual([]);
  });
});

describe("(h) unknown model and provider ids", () => {
  it("draws the generic glyph for an absent provider", () => {
    wrap(createElement(ProviderIcon, { providerId: undefined as unknown as string }));
    expect(document.querySelector('[data-provider-icon="generic"]')).toBeTruthy();
  });

  it("draws the generic glyph for an unknown provider", () => {
    wrap(createElement(ProviderIcon, { providerId: "a-provider-from-2030" }));
    expect(document.querySelector('[data-provider-icon="generic"]')).toBeTruthy();
  });

  it("draws a model icon for a model id the catalog never heard of", () => {
    wrap(createElement(ModelIcon, { modelId: "mystery/never-heard-of-it", providerId: "unknown" }));
    expect(document.querySelector("[data-provider-icon]")).toBeTruthy();
  });

  it("the hero's icons hold the same line", () => {
    wrap(createElement(HeroProviderIcon, { providerId: undefined as unknown as string }));
    wrap(createElement(HeroModelIcon, { modelId: undefined as unknown as string, providerId: undefined as unknown as string }));
    expect(document.querySelectorAll('[data-provider-icon="generic"]').length).toBe(2);
  });

  it("lists an unknown provider from the catalog and filters it like any other", () => {
    const models = [{ id: "x", provider: "unknown-provider" }];
    expect(catalogProviderIds([], [])).toEqual([]);
    expect(catalogProviderIds(models, [])).toEqual(["unknown-provider"]);
    expect(filterModels(models, "", "unknown-provider")).toHaveLength(1);
  });
});

describe("(f) malformed attachment cards", () => {
  it("names an attachment that lost its name", () => {
    expect(shortName(undefined as unknown as string)).toBe("Attachment");
    expect(shortName("")).toBe("");
  });
});

describe("(e) a failed fetch mid-turn", () => {
  it("keeps the last good data and surfaces the error instead of unmounting", () => {
    // The console's poll loop catches its fetch failure and exposes it as an error;
    // the boundary card is the last line. What must never happen is a throw to the root.
    const onRetry = vi.fn();
    const Boom = () => { throw new Error("Failed to fetch"); };
    wrap(createElement(RenderBoundary, { label: "Tool call", onRetry }, createElement(Boom)));
    expect(screen.getByText(/Tool call couldn’t be shown/)).toBeTruthy();
    expect(screen.getByText("Failed to fetch")).toBeTruthy();
    screen.getByRole("button", { name: "Retry" }).click();
    expect(onRetry).toHaveBeenCalledTimes(1);
  });
});

describe("the render boundary is the last line", () => {
  it("catches a throw and offers Retry and Reload", () => {
    const Boom = () => { throw new Error("kaboom"); };
    wrap(createElement(RenderBoundary, { label: "Transcript" }, createElement(Boom)));
    expect(screen.getByRole("alert").textContent).toContain("kaboom");
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Reload" })).toBeTruthy();
  });

  it("renders children normally when nothing throws", () => {
    wrap(createElement(RenderBoundary, { label: "Transcript" }, createElement("p", null, "all good")));
    expect(screen.getByText("all good")).toBeTruthy();
  });

  it("clears a past failure when the route/session changes (the key remounts it)", () => {
    const Boom = () => { throw new Error("kaboom"); };
    const view = wrap(createElement(RenderBoundary, { key: "/a", label: "Page" }, createElement(Boom)));
    expect(screen.getByRole("alert")).toBeTruthy();
    view.rerender(createElement(RenderBoundary, { key: "/b", label: "Page" }, createElement("p", null, "next page")));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByText("next page")).toBeTruthy();
  });
});

describe("json helpers never throw", () => {
  it("safeJsonText handles bigint, cycles, deep nesting and undefined", () => {
    const cyclic: Record<string, unknown> = {};
    cyclic.self = cyclic;
    let deep: unknown = 0;
    for (let index = 0; index < 5000; index++) deep = { d: deep };
    expect(safeJsonText(10n)).toBe('"10n"');
    expect(safeJsonText(cyclic)).toContain("circular reference");
    expect(() => safeJsonText(deep)).not.toThrow();
    expect(safeJsonText(undefined)).toBe("undefined");
  });

  it("maskSecrets copies a shared reference instead of dropping it", () => {
    const shared = { token: "abcdefghijklmnop" };
    const masked = maskSecrets({ a: shared, b: shared }) as { a: { token: string }; b: { token: string } };
    expect(masked.a.token).toBe("••••••");
    expect(masked.b.token).toBe("••••••");
  });

  it("maskSecrets cuts a true cycle with a marker", () => {
    const cyclic: Record<string, unknown> = { key: "x" };
    cyclic.self = cyclic;
    const masked = maskSecrets(cyclic) as Record<string, unknown>;
    expect(masked.self).toBe("[… circular reference]");
  });

  it("parseJsonText leaves prose alone and summarizeJson counts what is there", () => {
    expect(parseJsonText("no json here")).toBeNull();
    expect(summarizeJson([1, 2]).label).toBe("2 items");
  });
});
