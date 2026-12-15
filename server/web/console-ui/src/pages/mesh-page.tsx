/**
 * /mesh — the mesh chats (plan P5, MESH-CHATS-FULL-PLAN.md sections 4-5).
 *
 * Fullscreen: the console rail is already the app's; inside the page, the mesh rail
 * (~280px) lists engagements then swarms, and the thread pane holds the bubbles and the
 * composer. The page is a conversation reader, not a log viewer: a live `mesh.message`
 * from the console WS appends with dedupe, and a send is optimistic.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { MessagesSquare } from "lucide-react";
import { EmptyState } from "@/components/state-panel";
import { RenderBoundary } from "@/components/render-boundary";
import { useMeshApi, type MeshApi } from "@/mesh/api";
import { appendMeshMessage, useMeshLive } from "@/mesh/live";
import { MeshComposer } from "@/mesh/mesh-composer";
import type { ComposerAttachment } from "@/console/composer-attachments";
import { MeshRail, type MeshSelection } from "@/mesh/mesh-rail";
import { MeshThreadView } from "@/mesh/mesh-thread";
import type { MeshEnvelope } from "@/mesh/types";

interface PendingSend {
  threadId: string;
  body: string;
  local: MeshEnvelope;
}

let optimisticSeq = 0;
function optimisticEnvelope(threadId: string, body: string): MeshEnvelope {
  optimisticSeq += 1;
  return { msg_id: `optimistic-${optimisticSeq}`, ts_ms: Date.now(), channel: threadId, from: "operator", role: "operator", to: "channel", body, mentions: [], in_reply_to: null, pending: true };
}

/** The live feed, kept per thread: appends with dedupe, reconnects never re-append. */
function useThreadLive(api: MeshApi, threadId: string | null): MeshEnvelope[] {
  const [liveByThread, setLiveByThread] = useState<Record<string, MeshEnvelope[]>>({});
  const receive = useCallback((envelope: MeshEnvelope) => {
    const key = envelope.channel;
    if (!key) return;
    setLiveByThread(current => ({ ...current, [key]: appendMeshMessage(current[key] ?? [], envelope) }));
  }, []);
  useMeshLive(api.client, receive);
  return threadId ? liveByThread[threadId] ?? [] : [];
}

export function MeshPage() {
  const api = useMeshApi();
  const [params, setParams] = useSearchParams();
  const rail = useQuery({ queryKey: ["mesh", "rail", api.client.backendId], queryFn: ({ signal }) => api.getRail(signal), refetchInterval: 5000 });
  const dmAgent = params.get("agent");
  const selection: MeshSelection | null = params.get("thread") ? {
    threadId: params.get("thread")!,
    dm: dmAgent ? { swarmId: params.get("swarm") ?? "", agentId: dmAgent } : undefined,
    title: params.get("title") ?? params.get("thread")!,
  } : null;
  const [draft, setDraft] = useState("");
  const [attachments, setAttachments] = useState<ComposerAttachment[]>([]);
  const [pending, setPending] = useState<PendingSend[]>([]);
  const [sendError, setSendError] = useState("");
  const [sending, setSending] = useState(false);
  const composer = useRef<HTMLTextAreaElement>(null);

  // Leaving a thread clears its unsent text and its send error; the draft is per thread.
  useEffect(() => { setDraft(""); setAttachments([]); setSendError(""); setPending([]); }, [selection?.threadId, selection?.dm?.agentId]);
  const open = (next: MeshSelection) => {
    const query = new URLSearchParams({ thread: next.threadId, title: next.title });
    if (next.dm) { query.set("agent", next.dm.agentId); if (next.dm.swarmId) query.set("swarm", next.dm.swarmId); }
    setParams(query, { replace: false });
  };
  const threadLive = useThreadLive(api, selection?.threadId ?? null);
  const pendingForThread = pending.filter(item => item.threadId === selection?.threadId).map(item => item.local);
  const live = [...threadLive, ...pendingForThread];

  const send = async () => {
    const text = draft.trim();
    if (!selection || (!text && attachments.length === 0) || sending) return;
    const wire = attachments.map(a => ({ kind: a.kind, value: a.value, name: a.name }));
    const sentAttachments = attachments;
    const local = optimisticEnvelope(selection.threadId, text || `[${attachments.length} attachment${attachments.length === 1 ? "" : "s"}]`);
    setPending(current => [...current, { threadId: selection.threadId, body: local.body ?? "", local }]);
    setDraft(""); setAttachments([]); setSendError(""); setSending(true);
    try {
      // The stored envelope replaces the optimistic one: it arrives through the live
      // feed (deduped by msg_id) or the next thread page, so the local copy is just dropped.
      await api.sendMessage(selection.threadId, text, wire);
      setPending(current => current.filter(item => item.local.msg_id !== local.msg_id));
    } catch (cause) {
      setPending(current => current.filter(item => item.local.msg_id !== local.msg_id));
      setDraft(text);
      setAttachments(sentAttachments);
      setSendError(cause instanceof Error ? cause.message : "The message didn’t send. Try again.");
    } finally {
      setSending(false);
      composer.current?.focus();
    }
  };

  return <div data-mesh-page="" className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background text-foreground">
    <div className="flex min-h-0 flex-1 flex-col md:flex-row">
      {/* PHONE: the rail is a capped list over the thread (it scrolls inside itself);
          DESKTOP: the pinned ~280px column the sketch draws. */}
      <aside aria-label="Mesh conversations" className="flex h-[42dvh] min-h-0 w-full shrink-0 flex-col border-b border-border bg-[var(--background)] md:h-auto md:w-[280px] md:border-b-0 md:border-r">
        <div className="flex h-10 shrink-0 items-center gap-2 px-3">
          <MessagesSquare className="size-4 text-primary" aria-hidden="true" />
          <h1 className="text-sm font-medium">Mesh</h1>
        </div>
        <RenderBoundary key={api.client.backendId} label="Mesh rail">
          <MeshRail rail={rail.data} loading={rail.isPending} error={rail.error instanceof Error ? rail.error : rail.error ? new Error(String(rail.error)) : null} activeThreadId={selection?.threadId} activeDmAgent={selection?.dm?.agentId} onOpen={open} onRetry={() => void rail.refetch()} />
        </RenderBoundary>
      </aside>
      <main className="flex min-h-0 min-w-0 flex-1 flex-col">
        {selection ? <>
          <header className="flex h-10 shrink-0 items-center gap-2 border-b border-border px-4">
            <h2 className="min-w-0 truncate text-sm font-medium">{selection.title}</h2>
            {selection.dm && <span className="shrink-0 rounded-full bg-muted px-2 py-0.5 text-[10px] text-muted-foreground">DM · {selection.dm.agentId}</span>}
          </header>
          <RenderBoundary key={`${selection.threadId}:${selection.dm?.agentId ?? ""}`} label="Mesh thread">
            <MeshThreadView api={api} threadId={selection.threadId} dm={selection.dm} live={live} />
          </RenderBoundary>
          <MeshComposer draft={draft} onDraftChange={setDraft} onSend={() => void send()} sending={sending} error={sendError} attachments={attachments} onAttachmentsChange={update => setAttachments(update)} inputRef={composer} />
        </> : <div className="grid min-h-0 flex-1 place-items-center p-6">
          <EmptyState title="Pick a conversation" body="Engagements and swarms with a mesh chat are listed on the left." illustration={<MessagesSquare className="size-6 text-muted-foreground" aria-hidden="true" />} />
        </div>}
      </main>
    </div>
  </div>;
}
