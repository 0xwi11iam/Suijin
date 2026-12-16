import { useEffect, useRef, useState } from "react";
import { agentIndex, previewLines, shadeForAgent, type CreateSwarmState } from "./create-swarm-model";

/**
 * THE LIVE PREVIEW (operator 2026-12-16): the sidebar that would appear after
 * creation, typewritten. Only the line that changed types (the mockup's rule), a
 * deletion never types backwards, and nothing blinks. Each agent row carries its own
 * deterministic teal shade (the one shade function, shared with the real sidebar).
 */

const TYPE_STEP_MS = 16;

/** One row's typewriter: extends toward the target; a target that is not an extension
 *  of what is shown snaps (deletions and edits never type backwards). */
function useTyped(target: string): string {
  const [shown, setShown] = useState("");
  useEffect(() => {
    if (target === shown) return;
    if (!target.startsWith(shown)) { setShown(target); return; }
    const timer = window.setTimeout(() => setShown(target.slice(0, shown.length + 1)), TYPE_STEP_MS);
    return () => window.clearTimeout(timer);
  }, [target, shown]);
  return shown;
}

function PreviewRow({ line, shade }: { line: ReturnType<typeof previewLines>[number]; shade?: string }) {
  const typed = useTyped(line.text);
  return <div className={line.depth === 0 ? "mb-2 flex items-baseline whitespace-nowrap" : "flex items-baseline pl-[18px] whitespace-nowrap"} data-preview-row={line.key}>
    <span
      className={`overflow-hidden text-ellipsis ${line.depth === 0 ? "text-xl font-semibold tracking-[-0.01em]" : "text-[var(--fg-dim,inherit)]"}`}
      style={shade ? { color: shade } : undefined}
    >
      {typed || " "}
    </span>
  </div>;
}

export function TypewriterPreview({ state }: { state: CreateSwarmState }) {
  const lines = previewLines(state);
  return <div aria-live="polite" aria-label="Swarm preview" className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-auto font-mono text-base">
    {lines.map(line => <PreviewRow key={line.key} line={line} shade={line.agent ? shadeForAgent(agentIndex(line.key, state)) : undefined} />)}
  </div>;
}
