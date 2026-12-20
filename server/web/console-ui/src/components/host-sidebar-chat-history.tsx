import { ActivityMark, ChatHistorySkeleton } from "@/console/loading-state";
import { SelectionHighlight } from "../ui/components/selection-highlight";
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from "react";
import { useNavigate } from "react-router-dom";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, Box, ChevronDown, Copy, Crosshair, Eye, Folder, MessageSquare, Monitor, MoveRight, Pencil, Play, Search, Server, Square, Trash2 } from "lucide-react";
import { useBoxes, useSwarms, useSwarmRun } from "@/ops/swarm-api";
import { IconContextMenu } from "@/console/icon-context-menu";
import { BackendDescriptorSchema, parseBackendHandshake, type BackendDescriptor } from "@/engine/shared/backend-protocol";
import { createBackendApi, localControlFetch, useBackendApi } from "@/api";
import { useBackendSelection } from "@/backend-context";
import { useTeamAccess } from "./team-access";
import { Button } from "./ui/button";
import { Disclosure } from "./ui/disclosure";
import { requestSidebarDelete } from "./sidebar-delete-dialog";
import { rememberSidebarActivity, sessionFolder, sidebarChatTitle, sortSidebarChats, type SidebarChatActivity } from "@/console/sidebar-chat-order";
import { orderSessionRail } from "@/console/session-rail-order";
import { CHAT_DRAG_MIME } from "@/console/dock-workspace";
import { createChatOnExecutionHost } from "@/console/model-source";
import { backendRouteHref, chatHostScopeKey } from "@/console/chat-host";
import { consoleSnapshotKey } from "@/console/use-console-workspace";
import { usePersistentState } from "@/lib/use-persistent-state";
import { openAppSearch } from "@/components/command-palette";
import { cn } from "@/lib/utils";

export interface PendingChatSelection { id: string; title: string; backendId: string }

interface HostHistoryProps {
  selectedId?: string;
  selectedBackendId?: string;
  onSelect?: () => void;
  onPendingChatChange?: (selection: PendingChatSelection | null) => void;
  isPendingChatCurrent?: (selection: PendingChatSelection) => boolean;
  onOpenDockChat?: (id: string, title: string, backendId: string) => void;
  onCreate?: (backendId: string) => void;
  sort?: "updated" | "name";
  filter?: string;
}

/** Lists only registered hosts; every query and action retains its host identity. */
/** The host's display name: the local machine is "This Host" - a host, never a
 *  hardcoded Mac; other hosts keep their own name. */
function hostLabel(host: { id?: string; name?: string; platform?: { os?: string } }): string {
  const named = typeof host.name === "string" ? host.name.trim() : "";
  if (host.id === "local") return "This Host";
  return named || "This Host";
}

/** The box a session files under (the backend stamps `box` on every session row). */
function boxOfSession(row: { session: unknown }): string {
  return String((row.session as { box?: string }).box || "").trim();
}

/** One box-level row: This Computer or a box, collapsed by default persistence, its
 *  contents at ONE indent level (a box can hold many swarms/engagements). */
function BoxDisclosure({ name, icon: Icon, status, rows, forceOpen }: { name: string; icon: React.ComponentType<{ className?: string }>; status?: string; rows: () => React.ReactNode; forceOpen?: boolean }) {
  const [open, setOpen] = usePersistentState<Record<string, boolean>>("host-sidebar-boxes", {});
  const isOpen = open[name] ?? (name === "This Host");
  useEffect(() => { if (forceOpen) setOpen(current => ({ ...current, [name]: true })); }, [forceOpen]);
  return <Disclosure open={isOpen} onOpenChange={value => setOpen(current => ({ ...current, [name]: value }))} className="mb-0.5" triggerClassName="group flex h-6 w-full items-center gap-1.5 rounded-[var(--radius-control)] px-2 text-xs text-muted-foreground hover:bg-muted/50" summary={<><Icon className="size-3.5 shrink-0" /><span className="min-w-0 flex-1 truncate text-left font-medium text-foreground/80">{name}</span>{status && <span className="shrink-0 text-[10px] text-muted-foreground/70">{status}</span>}<ChevronDown className="size-3 shrink-0 transition-transform group-aria-expanded:rotate-180" /></>}>
    <div className="flex flex-col gap-px pl-2">{rows()}</div>
  </Disclosure>;
}

export function HostSidebarChatHistory(props: HostHistoryProps) {
  const navigate = useNavigate();
  const selection = useBackendSelection();
  const team = useTeamAccess();
  const [sort, setSort] = usePersistentState<"updated" | "name">("host-sidebar-sort", "updated");
  const [creatingHost, setCreatingHost] = useState<string | null>(null);
  const [creationError, setCreationError] = useState("");
  const navigationVersion = useRef(0);
  // Draft renders replace page callbacks without changing the host roster.
  // Keep group props stable while actions use the latest committed closures.
  const actions = useRef(props);
  useLayoutEffect(() => { actions.current = props; }, [props]);
  const select = useCallback(() => actions.current.onSelect?.(), []);
  const pendingChatChange = useCallback((pending: PendingChatSelection | null) => actions.current.onPendingChatChange?.(pending), []);
  const pendingChatCurrent = useCallback((pending: PendingChatSelection) => actions.current.isPendingChatCurrent?.(pending) ?? true, []);
  const openDockChat = useCallback((id: string, title: string, backendId: string) => actions.current.onOpenDockChat?.(id, title, backendId), []);
  const hostId = props.selectedBackendId ?? selection?.backendId ?? "local";
  const create = useCallback((id: string) => {
    const version = ++navigationVersion.current;
    if (actions.current.onCreate) { select(); actions.current.onCreate(id); }
    else {
      if (creatingHost) return;
      setCreatingHost(id); setCreationError("");
      void createChatOnExecutionHost(id, { title: "New chat" }).then(session => {
        if (version !== navigationVersion.current) return;
        select();
        navigate(backendRouteHref(id, `/chats/${encodeURIComponent(session.id)}`));
      }).catch(error => setCreationError(error instanceof Error ? error.message : "Couldn’t create this chat. Try again.")).finally(() => setCreatingHost(null));
    }
  }, [creatingHost, navigate, select]);
  return <div className="session-rail flex h-full min-h-0 flex-col">
    {creationError && <p role="alert" className="px-2 py-1 text-xs text-destructive">{creationError}</p>}
    {/* No "Search anything" row (operator 2026-12-16): Cmd+K opens the palette. */}
    <div className="min-h-0 flex-1 overflow-y-auto p-1" aria-label="Chats by host">
      {(selection?.backends ?? []).map(host => <HostChatGroup key={host.id} host={host} navigationVersion={navigationVersion} {...props} selectedBackendId={hostId} onCreate={create} onSelect={select} onPendingChatChange={pendingChatChange} isPendingChatCurrent={pendingChatCurrent} onOpenDockChat={props.onOpenDockChat ? openDockChat : undefined} sort={sort} filter="" />)}
    </div>
  </div>;
}

const HostChatGroup = memo(function HostChatGroup({ host, navigationVersion, onSelect, onPendingChatChange, isPendingChatCurrent, onOpenDockChat, onCreate, selectedId, selectedBackendId, sort = "updated", filter = "" }: HostHistoryProps & { host: BackendDescriptor; navigationVersion: RefObject<number> }) {
  const boxes = useBoxes();
  const navigate = useNavigate();
  const currentApi = useBackendApi();
  const cache = useQueryClient();
  const team = useTeamAccess();
  const readOnly = team.enabled && team.user?.role === "viewer";
  const account = chatHostScopeKey(host.id, team.user?.workspaceId, team.user?.userId);
  const handshake = useQuery({ queryKey: ["host-sidebar-connection", account], enabled: host.id !== "local" && (!team.enabled || team.user?.role === "owner"), queryFn: async ({ signal }) => {
    const response = await localControlFetch(`/api/backends/${encodeURIComponent(host.id)}/handshake`, { signal: AbortSignal.any([signal, AbortSignal.timeout(5000)]) });
    if (!response.ok) throw new Error("Host is disconnected.");
    const value = await response.json();
    const backend = BackendDescriptorSchema.parse(value.backend);
    if (backend.id !== host.id || backend.status !== "connected") throw new Error("Host is disconnected.");
    const identity = parseBackendHandshake(value.handshake);
    return { backend, epoch: JSON.stringify([identity.engineId, identity.serverInstanceId]) };
  }, retry: false, refetchInterval: 30000, refetchOnWindowFocus: false });
  const effectiveHost = handshake.data?.backend ?? host;
  const connectionStatus = handshake.isError ? "disconnected" : effectiveHost.status;
  const epoch = handshake.data?.epoch ?? "registry";
  // Registry refreshes create fresh objects; only actual transport policy changes
  // should replace a client or invalidate its host/account-bound cache.
  const policy = JSON.stringify({ id: host.id, status: connectionStatus, protocolVersion: effectiveHost.protocolVersion, capabilities: effectiveHost.capabilities, platform: effectiveHost.platform });
  const transport = useMemo(() => ({ api: createBackendApi(host.id, JSON.parse(policy) as BackendDescriptor), disposal: undefined as ReturnType<typeof setTimeout> | undefined }), [host.id, policy, account, epoch]);
  const api = transport.api;
  useEffect(() => {
    if (transport.disposal) clearTimeout(transport.disposal);
    return () => { transport.disposal = setTimeout(() => transport.api.client.dispose(), 0); };
  }, [transport]);
  const [groupOpen, setGroupOpen] = usePersistentState(`host-sidebar-group:${host.id}`, true);
  const key = ["host-sidebar-chats", account, epoch];
  const history = useQuery({ queryKey: key, queryFn: async ({ signal }) => {
    const [live, saved] = await Promise.all([api.listConsoleSessions(signal), api.listSavedConsoleSessions(signal)]);
    return { live, saved };
  }, enabled: connectionStatus === "connected", retry: false, refetchInterval: connectionStatus === "connected" ? 10000 : false, refetchOnWindowFocus: false });
  const suppressClickUntil = useRef(0);
  const prefetchTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => { if (prefetchTimer.current) clearTimeout(prefetchTimer.current); }, []);
  const [busy, setBusy] = useState(false);
  const [openingId, setOpeningId] = useState<string | null>(null);
  const selectionVersion = navigationVersion;
  const [error, setError] = useState("");
  const activityHistory = useRef<{ account: string; values: Map<string, SidebarChatActivity> }>({ account, values: new Map() });
  if (activityHistory.current.account !== account) activityHistory.current = { account, values: new Map() };
  const rows = useMemo(() => {
    // A BARE SWARM ID IS NOT A CHAT (operator screenshots 2026-11-30): swarm and
    // leader sessions are the swarm's own surface, never chat rows.
    const isSwarmPseudo = (id: string) => /^(?:leader-)?swarm-\d{4}-(?:\d{2}-){2}\d{6}$/.test(id) || /^(?:leader-)?swarm-\d{4}-\d{6}$/.test(id);
    const live = history.data?.live.filter(session => session.status !== "closed" && !isSwarmPseudo(session.id) && (team.enabled || (selectedBackendId === host.id && selectedId === session.id) || (session.messageCount ?? 0) > 0 || session.status !== "ready")) ?? [];
    const active = new Set(history.data?.live.filter(session => session.status !== "closed").flatMap(session => [session.id, ...(session.savedId ? [session.savedId] : [])]));
    const saved = history.data?.saved.filter(session => !session.archived && !active.has(session.id) && !isSwarmPseudo(session.id) && (team.enabled || session.messageCount > 0)) ?? [];
    const remembered = rememberSidebarActivity(orderSessionRail(live, saved, history.data?.saved ?? []), activityHistory.current.values);
    return sortSidebarChats(remembered, sort, filter);
  }, [history.data, account, team.enabled, selectedBackendId, host.id, selectedId, sort, filter]);
  // AUTO TARGET FOLDERS (2026-11-23): one folder per target, derived from
  // session metadata on every render — no manual setup, no Targets section.
  const [folderState, setFolderState] = usePersistentState<Record<string, boolean>>(`host-sidebar-target-folders:${host.id}`, {});
  const folders = useMemo(() => {
    const map = new Map<string, { key: string; label: string; rows: (typeof rows)[number][]; timestamp: number; working: boolean; chat: boolean }>();
    // This Host's own folders: boxed sessions live under their box row instead.
    for (const row of rows.filter(row => !boxOfSession(row))) {
      // Not about an engagement — a chat, a question, a tool test — files together under one folder,
      // General, so it never clutters the target folders (operator 2026-11-27).
      const { key, label, general } = sessionFolder(row.session as (typeof row.session) & { targetKey?: string; targetLabel?: string; kind?: string; box?: string });
      let folder = map.get(key);
      if (!folder) { folder = { key, label, rows: [], timestamp: 0, working: false, chat: general }; map.set(key, folder); }
      folder.rows.push(row);
      folder.timestamp = Math.max(folder.timestamp, row.timestamp);
      folder.working = folder.working || (row.kind === "live" && ["working", "cancelling"].includes(row.session.status));
    }
    return [...map.values()].sort((a, b) => Number(b.chat) - Number(a.chat) || (sort === "name"
      ? a.label.localeCompare(b.label)
      : b.timestamp - a.timestamp || a.label.localeCompare(b.label)));
  }, [rows, sort]);
  const renderRow = (row: (typeof rows)[number], depth = 1) => {
        const session = row.session;
        const title = sidebarChatTitle(row);
        const isSaved = row.kind === "saved";
        const selected = openingId === session.id || selectedBackendId === host.id && selectedId === session.id;
        return <div key={row.key} data-ui-selected={selected || undefined} style={depth > 1 ? { marginLeft: (depth - 1) * 12 } : undefined} className="sidebar-history-row group relative z-10 flex min-w-0 items-start rounded-[var(--radius-control)] hover:bg-muted/50">
          <Button variant="row" size="sm" asChild className="min-w-0 flex-1 justify-start px-3 font-normal h-auto min-h-7 py-0.5">
            <a onPointerEnter={() => { if (prefetchTimer.current) clearTimeout(prefetchTimer.current); prefetchTimer.current = setTimeout(() => prefetch(session.id, isSaved), 80); }} onPointerLeave={() => { if (prefetchTimer.current) clearTimeout(prefetchTimer.current); }} onFocus={() => prefetch(session.id, isSaved)} aria-busy={openingId === session.id || undefined} href={backendRouteHref(host.id, `/chats/${isSaved ? "saved/" : ""}${encodeURIComponent(session.id)}`)} draggable={true} onDragStart={event => { suppressClickUntil.current = Number.POSITIVE_INFINITY; event.dataTransfer.setData(CHAT_DRAG_MIME, JSON.stringify({ id: session.id, sessionId: session.id, backendId: host.id, title, saved: isSaved })); event.dataTransfer.effectAllowed = "copy"; }} onDragEnd={() => { suppressClickUntil.current = Date.now() + 350; }} onClick={event => { if (Date.now() < suppressClickUntil.current) { event.preventDefault(); return; } if (!event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey && event.button === 0) { event.preventDefault(); if (isSaved) void resume(session.id, title); else { if (currentApi.client.backendId === host.id && row.kind === "live") cache.setQueryData<import("@/engine/shared").DesktopConsoleSession[]>(["console-sessions"], previous => [...(previous ?? []).filter(item => item.id !== session.id), row.session]); open(session.id, title); } } }}><span title={title} className="line-clamp-2 min-w-0 flex-1 text-left leading-snug"><span className="block whitespace-normal break-words">{title}</span></span></a>
          </Button>
          {row.kind === "live" && ["working", "cancelling"].includes(row.session.status) && <span role="status" aria-label={row.session.status === "cancelling" ? "Stopping" : "Working"} className={cn("mr-2 flex size-4 shrink-0 items-center justify-center self-start mt-[9px] text-muted-foreground", !readOnly && "group-hover:opacity-0 group-has-[:focus-visible]:opacity-0 [@media(hover:none)]:opacity-0")}><ActivityMark compact /></span>}
          {!readOnly && <Button variant="ghost" size="icon-xs" disabled={busy || unavailable} className="sidebar-history-delete absolute right-1 z-20 pointer-events-none opacity-0 text-muted-foreground hover:text-destructive group-hover:pointer-events-auto group-hover:opacity-100 group-has-[:focus-visible]:pointer-events-auto group-has-[:focus-visible]:opacity-100 [@media(hover:none)]:pointer-events-auto [@media(hover:none)]:opacity-100" aria-label={`Delete ${title}`} onClick={() => askDelete(session.id, title, isSaved)}><Trash2 className="size-3.5" /></Button>}
        </div>;
  };

  const offline = connectionStatus !== "connected";
  const unavailable = offline || history.isError;
  const open = (id: string, title: string, saved = false) => {
    selectionVersion.current++;
    setOpeningId(null);
    setError("");
    onSelect?.();
    onPendingChatChange?.(null);
    if (onOpenDockChat && !saved) onOpenDockChat(id, title, host.id);
    else navigate(backendRouteHref(host.id, `/chats/${saved ? "saved/" : ""}${encodeURIComponent(id)}`));
  };
  const resume = async (id: string, title: string) => {
    if (readOnly) { open(id, title, true); return; }
    const version = ++selectionVersion.current;
    setOpeningId(id); setError("");
    onSelect?.();
    const pending = { id, title, backendId: host.id };
    onPendingChatChange?.(pending);
    const stillSelected = () => version === selectionVersion.current && (!isPendingChatCurrent || isPendingChatCurrent(pending));
    try {
      const session = await api.resumeConsoleSession(id, {});
      cache.setQueryData<typeof history.data>(key, previous => previous ? {
        live: [...previous.live.filter(item => item.id !== session.id), session],
        saved: previous.saved,
      } : { live: [session], saved: [] });
      if (currentApi.client.backendId === host.id) cache.setQueryData<import("@/engine/shared").DesktopConsoleSession[]>(["console-sessions"], previous => [...(previous ?? []).filter(item => item.id !== session.id), session]);
      if (stillSelected()) open(session.id, session.title || title);
      void cache.invalidateQueries({ queryKey: key });
    } catch { if (stillSelected()) { setError("Couldn’t open this chat. Try again."); onPendingChatChange?.(null); } }
    finally { if (version === selectionVersion.current) setOpeningId(null); }
  };
  const prefetch = (id: string, saved: boolean) => {
    if (saved || currentApi.client.backendId !== host.id || unavailable) return;
    void cache.prefetchQuery({ queryKey: consoleSnapshotKey(host.id, id, team.user?.workspaceId, team.user?.userId), queryFn: ({ signal }) => api.getConsoleSnapshot(id, signal), staleTime: 1000, gcTime: 300000 });
  };
  const remove = async (id: string, saved: boolean) => {
    // SNAPPY (operator 2026-11-30): the row leaves the list the moment you confirm —
    // the query data is patched locally and the request runs behind it. The old flow
    // awaited the whole stop-and-unlink before the row moved; that read as lag.
    cache.setQueryData(key, (previous: { sessions?: Array<{ id: string }>; saved?: Array<{ id: string }> } | undefined) => {
      if (!previous) return previous;
      return {
        ...previous,
        sessions: (previous.sessions ?? []).filter(session => session.id !== id),
        saved: (previous.saved ?? []).filter(session => session.id !== id),
      };
    });
    // THE RESURRECTION PURGE (field 2026-12-08): the hero chip-flow seeds created
    // sessions into the ["console-sessions"] cache; a delete that only patched the
    // sidebar let the hero re-open the DELETED session from the stale cache on the
    // next submit. Same purge, same moment.
    cache.setQueryData<Array<{ id: string }>>(["console-sessions"], previous => (previous ?? []).filter(session => session.id !== id));
    // DELETING THE OPEN SESSION (beta test 2026-11-30: the page kept the deleted
    // chat's header, a frozen "Starting the hunt" row and 404 polling): tell the
    // workspace so it leaves the dead route immediately.
    window.dispatchEvent(new CustomEvent("suijin:session-deleted", { detail: { id } }));
    setError("");
    setBusy(true);
    // DELETE THROUGH THE MOUNTED API — the per-host policy instance can
    // fail capability checks and silently swallow the delete (field bug
    // 2026-11-15: trash did nothing). currentApi is the mounted backend.
    // Failures THROW so the stable shell-level dialog surfaces them.
    try { if (saved) await currentApi.deleteSavedConsoleSession(id); else await currentApi.deleteConsoleSession(id); await cache.invalidateQueries({ queryKey: key }); }
    finally { setBusy(false); }
  };
  const askDelete = (id: string, askTitle: string, saved: boolean) => {
    if (readOnly || busy) return;
    // ASK THE SHELL (field 2026-12-06): the confirm dialog lives above every route swap
    // (SidebarDeleteDialog) — a route flip can no longer close it mid-confirm.
    requestSidebarDelete({ id, title: askTitle, hostName: host.name, perform: () => remove(id, saved) });
  };
  const Icon = Server;
  if (offline && rows.length === 0) return null;
  const boxRows = boxes.data?.sandboxes ?? [];  // this row's own read (the component owns its boxes)
  // A SESSION FILES UNDER ITS BOX (operator 2026-12-18: "a box folder shows in the
  // sidebar"). The backend stamps `box` on every session; This Host keeps the ones
  // with none, each box row holds its own - same rows, one level deeper.
  // registered boxes with no live sandbox row still get their folder (the registry is durable)
  const boxNames = [...new Set([...boxRows.map(box => box.name), ...rows.map(boxOfSession).filter(Boolean)])];
  const rowsFor = (boxName: string) => rows.filter(row => (boxName ? boxOfSession(row) === boxName : !boxOfSession(row)));
  const [boxOpen, setBoxOpen] = useState<string | null>(null);
  // the box rename overlay: {id, name} while open (operator 2026-12-16: one big input)
  const [boxRename, setBoxRename] = useState<{ id: string; name: string } | null>(null);
  const { run } = useSwarmRun();
  const swarms = useSwarms();
  /** The swarm behind a folder: by target label, else by the folder's own id being a swarm id. */
  const swarmFor = (folderKey: string, folderLabel: string) =>
    (swarms.data?.swarms ?? []).find(item => (item.target_label || item.target || "").toLowerCase() === folderLabel.toLowerCase())
    ?? (swarms.data?.swarms ?? []).find(item => item.id === folderKey);
  return <div className="mb-1">
    {history.isError && !history.data ? <Button size="xs" variant="ghost" onClick={() => void history.refetch()}>Retry loading chats</Button> : history.isPending ? <ChatHistorySkeleton /> : <div className="relative isolate">
      <SelectionHighlight activeKey={`${selectedBackendId}:${openingId ?? selectedId}`} revision={rows.map(row => row.key).join(":") + JSON.stringify(folderState)} />
      <div className="flex flex-col gap-0.5">
        {/* The dev console also opens by right-click here (operator 2026-12-16): the rail's
            Memory row is the desktop-only entry; this row exists at every width. */}
        <Button variant="row" size="xs" asChild className="justify-start px-3 font-normal text-muted-foreground" onContextMenu={event => { event.preventDefault(); window.dispatchEvent(new CustomEvent("suijin-devconsole")); }}><Link to="/chats?new=1"><MessageSquare className="size-3.5" />New chat</Link></Button>
        <Button variant="row" size="xs" asChild className="justify-start px-3 font-normal text-muted-foreground"><Link to="/chats?new=1&kind=engagement"><Crosshair data-rail-icon="New engagement" className="size-3.5" />New engagement</Link></Button>
      </div>
      {/* NO "THIS HOST" LEVEL (operator 2026-12-19): the host's folders sit directly in
          the rail; only real boxes get their own level. */}
      <div className="flex flex-col gap-0.5">
        {folders.length === 0 && <p className="px-3 py-1.5 text-xs text-muted-foreground">{filter ? "No matching chats." : "No chats yet."}</p>}
        {folders.map(folder => {
          const open = folderState[folder.key] ?? true;
          const row = <Disclosure key={folder.key} open={open} onOpenChange={value => setFolderState(current => ({ ...current, [folder.key]: value }))} className="mb-0.5" triggerClassName="group flex h-6 w-full items-center gap-1.5 rounded-[var(--radius-control)] px-2 text-xs text-muted-foreground hover:bg-muted/50" summary={<><Folder className="size-3.5 shrink-0" /><span className="min-w-0 flex-1 truncate text-left font-medium text-foreground/80">{folder.label}</span><span className="shrink-0 rounded-full bg-muted px-1.5 py-0.5 font-mono text-[10px] tabular-nums">{folder.rows.length}</span><ChevronDown className="size-3 shrink-0 transition-transform group-aria-expanded:rotate-180" /></>}>
            <div className="flex flex-col gap-px pl-2">
              {folder.rows.map(row => renderRow(row))}
            </div>
          </Disclosure>;
          const swarmId = swarmFor(folder.key, folder.label)?.id ?? "";
          const swarmRunning = Boolean(swarmId) && (swarmFor(folder.key, folder.label)?.status ?? "") !== "done";
          return <IconContextMenu key={folder.key} ariaLabel={`${folder.label} menu`} entries={folder.chat ? [
            { label: "Pause / Resume", icon: <Play className="size-3.5" />, onSelect: () => void run("/api/ops/swarm/pause", { ok: "Pause requested" }) },
            { label: "Stop", icon: <Square className="size-3.5" />, onSelect: () => void run("/api/ops/swarm/stop", { ok: "Stop requested" }) },
            { label: "Delete", icon: <Trash2 className="size-3.5" />, danger: true, confirm: `Delete ${folder.label}? This permanently removes its history.`, onSelect: () => void run(`/api/ops/swarms/${encodeURIComponent(swarmId)}`, { method: "DELETE", ok: "Deleted" }) },
            { label: "Move", icon: <MoveRight className="size-3.5" />, reason: "the backend has no folder move for chats" },
            { label: "Archive", icon: <Archive className="size-3.5" />, reason: "the backend has no chat archive route" },
          ] : [
            { label: "Kill", icon: <Square className="size-3.5" />, ...(swarmId ? { onSelect: () => void run(`/api/ops/swarm/${encodeURIComponent(swarmId)}/stop`, { ok: "Kill requested" }) } : { reason: "no swarm behind this folder right now" }) },
            { label: "Message", icon: <MessageSquare className="size-3.5" />, ...(swarmId ? { onSelect: () => navigate(`/chats/leader-${encodeURIComponent(swarmId)}`) } : { reason: "no swarm behind this folder right now" }) },
            { label: "Move", icon: <MoveRight className="size-3.5" />, reason: "the backend has no swarm move" },
          ]}>{row}</IconContextMenu>;
        })}
      </div>
      {boxNames.map(boxName => {
        const box = boxRows.find(item => item.name === boxName) ?? { name: boxName, running: false, status: "" };
        // the registry id the verbs address (the box rows carry it); no id = no registry verbs
        const boxId = (box as { box_id?: string }).box_id ?? "";
        const verb = (name: string, body?: Record<string, unknown>, ok?: string) =>
          boxId ? { onSelect: () => void run(`/api/ops/boxes/registry/${encodeURIComponent(boxId)}/${name}`, { method: "POST", ...(body ? { body } : {}), ok: ok ?? `${name} requested` }) } : {};
        return <IconContextMenu key={box.name} ariaLabel={`${box.name} menu`} entries={[
          { label: "Show", icon: <Eye className="size-3.5" />, onSelect: () => setBoxOpen(box.name) },
          { label: box.running ? "Stop" : "Start", icon: box.running ? <Square className="size-3.5" /> : <Play className="size-3.5" />, onSelect: () => void run(`/api/ops/boxes/sandboxes/${encodeURIComponent(box.name)}/${box.running ? "stop" : "start"}`, { ok: box.running ? "Box stopping" : "Box starting" }) },
          ...(boxId ? [
            { label: "Rename", icon: <Pencil className="size-3.5" />, onSelect: () => setBoxRename({ id: boxId, name: box.name }) },
            { label: "Archive", icon: <Archive className="size-3.5" />, confirm: `Archive ${box.name}?`, ...verb("archive", undefined, "Box archived") },
            { label: "Duplicate", icon: <Copy className="size-3.5" />, ...verb("duplicate", undefined, "Box duplicated") },
            { label: "Export", icon: <MoveRight className="size-3.5" />, ...verb("export", { dest: "~/Desktop" }, "Box exported to your Desktop") },
            { label: "Delete", icon: <Trash2 className="size-3.5" />, danger: true, confirm: `Delete ${box.name}? Its folder and rows go together.`, ...verb("delete", undefined, "Box deleted") },
          ] : []),
        ]}><BoxDisclosure name={box.name} icon={Box} forceOpen={boxOpen === box.name} status={box.running ? "" : box.status === "starting" ? "starting" : ""} rows={() => {
          // the box's own sessions, nested one level deeper than This Host's rows
          const boxSessions = rowsFor(box.name);
          return boxSessions.length
            ? <>{boxSessions.map(row => renderRow(row, 2))}</>
            : <p className="px-3 py-2 text-xs text-muted-foreground">No chats filed under this box yet.</p>;
        }} /></IconContextMenu>;
      })}
    </div>}
    {error && <p role="alert" className="px-2 py-1 text-xs text-destructive">{error}</p>}
    {/* THE RENAME OVERLAY (operator sketch): the rest of the screen blurred, one big
        centred input holding the current name - type and press Enter to rename. */}
    {boxRename && <div role="dialog" aria-modal="true" aria-label="Rename box" data-box-rename-overlay
        className="fixed inset-0 z-[9998] grid place-items-center bg-background/60 backdrop-blur-md">
      <div className="w-[min(560px,calc(100vw-32px))] rounded-[var(--radius-panel)] border border-border bg-card p-6 shadow-2xl">
        <input
          autoFocus
          aria-label="Box name"
          className="h-14 w-full rounded-[var(--radius-control)] border border-[var(--field-border)] bg-[var(--field-surface)] px-4 text-center text-2xl font-semibold tracking-[-0.01em] text-foreground outline-none focus:border-primary"
          value={boxRename.name}
          spellCheck={false}
          onChange={event => setBoxRename(current => current ? { ...current, name: event.target.value } : current)}
          onKeyDown={event => {
            if (event.key === "Enter") {
              event.preventDefault();
              const next = boxRename.name.trim();
              setBoxRename(null);
              if (next) void run(`/api/ops/boxes/registry/${encodeURIComponent(boxRename.id)}/rename`, { method: "POST", body: { name: next }, ok: "Box renamed" });
            }
            if (event.key === "Escape") setBoxRename(null);
          }}
        />
      </div>
    </div>}
  </div>;
});
