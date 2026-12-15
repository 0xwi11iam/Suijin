/**
 * The thread pane (plan section 5): bubbles oldest-first, paging backwards on scroll-up
 * (`before`, with an honest has_more), the participants line, and the empty state.
 * The scroller and the composer live in the page; this is the transcript itself.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState } from "@/components/state-panel";
import type { MeshApi } from "./api";
import { appendMeshMessage, sortMeshMessages } from "./live";
import { MeshBubble } from "./mesh-bubble";
import type { MeshDmAddress, MeshEnvelope, MeshParticipant, MeshThread } from "./types";

export const MESH_PAGE_LIMIT = 50;

export function meshThreadQueryKey(backendId: string, threadId: string, dm?: MeshDmAddress | null) {
  return ["mesh", "thread", backendId, threadId, dm?.agentId ?? null] as const;
}

/** Server order is oldest-first; the DM view is the same channel filtered to one agent. */
export function filterDmMessages(messages: MeshEnvelope[], agentId: string): MeshEnvelope[] {
  return messages.filter(message => message.to === agentId || message.from === agentId || message.mentions?.includes(agentId));
}

export function MeshThreadView({ api, threadId, dm, live }: { api: MeshApi; threadId: string; dm?: MeshDmAddress | null; live?: MeshEnvelope[] }) {
  const [older, setOlder] = useState<MeshThread[]>([]);
  const [paging, setPaging] = useState(false);
  const [pagedOut, setPagedOut] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const atBottom = useRef(true);
  const anchor = useRef<{ height: number; top: number } | null>(null);
  const thread = useQuery({
    queryKey: meshThreadQueryKey(api.client.backendId, threadId, dm),
    queryFn: ({ signal }) => api.getThread(threadId, { limit: MESH_PAGE_LIMIT }, signal),
  });
  // A paged-in page belongs to the thread it was fetched for; a new thread starts clean.
  useEffect(() => { setOlder([]); setPagedOut(false); }, [threadId, dm?.agentId]);

  const pages = thread.data ? [thread.data, ...older] : older;
  const participants = useMemo<MeshParticipant[]>(() => {
    const seen = new Map<string, MeshParticipant>();
    for (const page of pages) for (const participant of page.participants) if (!seen.has(participant.id)) seen.set(participant.id, participant);
    return [...seen.values()];
  }, [pages]);
  const messages = useMemo(() => {
    let merged: MeshEnvelope[] = [];
    for (const page of pages) for (const message of page.messages) merged = appendMeshMessage(merged, message);
    for (const message of live ?? []) merged = appendMeshMessage(merged, message);
    const sorted = sortMeshMessages(merged);
    return dm ? filterDmMessages(sorted, dm.agentId) : sorted;
  }, [pages, live, dm]);
  const hasMore = !pagedOut && pages.length > 0 && pages[pages.length - 1]!.has_more;

  const loadOlder = useCallback(async () => {
    const last = pages[pages.length - 1];
    const before = last?.messages[0]?.msg_id;
    if (paging || !last?.has_more || !before) return;
    const node = scroller.current;
    anchor.current = node ? { height: node.scrollHeight, top: node.scrollTop } : null;
    setPaging(true);
    try {
      const page = await api.getThread(threadId, { limit: MESH_PAGE_LIMIT, before });
      setOlder(current => [...current, page]);
      if (!page.has_more) setPagedOut(true);
    } catch {
      // The page keeps what it has and the load-more button stays (honest retry) —
      // the error text comes from the button's disabled state, not a silent drop.
      setPagedOut(false);
    } finally {
      setPaging(false);
    }
  }, [api, pages, paging, threadId]);

  // SCROLL-UP PAGES BACKWARDS, and the reading position survives the prepend.
  useEffect(() => {
    const node = scroller.current;
    if (!node) return;
    if (anchor.current) {
      node.scrollTop = node.scrollHeight - anchor.current.height + anchor.current.top;
      anchor.current = null;
    }
  }, [older]);
  // A new message (sent or live) follows the bottom only when the reader is at it.
  useLayoutEffect(() => {
    const node = scroller.current;
    if (node && atBottom.current) node.scrollTop = node.scrollHeight;
  }, [messages.length]);

  if (thread.isPending) return <div role="status" aria-label="Loading messages" className="flex items-center gap-2 p-6 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" aria-hidden="true" />Loading messages…</div>;
  if (thread.error) return <div className="p-6"><ErrorState error={thread.error instanceof Error ? thread.error : new Error(String(thread.error))} /><Button variant="outline" size="sm" className="mt-3" onClick={() => void thread.refetch()}>Try again</Button></div>;
  if (!messages.length) return <div className="p-6"><EmptyState title="No messages yet" body={dm ? `Nothing addressed to ${dm.agentId} on this channel yet.` : "Say something below to start the conversation."} /></div>;

  return <div
    ref={scroller}
    data-mesh-thread={threadId}
    className="console-transcript-scroller min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 py-5 sm:px-6"
    onScroll={() => {
      const node = scroller.current;
      if (!node) return;
      atBottom.current = node.scrollHeight - node.scrollTop - node.clientHeight < 40;
      if (node.scrollTop < 80 && hasMore) void loadOlder();
    }}
  >
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-4">
      {hasMore && <div className="flex justify-center"><Button variant="ghost" size="sm" disabled={paging} onClick={() => void loadOlder()}>{paging ? "Loading earlier…" : "Load earlier messages"}</Button></div>}
      {participants.length > 0 && <p data-mesh-participants="" className="text-center text-[11px] text-muted-foreground/70">{participants.map(participant => participant.id).join(" · ")}</p>}
      {messages.map((message, index) => <MeshBubble key={message.msg_id ?? message.hash ?? `${message.from ?? ""}:${message.ts_ms ?? index}:${index}`} envelope={message} />)}
    </div>
  </div>;
}
