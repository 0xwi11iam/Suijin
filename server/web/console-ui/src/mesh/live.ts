/**
 * The mesh live feed: the console WS stream (`/ws`), event kind `mesh.message`
 * (plan section 4). One socket per mounted page; a dropped socket reconnects with a
 * short backoff, and a closed page aborts for good.
 *
 * The broker frames are `{topic, payload}` (server.py's `/ws` twin). The mesh event
 * may arrive as the envelope itself or wrapped one level (`payload.envelope`,
 * `payload.message`) as the backend settles the exact frame; both are unwrapped here
 * so the page only ever sees envelopes. Anything else on the stream is ignored.
 */
import { useEffect, useRef } from "react";
import type { BackendClient } from "@/lib/backend-client";
import { normalizeMeshEnvelope } from "./api";
import type { MeshEnvelope } from "./types";

export const MESH_EVENT_KIND = "mesh.message";

export interface MeshSocket {
  onmessage: ((event: MessageEvent) => void) | null;
  onclose?: (() => void) | null;
  onerror?: (() => void) | null;
  close: () => void;
}

/** Same-origin ws URL for the console stream (`/ws` is mounted at the server root). */
export function meshStreamUrl(href: string): string {
  const url = new URL("/ws", href);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  return url.toString();
}

/** The envelope in a broker frame, or null when the frame is not a mesh message. */
export function meshEventEnvelope(raw: unknown): MeshEnvelope | null {
  let frame = raw;
  if (typeof frame === "string") {
    try { frame = JSON.parse(frame); } catch { return null; }
  }
  if (!frame || typeof frame !== "object") return null;
  const record = frame as Record<string, unknown>;
  const payload = (record.payload && typeof record.payload === "object" ? record.payload : record) as Record<string, unknown>;
  const kind = String(payload.kind ?? payload.event ?? payload.type ?? "");
  const candidate = payload.envelope ?? payload.message ?? payload;
  if (kind && kind !== MESH_EVENT_KIND && !(candidate && typeof candidate === "object" && "body" in candidate)) return null;
  return normalizeMeshEnvelope(candidate);
}

/** Append one envelope, ignoring a message the page already holds (optimistic echo, paging overlap). */
export function appendMeshMessage(messages: MeshEnvelope[], incoming: MeshEnvelope): MeshEnvelope[] {
  const id = incoming.msg_id;
  if (id && messages.some(message => message.msg_id === id)) return messages;
  // No id yet (an optimistic bubble) or the stored copy of one: the hash, then the
  // sender+body+time identity, still keeps a message from rendering twice.
  const hash = incoming.hash;
  if (hash && messages.some(message => message.hash === hash)) return messages;
  if (messages.some(message => message.pending && message.body === incoming.body && message.from === incoming.from && message.ts_ms === incoming.ts_ms)) return messages;
  return [...messages, incoming];
}

/** Oldest first: the server's order is kept, a stray out-of-order live message is slotted in. */
export function sortMeshMessages(messages: MeshEnvelope[]): MeshEnvelope[] {
  return messages
    .map((message, index) => ({ message, index }))
    .sort((left, right) => (Number(left.message.ts_ms ?? 0) - Number(right.message.ts_ms ?? 0)) || left.index - right.index)
    .map(item => item.message);
}

export interface MeshStreamOptions {
  /** Swappable in tests (jsdom has no WebSocket). */
  connect?: (url: string) => MeshSocket;
  /** Retry delay after a dropped socket; tests pass 0 to reconnect at once. */
  retryMs?: number;
  href?: string;
}

/** A WS-backed source; returns the unsubscribe. */
export function openMeshStream(client: BackendClient, onEnvelope: (envelope: MeshEnvelope) => void, options: MeshStreamOptions = {}): () => void {
  const connect = options.connect ?? (url => new WebSocket(url) as MeshSocket);
  const retryMs = options.retryMs ?? 2000;
  const href = options.href ?? (typeof window === "undefined" ? "http://localhost/" : window.location.href);
  const controller = new AbortController();
  const signal = AbortSignal.any([controller.signal, client.signal]);
  let socket: MeshSocket | null = null;
  let retry: ReturnType<typeof setTimeout> | undefined;
  const url = meshStreamUrl(href);
  const open = () => {
    if (signal.aborted) return;
    const next = connect(url);
    socket = next;
    next.onmessage = event => {
      const envelope = meshEventEnvelope(event.data);
      if (envelope) onEnvelope(envelope);
    };
    const reconnect = () => { if (!signal.aborted) retry = setTimeout(open, retryMs); };
    next.onclose = reconnect;
    next.onerror = reconnect;
  };
  open();
  signal.addEventListener("abort", () => { if (retry) clearTimeout(retry); socket?.close(); }, { once: true });
  return () => controller.abort();
}

/** Subscribe while mounted; the handler reads through a ref so a re-render never re-opens the socket. */
export function useMeshLive(client: BackendClient, onEnvelope: (envelope: MeshEnvelope) => void, options: MeshStreamOptions = {}): void {
  const latest = useRef(onEnvelope);
  latest.current = onEnvelope;
  const optionsRef = useRef(options);
  optionsRef.current = options;
  useEffect(() => openMeshStream(client, envelope => latest.current(envelope), optionsRef.current), [client]);
}
