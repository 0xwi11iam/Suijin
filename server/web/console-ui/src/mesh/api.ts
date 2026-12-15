/**
 * The mesh API, typed and tolerant at the boundary: the server is the authority and a
 * missing field is reported as a broken response rather than flowing into a component
 * as `undefined` (the api.ts `required`/`rows` pattern).
 */
import { useCallback, useMemo } from "react";
import { useBackendApi } from "@/api";
import type { MeshEnvelope, MeshRail, MeshThread } from "./types";

function list<T>(value: T[] | undefined | null, what: string): T[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value)) throw new Error(`The engine returned an incomplete response (${what} is not a list).`);
  return value;
}

/** The rail is a tree of folders; each folder's `threads` is the only list trusted as-is. */
export function normalizeMeshRail(value: unknown): MeshRail {
  const rail = (value ?? {}) as Partial<MeshRail>;
  return {
    engagements: list(rail.engagements, "engagements").map(folder => ({ ...folder, threads: list(folder?.threads, "threads") })),
    swarms: list(rail.swarms, "swarms").map(folder => ({ ...folder, threads: list(folder?.threads, "threads") })),
  };
}

/** A thread page; an unknown id answers 404 from the server, so this only guards shape. */
export function normalizeMeshThread(value: unknown): MeshThread {
  const thread = (value ?? {}) as Partial<MeshThread>;
  if (thread.messages !== undefined && thread.messages !== null && !Array.isArray(thread.messages)) throw new Error("The engine returned an incomplete response (messages is not a list).");
  return {
    messages: list(thread.messages, "messages"),
    has_more: Boolean(thread.has_more),
    participants: list(thread.participants, "participants").filter((participant): participant is MeshThread["participants"][number] => Boolean(participant && typeof participant.id === "string")),
  };
}

/** One envelope from a POST or the live stream; anything without a body is dropped upstream. */
export function normalizeMeshEnvelope(value: unknown): MeshEnvelope | null {
  if (!value || typeof value !== "object") return null;
  const envelope = value as MeshEnvelope;
  if (typeof envelope.body !== "string") return null;
  return envelope;
}

export interface MeshThreadQuery {
  limit?: number;
  before?: string;
}

export function useMeshApi() {
  const { webFetchJson, client } = useBackendApi();
  const getRail = useCallback((signal?: AbortSignal) => webFetchJson<unknown>("/api/ops/mesh/rail", { signal }).then(normalizeMeshRail), [webFetchJson]);
  const getThread = useCallback((threadId: string, query: MeshThreadQuery = {}, signal?: AbortSignal) => {
    const params = new URLSearchParams();
    if (query.limit !== undefined) params.set("limit", String(query.limit));
    if (query.before) params.set("before", query.before);
    const suffix = params.size ? `?${params}` : "";
    return webFetchJson<unknown>(`/api/ops/mesh/threads/${encodeURIComponent(threadId)}${suffix}`, { signal }).then(normalizeMeshThread);
  }, [webFetchJson]);
  const sendMessage = useCallback((threadId: string, body: string, attachments?: Array<{ kind: string; value: string; name?: string }>) => webFetchJson<unknown>(`/api/ops/mesh/threads/${encodeURIComponent(threadId)}`, { method: "POST", body: JSON.stringify(attachments?.length ? { body, attachments } : { body }) }).then(normalizeMeshEnvelope), [webFetchJson]);
  return useMemo(() => ({ client, getRail, getThread, sendMessage }), [client, getRail, getThread, sendMessage]);
}

export type MeshApi = ReturnType<typeof useMeshApi>;
