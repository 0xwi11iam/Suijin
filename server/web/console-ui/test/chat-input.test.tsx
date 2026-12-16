// @vitest-environment jsdom
/**
 * THE ONE CHAT INPUT (operator 2026-12-15): the rebuilt HextaUI AIChatInput.
 * What it shows comes from the session runtime; a pick changes the NEXT call
 * only; attach is the shared picker; send waits for content; the animated
 * placeholder never throws and never moves under reduced motion.
 */
import { createElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";

import { ChatInput, usePlaceholderRotation, type ChatInputModel } from "../src/components/ui/chat-input";

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); });

const MODEL: ChatInputModel = {
  providerId: "anthropic",
  model: "claude-opus-4-7",
  label: "claude-opus-4-7",
  efforts: ["low", "medium", "high"],
  effort: "high",
  runningEffort: "medium",
  options: [{ id: "claude-opus-4-7", providerId: "anthropic", label: "claude-opus-4-7" }, { id: "glm-5.3", providerId: "z-ai", label: "glm-5.3" }],
};

const input = (props: Partial<Parameters<typeof ChatInput>[0]> = {}) =>
  createElement(ChatInput, { value: "", onChange: () => {}, onSubmit: () => {}, placeholder: "Message Suijin…", ...props });

/** The rotation reads out as plain text: index and line, no animation frames in the way. */
function PlaceholderProbe() {
  const lines = ["Message Suijin…", "Ask about a target…", "Start a hunt…"];
  const index = usePlaceholderRotation(lines.length, false, false);
  return <span>{`${index}:${lines[index]}`}</span>;
}

/** Base UI opens its menu from the keyboard in jsdom (pointer events need a real browser). */
const openMenu = (trigger: HTMLElement) => fireEvent.keyDown(trigger, { key: "ArrowDown" });
const menuItem = (text: string) =>
  [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find(node => node.textContent?.includes(text));

describe("the chat input's model control", () => {
  it("renders the provider icon, the model name and the effort from the runtime", () => {
    render(input({ model: MODEL }));
    expect(document.querySelector("[data-chat-input-model]")).toBeTruthy();
    expect(document.querySelector("[data-provider-icon]")).toBeTruthy();
    expect(document.querySelector("[data-chat-input-model-name]")?.textContent).toBe("claude-opus-4-7");
    expect(document.querySelector("[data-chat-input-effort]")?.textContent).toContain("high");
  });

  it("shows the effort that is running while the next call carries a different one", () => {
    render(input({ model: MODEL }));
    const effort = document.querySelector("[data-chat-input-effort]");
    expect(effort?.getAttribute("data-running-effort")).toBe("medium");
    expect(effort?.textContent).toContain("high");
  });

  it("an effort pick calls the write path with the new level and leaves the running turn alone", () => {
    const onEffortChange = vi.fn();
    render(input({ model: MODEL, onEffortChange }));
    openMenu(document.querySelector("[data-chat-input-effort]") as HTMLElement);
    fireEvent.click(menuItem("low")!);
    expect(onEffortChange).toHaveBeenCalledTimes(1);
    expect(onEffortChange).toHaveBeenCalledWith("low");
    // The running turn's level is still what is in flight: the component reports it, never rewrites it.
    expect(document.querySelector("[data-chat-input-effort]")?.getAttribute("data-running-effort")).toBe("medium");
  });

  it("a model pick hands the chosen option to the surface", () => {
    const onModelChange = vi.fn();
    render(input({ model: MODEL, onModelChange }));
    openMenu(document.querySelector("[data-chat-input-model] button") as HTMLElement);
    fireEvent.click(menuItem("glm-5.3")!);
    expect(onModelChange).toHaveBeenCalledWith({ id: "glm-5.3", providerId: "z-ai", label: "glm-5.3" });
  });

  it("hides the effort control when the model has one level", () => {
    render(input({ model: { ...MODEL, efforts: ["high"] } }));
    expect(document.querySelector("[data-chat-input-effort]")).toBeNull();
  });
});

describe("the chat input's controls", () => {
  it("attach opens the shared picker", () => {
    const onAttach = vi.fn();
    render(input({ onAttach }));
    fireEvent.click(screen.getByRole("button", { name: "Attach files" }));
    expect(onAttach).toHaveBeenCalledTimes(1);
  });

  it("there is no mic button", () => {
    render(input({ onAttach: () => {} }));
    expect(screen.queryByRole("button", { name: /microphone|mic|voice/i })).toBeNull();
  });

  it("send is disabled while empty and enabled with content", () => {
    const { rerender } = render(input({ canSend: false }));
    expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(true);
    rerender(input({ value: "hello", canSend: true }));
    expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("Enter submits, Shift+Enter does not", () => {
    const onSubmit = vi.fn();
    render(input({ value: "hello", canSend: true, onSubmit }));
    const field = screen.getByRole("textbox");
    fireEvent.keyDown(field, { key: "Enter" });
    expect(onSubmit).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(field, { key: "Enter", shiftKey: true });
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });
});

describe("the animated placeholder", () => {
  it("rotates through its lines while empty, and hides once there is text", async () => {
    vi.useFakeTimers();
    const view = render(createElement(PlaceholderProbe));
    expect(view.container.textContent).toBe("0:Message Suijin…");
    await act(async () => { await vi.advanceTimersByTimeAsync(3300); });
    expect(view.container.textContent).toBe("1:Ask about a target…");
    await act(async () => { await vi.advanceTimersByTimeAsync(3300); });
    expect(view.container.textContent).toBe("2:Start a hunt…");
    await act(async () => { await vi.advanceTimersByTimeAsync(3300); });
    expect(view.container.textContent).toBe("0:Message Suijin…");
    const { rerender } = render(input({ value: "typing", placeholder: "Message Suijin…", placeholders: ["Ask about a target…"] }));
    expect(document.querySelector("[data-chat-input-placeholder]")).toBeNull();
    rerender(input({ value: "", placeholder: "Message Suijin…" }));
    expect(document.querySelector("[data-chat-input-placeholder]")).toBeTruthy();
  });

  it("does not throw with reduced motion, and holds one line", () => {
    vi.spyOn(window, "matchMedia").mockImplementation((query: string) => ({
      matches: true, media: query, onchange: null,
      addListener: () => {}, removeListener: () => {},
      addEventListener: () => {}, removeEventListener: () => {},
      dispatchEvent: () => false,
    }) as unknown as MediaQueryList);
    vi.useFakeTimers();
    render(input({ placeholder: "Message Suijin…", placeholders: ["Ask about a target…"] }));
    const first = document.querySelector("[data-chat-input-placeholder]")?.textContent;
    vi.advanceTimersByTime(10_000);
    expect(document.querySelector("[data-chat-input-placeholder]")?.textContent).toBe(first);
  });
});
