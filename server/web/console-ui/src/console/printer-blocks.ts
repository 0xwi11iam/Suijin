/**
 * THE PRINTER'S REDUCER, out of the component so it can be tested directly.
 *
 * Two rules live here (operator 2026-12-15):
 *  - a thought's duration is the REAL span from its first delta to its last, and it
 *    stays once the thought is closed; a later thought is a NEW block;
 *  - one red block per failure episode: retry attempts update it in place.
 */

export interface PrinterEvent {
  type: string;
  sequence?: number;
  id?: string;
  occurredAt?: string;
  /** Reasoning stamps: the journal record's real thinking start/end (reload path). */
  started?: string;
  ended?: string;
  text?: string;
  content?: string;
  message?: string;
  call?: { id?: string; name?: string; arguments?: unknown };
  result?: string;
  ts?: string;
  /** Compaction: "running" while it works, "done" once the summary is in place. */
  state?: string;
  elapsedMs?: number;
  /** A retryable failure: its red block updates in place instead of stacking. */
  retry?: boolean;
  /** An interruption (the console restarted under the turn), not a provider failure. */
  interrupted?: boolean;
}

export type Block =
  | { kind: "user"; text: string; ts: string }
  | { kind: "thinking"; text: string; ts: string; started?: string; ended?: string; closed?: boolean }
  | { kind: "compacting"; state: "running" | "done"; elapsedMs?: number; ts: string }
  | { kind: "say"; text: string; ts: string }
  | { kind: "answer"; text: string; ts: string }
  | { kind: "tool"; id: string; name: string; args: unknown; output?: string; ts: string; hidden?: boolean; running?: boolean }
  | { kind: "error"; text: string; ts?: string; retrying?: boolean; retryInSecs?: number; interrupted?: boolean };

/** THE REDUCER IS INCREMENTAL: new events extend the last block when they continue
 * it (reasoning continues reasoning, deltas continue the answer) and append when
 * they start something new. Applied to the accumulated state — never a fresh
 * re-reduce — so old blocks can never vanish. */
export function applyEvents(blocks: Block[], events: PrinterEvent[]): Block[] {
  const out = [...blocks];
  for (const e of events) {
    if (!e || typeof e !== "object") continue; // a malformed journal record is skipped, not fatal
    const ts = String(e.occurredAt || e.ts || "").slice(11, 19);
    const stamp = String(e.occurredAt || "");
    switch (e.type) {
      case "user":
        out.push({ kind: "user", text: String(e.text ?? e.content ?? ""), ts });
        break;
      case "say":
        out.push({ kind: "say", text: String(e.text ?? ""), ts });
        break;
      case "compaction": {
        // A running record updates the last compacting block in place; a done record
        // closes it. The conversation continues right after - nothing else changes.
        const state = e.state === "done" ? "done" : "running";
        const elapsedMs = typeof e.elapsedMs === "number" ? e.elapsedMs : undefined;
        const last = out[out.length - 1];
        if (last && last.kind === "compacting" && last.state === "running") {
          out[out.length - 1] = { ...last, state, elapsedMs };
        } else {
          out.push({ kind: "compacting", state, elapsedMs, ts });
        }
        break;
      }
      case "reasoning-delta": {
        const last = out[out.length - 1];
        // A RECORD event (it carries started/ended) re-delivers what already streamed
        // live: ONE DELIVERY — the say rule (transcript.ts) applied to reasoning. Keep
        // its stamps, never its text again; a thought that did NOT stream has the record
        // as its only delivery, and its text lands. A live delta carries only its
        // occurredAt — the FIRST stamps the start, the LAST the end (a one-chunk thought
        // therefore has no span to show, and shows none). A record without stamps closes
        // the block too: whatever follows is a new thought, never an extension of this one.
        const recordStarted = String(e.started || "");
        const recordEnded = String(e.ended || "");
        const isRecord = Boolean(recordStarted || recordEnded);
        const text = String(e.text ?? "");
        if (last && last.kind === "thinking" && !last.closed) {
          if (isRecord) {
            if (!last.text || !(last.text === text || text.startsWith(last.text))) last.text += text;
            // THE RECORD'S STAMPS WIN: they are the backend's real first→last span,
            // not the per-delta arrival times the live stream could only approximate.
            if (recordStarted) last.started = recordStarted;
            if (recordEnded) last.ended = recordEnded;
            last.closed = true;
            if (!recordStarted) last.started = undefined;
            if (!recordEnded) last.ended = undefined;
          } else {
            last.text += text;
            if (stamp) last.ended = stamp;
          }
        } else {
          out.push({
            kind: "thinking",
            text,
            ts,
            started: recordStarted || stamp || undefined,
            ended: recordEnded || (isRecord ? undefined : stamp || undefined),
            closed: isRecord,
          });
        }
        break;
      }
      case "tool-start":
        // An unnamed call is an unknown tool with an honest label, never a crash or a blank row.
        out.push({ kind: "tool", id: String(e.call?.id ?? ""), name: typeof e.call?.name === "string" && e.call.name ? e.call.name : "unknown tool", args: e.call?.arguments, ts, running: true });
        break;
      case "tool-result": {
        const id = String(e.call?.id ?? "");
        let attached = false;
        for (let i = out.length - 1; i >= 0; i--) {
          if (out[i].kind === "tool" && (out[i] as { id: string }).id === id) {
            (out[i] as { output?: string; running?: boolean }).output = String(e.result ?? "");
            (out[i] as { running?: boolean }).running = false;  // the result landed: the spinner stops
            attached = true;
            break;
          }
        }
        if (!attached) out.push({ kind: "tool", id, name: id, args: {}, output: String(e.result ?? ""), ts });
        break;
      }
      case "tool-job": {
        // THE JOB MARKER (operator 2026-12-09): the tool block hides from the
        // frontend from this moment — its result reaches the AI silently. Match the
        // job's OWN block (same tool name, still unfinished) so two tools in flight
        // never hide the wrong one.
        const jname = String((e as { name?: string }).name ?? "");
        for (let i = out.length - 1; i >= 0; i--) {
          const b = out[i];
          if (b.kind === "tool" && !b.output && (!jname || b.name === jname)) {
            (b as { hidden?: boolean }).hidden = true;
            break;
          }
        }
        break;
      }
      case "assistant-delta": {
        const last = out[out.length - 1];
        if (last && last.kind === "answer") last.text += String(e.text ?? "");
        else out.push({ kind: "answer", text: String(e.text ?? ""), ts });
        break;
      }
      case "error": {
        // ONE RED BLOCK PER FAILURE EPISODE (operator 2026-12-15): a retryable failure
        // updates the open block in place (the latest attempt's text wins); a final
        // error after retries replaces it; anything that came between clears it, so a
        // NEW failure starts a new block. A non-retryable error is final.
        const text = String(e.message ?? "");
        const last = out[out.length - 1];
        if (e.retry) {
          // the delay the backend said it waits, so the card can count it down LIVE
          // (the text alone froze between records - "it stopped countdowning")
          const match = /retrying in (\d+(?:\.\d+)?)s/.exec(text);
          const retryInSecs = match ? Number(match[1]) : undefined;
          if (last && last.kind === "error" && last.retrying) out[out.length - 1] = { ...last, text, ts: stamp0(e), retryInSecs };
          else out.push({ kind: "error", text, ts: stamp0(e), retrying: true, retryInSecs });
        } else if (e.interrupted) {
          // THE CONSOLE RESTARTED under the turn: not a provider failure - no retry story.
          out.push({ kind: "error", text, ts: stamp0(e), interrupted: true });
        } else {
          if (last && last.kind === "error" && last.retrying) out[out.length - 1] = { kind: "error", text, ts: stamp0(e) };
          else out.push({ kind: "error", text, ts: stamp0(e) });
        }
        break;
      }
      default:
        break; // notices, phase transitions — the journal carries what matters
    }
  }
  return out;
}

export function stamp0(e: PrinterEvent): string {
  return String(e.occurredAt || e.ts || "").slice(11, 19);
}
