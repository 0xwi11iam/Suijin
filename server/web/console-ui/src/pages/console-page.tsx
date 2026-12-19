import { NewChatButton } from "@/components/new-chat-button";
import { dockWorkspaceStorageKey } from "@/console/dock-chat-state";
import { ChatDetailsPopover } from "@/console/chat-details-popover";
import { isRequestCancellation } from "@/lib/request-cancellation";
import { setWebTheme } from "@/lib/web-theme";
import { useAppNotice } from "@/components/app-notice";
import { staleSessionRecovery, type SessionAlias } from "@/console/session-recovery";
import { Textarea } from "@/components/ui/textarea";
import { createPortal } from "react-dom";
import { useSidebarHistory } from "@/components/sidebar-history";
import { openAppSearch } from "@/components/command-palette";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactElement, type ReactNode, cloneElement, Fragment } from "react";
import { Link, useNavigate, useParams, useSearchParams, type NavigateFunction, type NavigateOptions, type To } from "react-router-dom";
import { useQuery, useQueryClient, QueryClientProvider } from "@tanstack/react-query";
import { findCommand, SLASH_COMMANDS } from "@/engine/shared/slash-commands";
import type { ConsoleSessionSnapshot, ConsolePublicExport, DesktopConsoleSession, HarnessSnapshot, ConsoleCreateSessionInput } from "@/engine/shared";
import { BackendDescriptorSchema, parseBackendHandshake } from "@/engine/shared/backend-protocol";
import { DEFAULT_AUTONOMY_MODE } from "@/engine/shared/desktop-console";
import { Copy, Download, Menu, MoreHorizontal, Trash2, Pencil, Eraser, X, Users, Globe, Loader2 } from "lucide-react";
import { createBackendApi, localControlFetch, useBackendApi } from "@/api";
import { BackendApiContext, BackendSelectionContext, useBackendSelection } from "@/backend-context";
import { ChatBackendScope, ChatHostSelectionScope } from "@/chat-backend-scope";
import { chatResourceKey, parseChatResourceKey, backendRouteHref } from "@/console/chat-host";
import { createChatOnExecutionHost, configureChatRuntime } from "@/console/model-source";
import { HostSidebarChatHistory, type PendingChatSelection } from "@/components/host-sidebar-chat-history";
import { useTeamAccess } from "@/components/team-access";
import { Button } from "@/components/ui/button";
import { Tooltip } from "@/components/ui/tooltip";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { Disclosure } from "@/components/ui/disclosure";
import { Input } from "@/components/ui/input";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { usePersistentState } from "@/lib/use-persistent-state";
import { ConversationSkeleton } from "@/console/loading-state";
import { recoveredProviderError } from "@/console/connection-recovery";
import { consoleErrorMessage, needsProviderSignIn, needsModelSourceReconnect } from "@/console/provider-error";
import { TeamCollaboration } from "@/console/team-collaboration";
import { AgentsPanel } from "@/console/agents-panel";
import { BrowserPreviews } from "@/console/browser-previews";
import { DockWorkspace, type DockPanelId } from "@/console/dock-workspace";
import { reconcileDockChatState } from "@/console/dock-chat-state";
import { ChatPrinter, type PrinterEvent } from "@/console/chat-printer";
import { EngagementDetailPanel } from "@/ops/engagements";
// THE LANDING IS OURS NOW (operator 2026-12-07): 0's iframe hero is gone — the ported
// SuijinHome renders natively in the console, same contract, no postMessage seam.
import { SuijinHome, type HeroBridge, type HeroSubmitMessage } from "@/console/hero/suijin-home";
import { HERO_DEFAULT_KIND, type HeroKind, type HeroMode, type HeroPermissions } from "@/console/hero/protocol";
import { attachmentFileContent, type ComposerAttachment } from "@/console/composer-attachment-model";
import { sessionLabel } from "@/console/chat-label";

import { ConsoleInspector } from "@/console/inspector";
import { addFindingToDraft } from "@/console/finding-context";
import type { FindingRecord } from "@/types";
import { consoleSnapshotKey, useConsoleWorkspace } from "@/console/use-console-workspace";
import type { SettingsResponse } from "@/components/console-control/contracts";
import { JsonView } from "@/console/json-view";
import { RenderBoundary } from "@/components/render-boundary";

interface FeedbackResult { saved: boolean; path?: string; submitted: boolean; previewId?: string; preview?: { url: string; body: unknown; headers: unknown; warnings: string[] }; error?: string }
type ConfirmAction = { kind: "close" | "clear" | "delete" | "delete-live" | "drain"; id: string; title: string };

type EmbeddedDockView = { actions: ReactNode; panels: Record<DockPanelId, ReactNode>; activePanel: DockPanelId | null; select: (panel:DockPanelId|null)=>void };
interface ConsolePageProps {
  embeddedSessionId?:string; embeddedBackendId?:string;
  onOpenDockChat?:(id:string,title:string,backendId?:string)=>void;
  onCloseDockChat?:(key:string)=>void;
  onDockViewChange?:(key:string,view:EmbeddedDockView)=>void;
  onDockRosterChange?:(backendId:string,sessions:DesktopConsoleSession[])=>void;
  onDockSessionResolved?:(backendId:string,oldId:string,session:DesktopConsoleSession)=>void;
}
function ChatTeamPresence({ sessionId, workerId, client }: { sessionId: string; workerId: string | null; client: ReturnType<typeof useBackendApi>["teamClient"] }) {
  const [drafts] = usePersistentState<Record<string, string>>("0-console-drafts", {});
  const value = drafts?.[`${sessionId}:${workerId ?? "root"}`];
  return <TeamCollaboration sessionId={sessionId} client={client} draft={typeof value === "string" ? value : ""} />;
}

export function ConsolePage(props:ConsolePageProps = {}) {
  const {client}=useBackendApi();
  const [query]=useSearchParams();
  const owner=useTeamAccess();
  const accountKey=`${owner.user?.workspaceId??"personal"}:${owner.user?.userId??"personal"}`;
  const backendId=props.embeddedBackendId ?? query.get("host") ?? client.backendId;
  return <ChatBackendScope key={`${backendId}:${accountKey}`} backendId={backendId}><ConsolePageContent {...props} /></ChatBackendScope>;
}
function ConsolePageContent({embeddedSessionId,embeddedBackendId,onOpenDockChat,onCloseDockChat,onDockViewChange,onDockRosterChange,onDockSessionResolved}:ConsolePageProps) {
  const scopedApi=useBackendApi();
  const { client, teamClient, archiveConsoleSession, closeConsoleSession, configureConsoleSession, controlConsoleSession, deleteConsoleSession, deleteSavedConsoleSession, exportConsoleSession, resolveConsoleDecision, resumeConsoleSession, sendConsoleMessage, stopConsoleWorker, webFetchJson, getConsoleSnapshot } = scopedApi;
  const queryClient=useQueryClient();
  const backendRegistry=useBackendSelection();
  const team = useTeamAccess();
  const readOnlyTeam = team.enabled && team.user?.role === "viewer";
  const { sessionId: routeSessionId } = useParams<{ sessionId: string }>();
  const sessionId = embeddedSessionId ?? routeSessionId;
  const embedded = Boolean(embeddedSessionId);
  const [search, setSearch] = useSearchParams();
  const routeNavigate=useNavigate();
  const navigate=useCallback(((to:To|number,options?:NavigateOptions)=>{
    if(typeof to === "number")return routeNavigate(to);
    if(typeof to === "string" && /^\/console(?:[/?#]|$)/.test(to)) {
      const owned=new URL(to,window.location.origin);owned.searchParams.set("host",client.backendId);
      return routeNavigate(`${owned.pathname}${owned.search}${owned.hash}`,options);
    }
    return routeNavigate(to,options);
  }) as NavigateFunction,[routeNavigate,client.backendId]);
  const [embeddedWorkerId,setEmbeddedWorkerId] = useState<string|null>(null);
  const workerId = embedded ? embeddedWorkerId : search.get("worker");
  const workspace = useConsoleWorkspace(sessionId, workerId);
  const [sessionAliases, setSessionAliases] = usePersistentState<Record<string, SessionAlias>>("0-console-session-aliases", {});
  const justCreated = useRef<string | null>(null); // sessions we spawned this load — heartbeat lag ≠ deleted
  const [recoveringSession, setRecoveringSession] = useState(false);
  const [heroPermissions, setHeroPermissions] = usePersistentState<HeroPermissions>("hero-permissions", "exploitation");
  const [heroMode, setHeroMode] = usePersistentState<HeroMode>("hero-mode", "vdp");
  // The KIND is deliberately not persisted (operator 2026-11-27): the landing is a new chat
  // every time it opens, unless the link says engagement. Permissions and mode are remembered.
  const [heroKind, setHeroKind] = useState<HeroKind>(() => (search.get("kind") === "engagement" ? "engagement" : HERO_DEFAULT_KIND));
  useEffect(() => {
    if (search.get("new") === "1") setHeroKind(search.get("kind") === "engagement" ? "engagement" : HERO_DEFAULT_KIND);
  }, [search]);
  const [heroAttachments, setHeroAttachments] = useState<ComposerAttachment[]>([]);
  // The landing frame hands over a whole submission. `submit` reads the hero settings from this
  // ref rather than its render closure, so a session is never created with the previous selection.
  const heroSettings = useRef({ permissions: heroPermissions, mode: heroMode, kind: heroKind, attachments: heroAttachments, model: undefined as string | undefined, box: undefined as string | undefined });
  heroSettings.current = { permissions: heroPermissions, mode: heroMode, kind: heroKind, attachments: heroAttachments, model: heroSettings.current.model, box: heroSettings.current.box };
  // The landing waits to hear whether its submission became a session; it keeps the text if not.
  const heroBridge = useRef<HeroBridge | null>(null);
  // A session deleted from the SIDEBAR while it is open here: leave the dead route
  // at once (beta test 2026-11-30: ghost header + frozen Starting row + 404 polls).
  useEffect(() => {
    const onDeleted = (event: Event) => {
      const id = (event as CustomEvent<{ id: string }>).detail?.id;
      if (id && (sessionId === id || location.pathname === `/chats/${id}`)) navigate("/", { replace: true });
    };
    window.addEventListener("suijin:session-deleted", onDeleted);
    return () => window.removeEventListener("suijin:session-deleted", onDeleted);
  }, [sessionId, navigate]);
  // A DEAD URL IS THE HERO (operator 2026-12-06): the route session answered 404 — deleted
  // while open, or a stale link. Home, immediately; never a ghost shell.
  useEffect(() => {
    if (sessionId && workspace.snapshotGone && !embedded) navigate("/", { replace: true });
  }, [sessionId, workspace.snapshotGone, embedded, navigate]);

  const startFromHero = (submission: HeroSubmitMessage) => {
    // ONE PATH (field 2026-11-17: this used to create the session AND
    // submit, while the composer's create-at-submit also fired from the
    // stale closure — two creates, the prompt bubble doubled). The
    // composer submit owns creation: draft + submit is enough.
    if (!submission.text.trim()) return;
    heroSettings.current = { permissions: submission.permissions, mode: submission.mode, kind: submission.kind, attachments: submission.attachments, model: submission.model, box: submission.box };
    setHeroPermissions(submission.permissions);
    setHeroMode(submission.mode);
    setHeroKind(submission.kind);
    setHeroAttachments(submission.attachments);
    workspace.setRootDraft(submission.text);
    void submit(true);
  };
  useEffect(() => {
    if (!workspace.sessionsLoaded) return;
    setSessionAliases(previous => {
      const next = { ...previous }; let changed = false;
      for (const session of workspace.sessions) {
        const alias = { savedId: session.savedId ?? session.id, messageCount: session.messageCount };
        if (next[session.id]?.savedId !== alias.savedId || next[session.id]?.messageCount !== alias.messageCount) { next[session.id] = alias; changed = true; }
      }
      return changed ? next : previous;
    });
  }, [workspace.sessionsLoaded, workspace.sessions, setSessionAliases]);
  useEffect(() => {
    if (!sessionId || !workspace.sessionsLoaded || !workspace.savedLoaded) return;
    const plan = staleSessionRecovery(sessionId, workspace.sessions, workspace.saved, sessionAliases);
    if (!plan) return;
    const key = `${client.backendId}:${sessionId}`;
    // THE GUARD SURVIVES REMOUNTS (field 2026-12-06): a ref reset on every remount, and the
    // dock/route remounts exactly during the stale window — each remount re-fired a
    // resume-as-create against the backend (the double-fire the server's echo window was
    // papering over). A short module-level window absorbs the remount storm but never
    // blocks a legitimate later recovery (delete the live chat, reopen the saved one).
    const lastAttempt = recoveryAttempts.get(key) ?? 0;
    if (Date.now() - lastAttempt < 5_000) return;
    recoveryAttempts.set(key, Date.now());
    const recover = async () => {
      setRecoveringSession(true);
      try {
      let replacement = plan.kind === "live" ? workspace.sessions.find(session => session.id === plan.id) : undefined;
      if (!replacement && plan.kind === "saved") {
        if (readOnlyTeam) { if(!embedded) navigate(`/chats/saved/${plan.id}`, { replace: true }); return; }
        replacement = await workspace.perform(() => resumeConsoleSession(plan.id, {}), sessionId);
      }
      if (!replacement && plan.kind === "blank" && !readOnlyTeam) {
        // BLANK ≠ STALE (field 2026-11-17: every brand-new session has
        // messageCount 0, so "recovery" saw fresh chats as stale blanks and
        // created ANOTHER empty session — the phantom second chat). There is
        // nothing to recover: go home instead of creating anything.
        if (justCreated.current === plan.id) return; // heartbeat lag ≠ deleted
        // THE SNAPSHOT IS PROOF (operator 2026-12-01, "sometimes it goes back to this hero
        // page for random reasons"): a fresh engagement is messageCount 0 and is not in the
        // sessions list until its first journal record — the blank branch then navigated
        // home and flashed the hero over a session that was rendering fine.
        if (workspace.snapshot?.session?.id === plan.id) return;
        // THE OPERATOR CLICKED SOMETHING THAT POINTS HERE (walk 2026-11-29: the
        // engagement card landed on the hero because the fresh session was still
        // "blank" at the instant of the click). If the session exists in the
        // workspace, open it — a real id is not a phantom.
        const existing = workspace.sessions.find(session => session.id === plan.id);
        if (existing) { replacement = existing; }
        else {
          // NEVER LEAVE THE ROUTE (operator 2026-12-01, screenshot 2: "sometimes it goes back to
          // this hero page for random reasons"). This branch navigated home when a just-created
          // session was not yet listed — the sessions poll lags the create by a beat, so the page
          // flashed the landing over a perfectly live chat. The route keeps its session; the
          // snapshot fills in on the next poll.
          return;
        }
      }
      if (!replacement) return;
      workspace.remapDrafts(sessionId, replacement.id);
      setSessionAliases(previous => ({ ...previous, [sessionId]: { savedId: plan.durableId, messageCount: replacement!.messageCount }, [replacement!.id]: { savedId: replacement!.savedId ?? plan.durableId, messageCount: replacement!.messageCount } }));
      workspace.dismissError();
      if(embedded) onDockSessionResolved?.(client.backendId,sessionId,replacement);
      else navigate(`/chats/${replacement.id}${search.toString() ? `?${search}` : ""}`, { replace: true });
      } finally { setRecoveringSession(false); }
    };
    void recover();
  }, [embedded, sessionId, workspace.sessionsLoaded, workspace.savedLoaded, workspace.sessions, workspace.saved, sessionAliases, client.backendId, readOnlyTeam, navigate, resumeConsoleSession, search]);
  const dockLegacyKey = `0-console-dock-view:${sessionId ?? "new"}`;
  const durableSessionId = workspace.sessions.find(session => session.id === sessionId)?.savedId ?? (sessionId ? sessionAliases[sessionId]?.savedId : undefined) ?? sessionId;
  // Embedded views must never reconcile the root layout out of the shared store.
  const dockPersistenceKey = dockWorkspaceStorageKey({ backendId: client.backendId, embeddedSessionId, workspaceId: team.user?.workspaceId, userId: team.user?.userId });
  const [extraChatIds,setExtraChatIds] = usePersistentState<Array<{id:string;title:string;savedId?:string;backendId?:string}>>(`${dockPersistenceKey}:chats`, [], { legacyKey: `${dockLegacyKey}:chats` });
  const [activeChatId,setActiveChatId] = usePersistentState<string|null>(`${dockPersistenceKey}:active-chat`, null, { legacyKey: `${dockLegacyKey}:active-chat` });
  const [hostRosters,setHostRosters]=useState<Record<string,DesktopConsoleSession[]>>({});
  const [pendingChatSelection, setPendingChatSelection] = useState<(PendingChatSelection & { paneKey: string | null }) | null>(null);
  const pendingChatRef = useRef<typeof pendingChatSelection>(null);
  const pendingPrimary = pendingChatSelection?.paneKey === null;
  const showPendingChat = useCallback((selection: PendingChatSelection | null) => { const next = selection ? { ...selection, paneKey: activeChatId } : null; pendingChatRef.current = next; setPendingChatSelection(next); }, [activeChatId]);
  const isPendingChatCurrent = useCallback((selection: PendingChatSelection) => pendingChatRef.current?.id === selection.id && pendingChatRef.current?.backendId === selection.backendId, []);
  useEffect(() => { pendingChatRef.current = null; setPendingChatSelection(null); }, [sessionId, client.backendId]);
  // Only tab reconciliation sees these references; they grant no chat capabilities.
  const [openingChats, setOpeningChats] = useState<Record<string, { backendId: string; session: DesktopConsoleSession }>>({});
  const pendingHostRemaps=useRef<Record<string,string|null>>({});
  const updateHostRoster=useCallback((backendId:string,sessions:DesktopConsoleSession[])=>setHostRosters(previous=>JSON.stringify(previous[backendId])===JSON.stringify(sessions)?previous:{...previous,[backendId]:sessions}),[]);
  const resolveDockSession=useCallback((backendId:string,oldId:string,session:DesktopConsoleSession)=>{
    const oldKey=chatResourceKey({backendId,id:oldId}),newKey=chatResourceKey({backendId,id:session.id});
    pendingHostRemaps.current[oldKey]=newKey;
    setHostRosters(previous=>({...previous,[backendId]:[...(previous[backendId]??[]).filter(item=>item.id!==oldId && item.id!==session.id),session]}));
    setExtraChatIds(previous=>previous.map(item=>{const ref=parseChatResourceKey(item.id,item.backendId??client.backendId);return ref && chatResourceKey(ref)===oldKey?{id:session.id,backendId,title:session.title||item.title,savedId:session.savedId}:item;}));
    setActiveChatId(previous=>previous===oldKey?newKey:previous);
  },[client.backendId,setExtraChatIds,setActiveChatId]);
  const [embeddedViews,setEmbeddedViews] = useState<Record<string,EmbeddedDockView>>({});
  const updateEmbeddedView = useCallback((id:string,view:EmbeddedDockView)=>setEmbeddedViews(current=>({...current,[id]:view})),[]);
  const closeDockChat = (id:string) => { if (pendingChatRef.current?.paneKey === id) showPendingChat(null); setExtraChatIds(current=>current.filter(item=>chatResourceKey({backendId:item.backendId??client.backendId,id:item.id})!==id)); setActiveChatId(current=>current===id?null:current);setEmbeddedViews(previous=>{const next={...previous};delete next[id];return next;}); };
  const openDockChat = (id:string,title:string,backendId=client.backendId) => {
    const key=chatResourceKey({backendId,id});
    requestAnimationFrame(() => requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>(`[data-console-resource="${CSS.escape(key)}"] textarea[aria-autocomplete="list"]:not(:disabled)`)?.focus({preventScroll:true})));
    if (onOpenDockChat) { onOpenDockChat(id,title,backendId); return; }
    if(!routeSessionId && backendId===client.backendId){const next=new URLSearchParams(search);next.delete("new");next.set("host",backendId);navigate(`/chats/${id}?${next}`);return;}
    if (id===routeSessionId && backendId===client.backendId) {setActiveChatId(null);return;}
    const insert=(savedId?:string)=>{setExtraChatIds(current=>current.some(item=>item.id===id && (item.backendId??client.backendId)===backendId)?current:[...current,{id,title,backendId,savedId}]);setActiveChatId(key);};
    const snapshotKey = consoleSnapshotKey(backendId, id, team.user?.workspaceId, team.user?.userId);
    const cached = backendId === client.backendId ? queryClient.getQueryData<ConsoleSessionSnapshot>(snapshotKey) : undefined;
    const known=(backendId===client.backendId?workspace.sessions:hostRosters[backendId])?.find(session=>session.id===id) ?? cached?.session;
    if (!known) {
      // Mount the selected view now, retaining its tab until background validation
      // supplies an authoritative roster entry. Never wait for a host handshake here.
      const session: DesktopConsoleSession = { id, title, target: "", role: "audit", autonomyMode: DEFAULT_AUTONOMY_MODE, status: "ready", scopeConfigured: false, localScopeConfigured: false, createdAt: "", updatedAt: "" };
      setOpeningChats(previous => ({ ...previous, [key]: { backendId, session } }));
      insert();
      const verify = backendId === client.backendId
        ? queryClient.fetchQuery({ queryKey: snapshotKey, queryFn: ({ signal }) => getConsoleSnapshot(id, signal), staleTime: 1000, gcTime: 300_000 })
        : runOnHost(backendId, api => api.getConsoleSnapshot(id));
      void verify.then(value => {
        if (backendId === client.backendId) queryClient.setQueryData<DesktopConsoleSession[]>(["console-sessions"], previous => [...(previous ?? []).filter(item => item.id !== id), value.session]);
        else setHostRosters(previous => ({ ...previous, [backendId]: [...(previous[backendId] ?? []).filter(item => item.id !== id), value.session] }));
      }).catch(error => {
        if (isRequestCancellation(error)) return;
        setOpeningChats(previous => { const next = { ...previous }; delete next[key]; return next; });
        setNotice(error instanceof Error ? error.message : "Couldn't open that chat.");
      });
      return;
    }
    if (backendId === client.backendId && !workspace.sessions.some(item => item.id === id)) queryClient.setQueryData<DesktopConsoleSession[]>(["console-sessions"], previous => [...(previous ?? []).filter(item => item.id !== id), known]);
    insert(known.savedId);
  };
  const replaceChatInPlace = (id: string, title: string, backendId = client.backendId) => {
    const key = chatResourceKey({ backendId, id });
    if (activeChatId && key !== chatResourceKey({ backendId: client.backendId, id: sessionId ?? "" })) {
      if (extraChatIds.some(item => chatResourceKey({ backendId: item.backendId ?? client.backendId, id: item.id }) === key)) { setActiveChatId(key); return; }
      const old = activeChatId;
      pendingHostRemaps.current[old] = key;
      setExtraChatIds(items => items.map(item => chatResourceKey({ backendId: item.backendId ?? client.backendId, id: item.id }) === old ? { id, title, backendId } : item));
      setActiveChatId(key);
      return;
    }
    setActiveChatId(null);
    routeNavigate(backendRouteHref(backendId, `/chats/${encodeURIComponent(id)}`));
  };
  const runOnHost = async <T,>(backendId:string,action:(api:ReturnType<typeof createBackendApi>)=>Promise<T>):Promise<T> => {
    if(backendId===client.backendId)return action(scopedApi);
    let descriptor=backendRegistry?.backends.find(item=>item.id===backendId);
    if(backendId!=="local"){
      if(!descriptor)throw new Error("Host is no longer registered.");
      const response=await localControlFetch(`/api/backends/${encodeURIComponent(backendId)}/handshake`,{signal:AbortSignal.timeout(15000)});
      if(!response.ok)throw new Error(`Host connection returned ${response.status}.`);
      const value=await response.json() as {backend?:unknown;handshake?:unknown;error?:string};
      const owner=BackendDescriptorSchema.parse(value.backend);
      if(owner.id!==backendId || owner.status!=="connected" || !value.handshake)throw new Error(value.error || owner.error || "Host is disconnected.");
      const handshake=parseBackendHandshake(value.handshake);
      descriptor={...owner,protocolVersion:handshake.protocolVersion,capabilities:handshake.capabilities,platform:handshake.platform};
    }
    const scoped=createBackendApi(backendId,descriptor);
    try{return await action(scoped);}finally{scoped.client.dispose();}
  };
  const createOwnedSession=(configuration:ConsoleCreateSessionInput)=>workspace.perform(()=>createChatOnExecutionHost(client.backendId,configuration),undefined);
  const createChatOnHost = async(backendId:string) => {
    if(backendId===client.backendId){await createSession();return;}
    try {const created=await createChatOnExecutionHost(backendId,{title:"New chat",role:"audit",autonomyMode:DEFAULT_AUTONOMY_MODE});setHostRosters(previous=>({...previous,[backendId]:[...(previous[backendId]??[]).filter(item=>item.id!==created.id),created]}));onDockSessionResolved?.(backendId,created.id,created);replaceChatInPlace(created.id,created.title||"New chat",backendId);}
    catch(error){if (isRequestCancellation(error)) return;setNotice(error instanceof Error?error.message:"Couldn't open a chat on that computer.");}
  };
  const settingsQuery = useQuery({ queryKey: ["console-settings", client.backendId, team.user?.workspaceId, team.user?.userId], queryFn: ({ signal }) => webFetchJson<SettingsResponse>("/api/console/settings", { signal }), refetchInterval: 5000 });
  useEffect(() => {
    setOpeningChats(previous => {
      const retained = Object.entries(previous).filter(([, opening]) => !(opening.backendId === client.backendId ? workspace.sessions : hostRosters[opening.backendId])?.some(item => item.id === opening.session.id));
      return retained.length === Object.keys(previous).length ? previous : Object.fromEntries(retained);
    });
  }, [workspace.sessions, hostRosters, client.backendId]);
  const dockChatState = useMemo(() => {
    const sessions = [...workspace.sessions];
    const sessionsByBackend = { ...hostRosters };
    for (const opening of Object.values(openingChats)) {
      const roster = opening.backendId === client.backendId ? sessions : sessionsByBackend[opening.backendId] = [...(sessionsByBackend[opening.backendId] ?? [])];
      if (!roster.some(item => item.id === opening.session.id)) roster.push(opening.session);
    }
    return reconcileDockChatState({ chats: extraChatIds, activeChatId, sessions, primarySessionId: sessionId, defaultBackendId: client.backendId, primaryBackendId: client.backendId, sessionsByBackend });
  }, [extraChatIds, activeChatId, workspace.sessions, sessionId, client.backendId, hostRosters, openingChats]);
  const dockRemap = useRef<{key: string; ids: Record<string,string|null>}>({ key: dockPersistenceKey, ids: {} });
  if (dockRemap.current.key !== dockPersistenceKey) dockRemap.current = { key: dockPersistenceKey, ids: {} };
  Object.assign(dockRemap.current.ids, dockChatState.chatIdRemap,pendingHostRemaps.current);
  // CONTENT-COMPARE, ORDER-INSENSITIVE (field 2026-12-06: "the panel rebuild"): the sessions
  // poll re-sorts chats every 2s (recency), so positional/string compares flip-flopped —
  // restoreReady churned and dockview rebuilt the chat panel ~2/s (the flashing). Compare
  // the id SETS instead: same chats in any order = normalized, no write, no churn.
  const chatIds = (arr: Array<{ id: string }>) => arr.map(c => c.id).sort().join("|");
  const dockChatsNormalized = chatIds(extraChatIds) === chatIds(dockChatState.chats)
    && activeChatId === dockChatState.activeChatId;
  useEffect(() => {
    if (!workspace.sessionsLoaded || dockChatsNormalized) return;
    setExtraChatIds(dockChatState.chats);
    setActiveChatId(dockChatState.activeChatId);
  }, [workspace.sessionsLoaded, dockChatsNormalized, dockChatState, setExtraChatIds, setActiveChatId]);
  useEffect(()=>{
    if(!embedded || !workspace.sessionsLoaded || !workspace.savedLoaded || !onDockRosterChange) return;
    if(sessionId && staleSessionRecovery(sessionId,workspace.sessions,workspace.saved,sessionAliases)) return;
    onDockRosterChange(client.backendId,workspace.sessions);
  },[embedded,workspace.sessionsLoaded,workspace.savedLoaded,workspace.sessions,workspace.saved,onDockRosterChange,client.backendId,sessionId,sessionAliases]);
  const snapshot = workspace.snapshot;
  const worker = snapshot?.workers.find((item) => item.id === workerId);
  const canExport = workerId
    ? Boolean(worker?.transcript.length || worker?.operatorMessages?.length)
    : Boolean(snapshot?.messages.some(message => message.content.length > 0));
  const [activeSession, setActiveSession] = usePersistentState<string | null>("0-console-active-session", null);
  const creatingSession = useRef(false);
  const sessionRailElement = useRef<HTMLElement>(null);
  const openingInitialChat = useRef(false);
  const requestedNewSession = useRef(false);
  const [railOpen, setRailOpen] = useState(false);
  const [inspectOpen, setInspectOpen] = useState(false);
  const [agentsOpen, setAgentsOpen] = usePersistentState(`${dockPersistenceKey}:agents`, false, { legacyKey: `${dockLegacyKey}:agents` });
  const [browserOpen, setBrowserOpen] = usePersistentState(`${dockPersistenceKey}:browser`, false, { legacyKey: `${dockLegacyKey}:browser` });
  const restoreDockState = useCallback((state: {openPanels: DockPanelId[]; activePanel: DockPanelId | null; activeChatId: string | null}) => {
    const selected = state.activePanel ?? state.openPanels[0] ?? null;
    setAgentsOpen(selected === "agents");
    setInspectOpen(selected === "details");
    setBrowserOpen(selected === "browser");
    setActiveChatId(state.activeChatId);
  }, [setAgentsOpen, setInspectOpen, setBrowserOpen, setActiveChatId]);
  const selectWorker = (id: string | null) => { if (embedded) { setEmbeddedWorkerId(id); setAgentsOpen(true); setInspectOpen(false); setBrowserOpen(false); return; } const next = new URLSearchParams(search); if (id) next.set("worker", id); else next.delete("worker"); setSearch(next); setAgentsOpen(true); setInspectOpen(false); setBrowserOpen(false); };
  const closeAgents = () => { if (embedded) { setEmbeddedWorkerId(null); setAgentsOpen(false); return; } const next = new URLSearchParams(search); next.delete("worker"); setSearch(next); setAgentsOpen(false); };
  useEffect(() => { if (workerId) setInspectOpen(false); }, [workerId]);
  const observedPlans = useRef(new Set<string>());
  const [wide, setWide] = useState(() => window.matchMedia("(min-width: 1536px)").matches);
  const [helpOpen, setHelpOpen] = useState(false);
  const [notice, setNotice] = useState("");
  const [mode, setMode] = useState<"queue" | "steer">("queue");
  const [rename, setRename] = useState<DesktopConsoleSession | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [confirm, setConfirm] = useState<ConfirmAction | null>(null);
  const [exported, setExported] = useState<ConsolePublicExport | null>(null);
  const [exportKind, setExportKind] = useState<"root" | "worker">("root");
  const [copyStatus, setCopyStatus] = useState("");
  const [capOpen, setCapOpen] = useState(false);
  const [continuation, setContinuation] = useState("Continue the remaining task from the preserved chat and plan. Do not repeat completed work.");
  const [feedback, setFeedback] = useState<FeedbackResult | null>(null);
  const staged = useRef(new Set<string>());
  const focused = useRef<string | null>(null);
  const findingId = embedded ? null : search.get("finding");
  const requestedIntent = embedded ? null : search.get("intent");
  const controlsQuery = sessionId ? `?session=${encodeURIComponent(sessionId)}&return=${encodeURIComponent(`/chats/${sessionId}${workerId ? `?worker=${encodeURIComponent(workerId)}` : ""}`)}` : "?return=/console";
  const active = snapshot && ["working", "waiting", "cancelling"].includes(snapshot.session.status);
  const visibleError = !recoveringSession && workspace.error && !recoveredProviderError(workspace.error, workspace.connectionRecovery) && workspace.error !== snapshot?.lastOutcome?.error ? workspace.error : undefined;
  // A FAILURE BELONGS IN THE CHAT, NOT PINNED TO THE PAGE BOTTOM (operator 2026-12-01: "the red
  // fail hangs at the bottom the whole time"). With a conversation on screen, the turn renders
  // the same words in red, in flow, with its Reconnect action — mirroring it into the fixed
  // banner printed every failure twice and stuck one copy to the viewport until dismissed.
  // The banner keeps its job for the one place nothing else can speak: before a session opens.
  useAppNotice(embedded ? null : visibleError && !snapshot ? { id: `console:${sessionId}`, message: consoleErrorMessage(visibleError), kind: "error", onDismiss: () => { workspace.dismissError(); if (workspace.error) workspace.refresh(); setNotice(""); }, action: needsModelSourceReconnect(visibleError) && workspace.reconnectModelSource ? { label: workspace.modelSourceRecovery?.checking ? "Reconnecting…" : "Reconnect model source", onClick: () => void workspace.reconnectModelSource?.() } : needsProviderSignIn(visibleError) ? { label: "Manage connection", href: `/models${controlsQuery}` } : undefined } : notice ? { id: `console:${sessionId}`, message: notice, kind: "status", onDismiss: () => setNotice("") } : null);
  const dialogError = workspace.error && <p role="alert" className="rounded-[var(--radius-control)] border border-destructive/30 bg-destructive/5 p-3 text-xs leading-5 text-destructive">{workspace.error}</p>;

  useEffect(() => {
    if (!snapshot?.todos?.todos.length || !wide) return;
    const key = snapshot.session.id;
    if (!observedPlans.current.has(key)) {
      observedPlans.current.add(key);
    }
  }, [snapshot?.session.id, snapshot?.todos, wide]);

  useEffect(() => {
    const busyMode = settingsQuery.data?.settings.busyInputMode;
    if (busyMode === "queue" || busyMode === "steer") setMode(busyMode);
  }, [settingsQuery.data?.settings.busyInputMode]);
  useEffect(() => {
    const query = window.matchMedia("(min-width: 1536px)");
    const update = () => setWide(query.matches);
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);
  useEffect(() => {
    if (embedded) return;
    if (sessionId) setActiveSession(sessionId);
    else if (!findingId && search.get("new") !== "1" && activeSession && workspace.sessions.some((item) => item.id === activeSession && item.status !== "closed")) navigate(`/chats/${activeSession}${search.get("search") === "1" ? "?search=1" : ""}`, { replace: true });
  }, [sessionId, activeSession, workspace.sessions, findingId, navigate, setActiveSession, search]);
  // A conversation is blank until its first message; reuse one instead of piling up empty entries.
  const isBlankSession = (item: DesktopConsoleSession) => {
    const live = snapshot?.session.id === item.id ? snapshot : undefined;
    const session = live?.session ?? item;
    if (session.status !== "ready" || session.messageCount !== 0) return false;
    return !live || (live.messages.length === 0 && live.queuedMessages.length === 0 && !live.stagedPrompt && !live.events.some((event) => event.type === "user"));
  };
  const findBlankSession = () => team.enabled ? undefined : workspace.sessions.find((item) => isBlankSession(item) && !item.target && (!item.title || /^(new chat|new conversation|new session)$/i.test(item.title)));
  const createSession = async (title?: string) => {
    if (readOnlyTeam) { const available = workspace.sessions.find(item => item.status !== "closed"); if (available) openDockChat(available.id,available.title || "Chat"); return; }
    if (creatingSession.current) return;
    setRailOpen(false);
    const blank = findBlankSession();
    if (blank) {
      if (blank.id !== sessionId) replaceChatInPlace(blank.id,blank.title || "New chat");
      else if (!embedded) { setActiveChatId(null); if (search.get("new") === "1") navigate(`/chats/${blank.id}`, { replace:true }); }
      requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>(`[data-console-session="${CSS.escape(blank.id)}"] textarea[aria-autocomplete="list"]`)?.focus());
      return;
    }
    creatingSession.current = true;
    try {
      // THE PROMPT IS THE MISSION (field 2026-11-17): a chat started from the
      // landing composer must carry the typed prompt as its title — the swarm
      // title IS the agents' standing mission. The old hardcoded default made
      // agents hunt "Basic red team engagement" nonsense regardless of input.
      const created = await createOwnedSession({ title: title?.trim() || "New chat", role: "audit", autonomyMode: DEFAULT_AUTONOMY_MODE });
      if (created) { queryClient.setQueryData<DesktopConsoleSession[]>(["console-sessions"],previous=>[...(previous??[]).filter(item=>item.id!==created.id),created]);onDockSessionResolved?.(client.backendId,created.id,created);replaceChatInPlace(created.id,created.title || "New chat"); }
    } finally { creatingSession.current = false; }
  };
  useEffect(() => {
    if (embedded || search.get("search") !== "1" || !sessionId) return;
    openAppSearch("chats");
    const next = new URLSearchParams(search); next.delete("search"); setSearch(next, { replace: true });
  }, [sessionId, search, setSearch]);
  useEffect(() => {
    if (embedded) return;
    // NO AUTO-CREATE ON LANDING (field 2026-11-17): /chats?new=1 used to
    // create a session immediately — every page load spawned agent hunts
    // named "Basic red team engagement"/"new swarm" that wandered off to
    // hunt whatever they found in memory. The landing is a blank composer;
    // the session is created AT SUBMIT with the typed prompt as its title
    // (the title IS the agents' mission).
    if (search.get("new") === "1") { requestedNewSession.current = true; return; }
    requestedNewSession.current = false;
  }, [search, workspace.sessionsLoaded]);
  useEffect(() => {
    if (!findingId) { focused.current = null; return; }
    const requestKey = `${findingId}:${requestedIntent ?? "investigate"}`;
    if (focused.current === requestKey) return;
    focused.current = requestKey;
    const findingIntent = requestedIntent === "verify" || requestedIntent === "draft_fix" || requestedIntent === "impact" ? requestedIntent : "investigate";
    void createOwnedSession({ findingId, findingIntent }).then((created) => {
      if (created && focused.current === requestKey) navigate(`/chats/${created.id}${findingIntent === "impact" ? "?intent=impact" : ""}`, { replace: true });
    });
  }, [findingId, requestedIntent]);
  useEffect(() => {
    if (workerId || !snapshot?.stagedPrompt || staged.current.has(snapshot.session.id)) return;
    staged.current.add(snapshot.session.id);
    if (!workspace.readDraft()) workspace.setDraft(snapshot.stagedPrompt);
  }, [snapshot?.session.id, snapshot?.stagedPrompt, workerId]);

  const openExport = async (id: string, saved = false, copy = false, addressedWorker?: string) => {
    const result = await workspace.perform(() => exportConsoleSession(id, saved, addressedWorker), id);
    if (!result) return;
    setExported(result);
    setExportKind(addressedWorker ? "worker" : "root");
    setCopyStatus("");
    if (copy) {
      try { await navigator.clipboard.writeText(result.text); setCopyStatus("Copied"); }
      catch { setCopyStatus("Couldn't copy. Select the text below or download it."); }
    }
  };
  const download = (format: "json" | "txt") => {
    if (!exported) return;
    const blob = new Blob([format === "json" ? JSON.stringify(exported.messages, null, 2) : exported.text], { type: format === "json" ? "application/json" : "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `0-conversation-${sessionId ?? "saved"}.${format}`;
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const submit = async (forceRoot = false) => {
    const messageWorkerId = forceRoot ? null : workerId;
    const messageWorkspace = forceRoot ? { ...workspace, draft: workspace.readDraft(true), attachments: workspace.rootAttachments, setDraft: workspace.setRootDraft, setAttachments: workspace.setRootAttachments } : { ...workspace, draft: workspace.readDraft() };
    const text = messageWorkspace.draft.trim();
    if ((!text && !messageWorkspace.attachments.length) || messageWorkspace.busy) return;
    if (messageWorkerId && messageWorkspace.attachments.length) { setNotice("Attachments are available in the main chat."); return; }
    setNotice("");
    if (text.length > 32000) { setNotice("Message is too long (max 32,000 characters)."); return; }
    const command = findCommand(text);
    if (command.isSlash && !messageWorkspace.attachments.length) {
      if (command.isUnknown) { setNotice(`Unknown command /${command.rawName}. Type /help to see commands.`); return; }
      const destinations: Record<string, string> = { onboard: "/onboarding", capabilities: "/tools", tools: "/tools", settings: "/settings", keybindings: "/settings", theme: "/settings", connect: "/models", model: "/models", history: "/runs", findings: "/findings", launcher: "/audits", ops: "/dashboard", skills: "/plugins/skills", plugins: "/plugins", scope: "/project", doctor: "/doctor", fix: "/fix" };
      const name = command.command!;
      if (messageWorkerId && (name === "clear" || name === "exit")) { setNotice(`Switch back to the main chat to use /${name}.`); return; }
      if (name === "help") { setHelpOpen(true); messageWorkspace.setDraft(""); return; }
      if (name === "new-chat") { void createSession(); return; }
      if (name === "sessions") { setRailOpen(true); messageWorkspace.setDraft(""); return; }
      if (name === "status" || name === "usage") { setInspectOpen(true); messageWorkspace.setDraft(""); return; }
      if (name === "chat") { if(embedded) closeAgents(); else navigate(sessionId ? `/chats/${sessionId}` : "/chats"); messageWorkspace.setDraft(""); return; }
      if (name === "back") { messageWorkspace.setDraft(""); navigate(-1); return; }
      if (name === "copy") { if (sessionId) { await openExport(sessionId, false, true, messageWorkerId ?? undefined); messageWorkspace.setDraft(""); } return; }
      if (name === "clear" || name === "exit") { if (sessionId) setConfirm({ kind: name === "clear" ? "clear" : "close", id: sessionId, title: snapshot?.title ?? "this chat" }); return; }
      if (name === "model" && command.args && sessionId) { const result = await messageWorkspace.perform(() => configureChatRuntime(scopedApi,sessionId,{model:command.args},snapshot?.runtime)); if (result) messageWorkspace.setDraft(""); return; }
      if (name === "theme" && command.args) {
        const appearance = command.args.trim().toLowerCase();
        if (appearance !== "light" && appearance !== "dark") { setNotice("Use /theme light or /theme dark for browser appearance."); return; }
        setWebTheme(appearance);
        messageWorkspace.setDraft("");
        setNotice(`Web appearance set to ${appearance}.`);
        return;
      }
      if (name === "feedback") {
        if (command.args === "cancel") { const result = await messageWorkspace.perform(() => webFetchJson<FeedbackResult>("/api/console/feedback", { method: "POST", body: JSON.stringify({ action: "cancel" }) })); if (result) { setFeedback(null); messageWorkspace.setDraft(""); setNotice("Feedback cancelled."); } return; }
        if (command.args === "send") { if (!feedback?.previewId) setNotice("Use /feedback submit <message> first."); else setNotice("Review your feedback in the dialog, then send it."); return; }
        const submitFeedback = command.args.startsWith("submit ");
        const message = submitFeedback ? command.args.slice(7).trim() : command.args;
        if (!message) { setNotice("Use /feedback <message> to save it, or /feedback submit <message> to send it."); return; }
        const result = await messageWorkspace.perform(() => webFetchJson<FeedbackResult>("/api/console/feedback", { method: "POST", body: JSON.stringify({ message, submit: submitFeedback }) }));
        if (result) { messageWorkspace.setDraft(""); if (result.previewId) setFeedback(result); else setNotice(result.error ?? `Feedback saved${result.path ? ` to ${result.path}` : ""}. Nothing was sent.`); }
        return;
      }
      if (name === "explain") {
        if (!sessionId || active) { setNotice("Wait until Suijin finishes, then try again."); return; }
        if (!command.args && !snapshot?.messages.length) { setNotice("Nothing to explain yet. Use /explain <topic>."); return; }
        const topic = command.args ? `Explain "${command.args}"` : "Explain your previous result";
        await messageWorkspace.send({ text: `${topic} like I am five years old. Use 3–5 very short sentences, mostly under 12 words each. Use familiar everyday words and one simple comparison. No jargon, acronyms, code, headings, or baby talk. Say what happened, why it matters, and one thing to do next. Keep the facts accurate and say plainly what is not yet confirmed. Explain only; do not run new tests or tools.`, mode: "send", ...(messageWorkerId ? { workerId: messageWorkerId } : {}) });
        return;
      }
      if (destinations[name]) {
        let extra = name === "theme" ? "#setting-web-theme" : name === "keybindings" ? "&tab=keybindings" : "";
        if (name === "fix" && command.args) {
          if (command.args === "cancel") extra = "&intent=cancel";
          else if (command.args.startsWith("publish ")) extra = `&finding=${encodeURIComponent(command.args.slice(8).trim())}&intent=publish`;
          else extra = `&finding=${encodeURIComponent(command.args)}`;
        }
        messageWorkspace.setDraft("");
        navigate(`${destinations[name]}${controlsQuery}${extra}`);
        return;
      }
      setNotice(`/${name} isn't available here.`);
      return;
    }
    if (!sessionId || (messageWorkerId && !worker)) {
      // CREATE-AT-SUBMIT (field 2026-11-17): a message typed into the blank
      // landing creates the session with THE PROMPT AS TITLE — the title is
      // the agents' standing mission, so the swarm hunts what was typed.
      if (!sessionId && !messageWorkerId && text) {
        // ONE CREATE PER SUBMIT (operator 2026-12-17: two "hello" chats appeared):
        // the guard is shared with the auto-create effect, so a submit racing it -
        // or a double submit - creates exactly one session.
        if (creatingSession.current) return;
        creatingSession.current = true;
        void (async () => {
          const hero = heroSettings.current;
          // A CHAT is a conversation with Suijin and never spawns a hunt; an ENGAGEMENT does.
          const chat = hero.kind !== "engagement";
          if (!chat && hero.mode === "pentest" && !hero.attachments.length) { setNotice("Upload a text scope document before starting a pentest."); heroBridge.current?.reject("Upload a text scope document before starting a pentest."); return; }
          const created = await createOwnedSession({ title: text.slice(0, 120), spawn: !chat && !hero.attachments.length, kind: chat ? "chat" : "engagement", role: "audit", autonomyMode: DEFAULT_AUTONOMY_MODE, permissions: hero.permissions, mode: hero.mode, model: hero.model, ...(hero.box ? { box: hero.box } : {}) } as ConsoleCreateSessionInput).catch((error: unknown) => { setNotice(error instanceof Error ? error.message : "Couldn't start the chat. Try again."); return null; });
          creatingSession.current = false;
          if (!created) { setNotice("Couldn't start the chat. Try again."); heroBridge.current?.reject("Couldn't start the chat. Try again."); return; }
          justCreated.current = created.id;
          // clear the typed draft BEFORE remapping so the new session's
          // composer inherits empty (field 2026-11-17: the prompt stayed
          // sitting in the composer after submit)
          messageWorkspace.setDraft("");
          workspace.setDraft("");
          workspace.remapDrafts(sessionId ?? "new", created.id);
          queryClient.setQueryData<DesktopConsoleSession[]>(["console-sessions"], previous => [...(previous ?? []).filter(item => item.id !== created.id), created]);
          // the sidebar reads its own query — without this invalidation the new row waits for the
          // 10 s refetch (operator 2026-11-29: "doesn't show anything in the sidebar for a good
          // 5 seconds"); invalidate now and the row is there before the eye moves
          queryClient.invalidateQueries({ queryKey: ["host-sidebar-chats"] });
          onDockSessionResolved?.(client.backendId, created.id, created);
          // TWO CHANNELS (operator 2026-12-13): an ENGAGEMENT's text attachments are inbox
          // documents — the upload endpoint stores them and the briefing lists them. A CHAT's
          // attachments ride the first message in the ConsoleMessageInput shape, so the server's
          // validate_attachments finally sees them (raw File objects never reached it before).
          if (!chat && hero.attachments.length) {
            try {
              const files = hero.attachments.filter(item => item.kind === "text").map(item => ({ name: item.name, content: attachmentFileContent(item) }));
              const upload = await fetch(`/api/console/sessions/${encodeURIComponent(created.id)}/files`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ files }),
              });
              if (!upload.ok) {
                const detail = await upload.json().catch(() => ({}));
                setNotice(detail.error || "The inbox upload failed.");
                setHeroAttachments([]);
                heroBridge.current?.reject(detail.error || "The inbox upload failed.");
                return;
              }
            } catch { setNotice("The inbox upload failed."); setHeroAttachments([]); heroBridge.current?.reject("The inbox upload failed."); return; }
            setHeroAttachments([]);
          }
          // Only now does the console own the prompt: a session exists and its inbox is in place.
          heroBridge.current?.accept();
          navigate(`/chats/${created.id}`, { replace: true });
          // post directly — this closure's workspace still points at the
          // old (blank) session id. A chat's attachments ride THIS message
          // ({kind, value, name} — the read values, not File objects); an
          // engagement's ride the inbox above.
          const firstMessageAttachments = chat
            ? hero.attachments.map(({ kind, value, name }) => ({ kind, value, name }))
            : [];
          try { await sendConsoleMessage(created.id, { text, attachments: firstMessageAttachments }); }
          catch { setNotice("The chat started but the message didn't land. Send it again."); }
          finally { creatingSession.current = false; }  // the lock spans the whole create+send
        })();
        return;
      }
      setNotice("Pick a chat first."); return;
    }
    await messageWorkspace.send({ text, attachments: messageWorkspace.attachments.map(({ kind, value, name }) => ({ kind, value, name })), mode: messageWorkerId ? "send" : active ? mode : "send", ...(messageWorkerId ? { workerId: messageWorkerId } : {}) });
  };
  const onAddFinding = (finding: FindingRecord) => {
    workspace.setRootDraft(addFindingToDraft(workspace.readDraft(true), finding));
    setRailOpen(false);
    if (snapshot && !embedded) navigate(`/chats/${snapshot.session.id}`);
    setNotice("Finding added to your draft. Review it, then send.");
    requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>(".console-composer textarea")?.focus());
  };
  const activeResource=activeChatId?parseChatResourceKey(activeChatId,client.backendId):undefined;
  // The sidebar is its own boundary: a bad roster row or saved-session payload never takes
  // the conversation (or the whole frame) down with it.
  const rail = <RenderBoundary key={`${client.backendId}:${sessionId ?? ""}`} label="Chat history"><HostSidebarChatHistory selectedId={pendingChatSelection?.id??activeResource?.id??sessionId} selectedBackendId={pendingChatSelection?.backendId??activeResource?.backendId??client.backendId} onPendingChatChange={showPendingChat} isPendingChatCurrent={isPendingChatCurrent} onOpenDockChat={replaceChatInPlace} onCreate={backendId=>void createChatOnHost(backendId)} onSelect={()=>setRailOpen(false)} /></RenderBoundary>;

  const inspector = snapshot && <ConsoleInspector onAddFinding={onAddFinding} snapshot={snapshot} busy={workspace.busy} stagePrompt={(text) => { workspace.setRootDraft(text); if (!embedded) navigate(`/chats/${snapshot.session.id}`); setNotice("Added a draft message. Review it, then send."); }} onScope={() => navigate(`/project${controlsQuery}`)} onDrain={() => setConfirm({ kind: "drain", id: snapshot.session.id, title: snapshot.title })} onHarness={(providerId, event) => {
    const generationId = snapshot.harness?.generationId;
    if (!generationId) { setNotice("Tools aren't ready yet."); return; }
    void workspace.perform(() => webFetchJson<{ snapshot: HarnessSnapshot; requestedPrompt?: string }>(`/api/console/sessions/${encodeURIComponent(snapshot.session.id)}/harness`, { method: "POST", body: JSON.stringify({ generationId, providerId, event }) })).then((result) => {
      if (result?.requestedPrompt) { workspace.setRootDraft(result.requestedPrompt); if (!embedded) navigate(`/chats/${snapshot.session.id}`); setNotice("Added a draft message. Review it, then send."); }
    });
  }} />;

  const chatActions = <div className="flex items-center gap-1">
    <Tooltip content="Open chats"><Button variant="ghost" size="icon-sm" aria-label="Open chats" className="lg:hidden" onClick={() => setRailOpen(true)}><Menu className="size-4" /></Button></Tooltip>
    {snapshot && team.enabled && client.backendId === "local" && <ChatTeamPresence sessionId={snapshot.session.id} client={teamClient} workerId={workerId} />}
    {snapshot && <DropdownMenu><Tooltip content="Chat menu"><DropdownMenu.Trigger aria-label="Chat menu" className="flex size-8 items-center justify-center rounded-[var(--radius-control)] hover:bg-muted focus-visible:outline-2 focus-visible:outline-primary"><Button type="button" variant="ghost" size="icon-sm"><MoreHorizontal className="size-4" /></Button></DropdownMenu.Trigger></Tooltip><DropdownMenu.Content align="end">
<DropdownMenu.Item icon={<Globe className="size-4" />} onClick={() => { closeAgents(); setInspectOpen(false); setBrowserOpen(true); }}>Browser preview</DropdownMenu.Item>

{snapshot.workers.length > 0 && <DropdownMenu.Item icon={<Users className="size-4" />} onClick={() => { setAgentsOpen(true); setInspectOpen(false); setBrowserOpen(false); }}>Agents</DropdownMenu.Item>}

<DropdownMenu.Item icon={<Pencil className="size-4" />} onClick={() => { setRename(snapshot.session); setRenameValue(snapshot.title); }}>Rename</DropdownMenu.Item>
<DropdownMenu.Item disabled={!canExport} icon={<Copy className="size-4" />} onClick={() => void openExport(snapshot.session.id, false, true, workerId ?? undefined)}>Copy chat</DropdownMenu.Item>
<DropdownMenu.Item disabled={!canExport} icon={<Download className="size-4" />} onClick={() => void openExport(snapshot.session.id, false, false, workerId ?? undefined)}>Export</DropdownMenu.Item>
<DropdownMenu.Item disabled={!canExport} icon={<Eraser className="size-4" />} onClick={() => setConfirm({ kind: "clear", id: snapshot.session.id, title: snapshot.title })}>Clear chat</DropdownMenu.Item>
<DropdownMenu.Item icon={<X className="size-4" />} onClick={() => setConfirm({ kind: "close", id: snapshot.session.id, title: snapshot.title })}>Close chat</DropdownMenu.Item>
<DropdownMenu.Item variant="danger" icon={<Trash2 className="size-4" />} onClick={() => setConfirm({ kind: "delete-live", id: snapshot.session.id, title: snapshot.title })}>Delete chat</DropdownMenu.Item>
</DropdownMenu.Content></DropdownMenu>}
  </div>;

  // PAUSE IS FIRE-AND-FORGET (operator 2026-12-02: "massive ping with the pause button. click and
  // it instantly pauses what's showing in the frontend"). Routing it through workspace.perform
  // held the whole workspace busy while the command travelled — the page froze mid-stream. The
  // command now goes out, the optimistic paused flag flips on the next poll, and the transcript
  // keeps arriving. Errors surface in the transcript like everything else.
  const pauseNow = (action: "pause" | "resume" | "cancel") => {
    const id = workspace.snapshot?.session.id;
    if (!id) return;
    void controlConsoleSession(id, action).then(() => workspace.refresh()).catch(() => undefined);
  };

  // THE ALWAYS-ON WORKING SPINNER (operator 2026-12-08): while the turn runs, a
  // single spinner line sits under everything the agent does — nothing else. Gone
  // the moment the turn stops.
  // THE PRINTER (operator 2026-12-09): the chat and engagement view prints the
  // journal in order — prompt bubble, thinking, say, tool JSON, output, final line.
  const [pausedLocal, setPausedLocal] = useState(false);
  const printer = snapshot
    ? <ChatPrinter
        events={(snapshot.events ?? []) as PrinterEvent[]}
        sessionKey={sessionId ?? ""}
        working={snapshot.session.status === "working"}
        paused={pausedLocal}
        onSend={text => {
          // THE PROMPT BUBBLE SHOWS IMMEDIATELY (operator 2026-12-17: sending did
          // nothing in the frontend): the draft is set synchronously so the
          // transcript renders the operator's bubble before the request resolves.
          workspace.setDraft(text);
          void submit();
        }}
        onTogglePause={() => { const next = !pausedLocal; setPausedLocal(next); void pauseNow(next ? "pause" : "resume"); }}
        runtime={snapshot.session.runtimePick
          // THE CHIP READS THE SESSION'S OWN PICK (operator 2026-12-13) — it survives a
          // reload because it is this session's brain, not the global runtime's.
          ? { providerId: snapshot.session.runtimePick.providerId, model: snapshot.session.runtimePick.model, effort: snapshot.session.runtimePick.effort }
          : snapshot.runtime}
        onConfigureRuntime={async (selection) => {
          // THE PICK RIDES THE NEXT TURN (operator 2026-12-13): the session's own
          // configuration; a refusal surfaces through the workspace and the chip reverts.
          const result = await workspace.perform(() => configureChatRuntime(scopedApi, snapshot.session.id, selection, snapshot.runtime), snapshot.session.id);
          if (!result) throw new Error("The model pick was refused.");
        }}
      />
    : null;
  // THE ROUTE'S BOUNDARY: whatever this chat's page renders from server data, a throw
  // inside it becomes a card in the page area; the rail, the dock and the rest of the app
  // stay mounted and usable.
  const chatContent = <RenderBoundary key={`${client.backendId}:${sessionId ?? "new"}`} label="Chat"><section data-console-resource={sessionId?chatResourceKey({backendId:client.backendId,id:sessionId}):undefined} data-console-session={sessionId} className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden">


        {snapshot?.focusedFinding && <Disclosure key={snapshot.focusedFinding.id} className="shrink-0 bg-muted/10 px-4 py-3 text-xs" defaultOpen={search.get("intent") === "impact"} summary={<>{snapshot.focusedFinding.title} · {snapshot.focusedFinding.severity}</>} triggerClassName="cursor-pointer font-medium"><div className="max-h-64 space-y-3 overflow-auto pt-3"><p className="whitespace-pre-wrap">{snapshot.focusedFinding.description}</p><div><div className="font-medium">Impact</div>{snapshot.focusedFinding.impactAssessment ? <JsonView value={snapshot.focusedFinding.impactAssessment} className="mt-2" /> : <p className="mt-1 text-muted-foreground">Not assessed yet.</p>}</div><Button size="sm" variant="outline" asChild><Link to={`/fix${controlsQuery}&finding=${encodeURIComponent(snapshot.focusedFinding.id)}`}>Prepare a fix</Link></Button></div></Disclosure>}

        {/* THE KEYED SHELL (field 2026-12-06, the flashing): the focusedFinding Disclosure
            above toggles on/off between polls — as an unkeyed POSITIONAL sibling, every
            toggle shifted the transcript's index and React recreated the whole conversation
            subtree 1-3×/s (the flashing/lag). The keyed wrapper makes React MOVE the
            conversation instead of tearing it down when the Disclosure appears or leaves. */}
        <Fragment key={sessionId ?? "new"}>
        {recoveringSession || workspace.loading ? <ConversationSkeleton /> : !snapshot && sessionId ? <ConversationSkeleton /> : snapshot && snapshot.session.kind === "engagement" ? <EngagementWorkspaceHeader session={snapshot.session} agentActive={snapshot.events.some((e) => /assistant|tool|reasoning/.test(e.type))} showDetails={search.get("view") === "details"} onToggleDetails={() => navigate(`${location.pathname}?${search.get("view") === "details" ? "" : "view=details"}`, { replace: true })} transcript={printer} details={<EngagementDetailPanel id={snapshot.session.id} embedded />} onPause={() => pauseNow("pause")} onResume={() => pauseNow("resume")} onStop={() => pauseNow("cancel")} onDelete={() => setConfirm({ kind: "delete", id: snapshot.session.id, title: snapshot.title })} /> : snapshot ? workerId && !worker ? <div className="grid flex-1 place-items-center p-8 text-center"><div><h2 className="text-base font-medium">This sub-agent has ended</h2><Button className="mt-4" variant="outline" onClick={() => navigate(`/chats/${snapshot.session.id}`)}>Back</Button></div></div> : printer : <div className="console-enter flex min-h-0 flex-1 flex-col"><SuijinHome permissions={heroPermissions} mode={heroMode} kind={heroKind} busy={workspace.busy} readOnly={readOnlyTeam} onSubmit={startFromHero} onHistory={() => setRailOpen(true)} onNavigate={(to) => void navigate(to)} onSelect={(selection) => { setHeroPermissions(selection.permissions); setHeroMode(selection.mode); setHeroKind(selection.kind); }} ref={heroBridge} /></div>}
        </Fragment>
      </section></RenderBoundary>;

  
/** ENGAGEMENTS ARE CHATS WITH A TARGET (operator 2026-11-29): the workspace shows the same
 * transcript as a chat — reasoning rows, tool rows, a composer that steers — under one slim
 * strip. The stats dashboard hides behind the Details toggle; Pause/Resume live on the strip. */
function EngagementWorkspaceHeader({ session, agentActive, showDetails, onToggleDetails, transcript, details, onPause, onResume, onStop, onDelete }: {
  session: { id: string; title?: string; targetLabel?: string; target?: string; status?: string; paused?: boolean; kind?: string; createdAt?: string; starting?: boolean };
  /** No agent-produced record yet — the spawn is still waking. Blank air here read
   * as a dead page (operator screenshot 2026-11-30), so we say what's happening. */
  agentActive?: boolean;
  showDetails?: boolean;
  onToggleDetails?: () => void;
  transcript: React.ReactNode;
  details: React.ReactNode;
  onPause: () => void;
  onResume: () => void;
  onStop: () => void;
  onDelete: () => void;
}) {
  const paused = Boolean(session.paused);
  // Anything not ended can pause — the roster may lag the status by a second,
  // and the strip must never read dead while an agent hunts (2026-11-29).
  const live = !["stopped", "done", "deleted", "cancelled"].includes(session.status || "");
  // "Starting" = the backend says a spawn is in flight and nothing from the agent is on
  // screen yet (operator 2026-12-18: a long start must stay Starting, never snap to idle).
  // The old rule guessed from createdAt with a 90s window - a start that outlived the
  // window silently became "idle" mid-flight.
  const starting = live && !paused && !agentActive && Boolean(session.starting);
  // THE STRIP IS GONE (operator 2026-11-30, "delete the Google VRP strip with details,
  // just delete it"): no title row, no badges, no Details toggle — the engagement page is
  // the transcript, exactly like a chat. Starting keeps the air alive.
  // THE BOTTOM BAR IS GONE (operator 2026-11-30): Starting lives in the transcript,
  // where the response comes — passed down to TranscriptTurns.
  // starting rides into the transcript through the element (it is built once by the page),
  // with its Stop (field 2026-12-06): starting had NO control anywhere — the composer's
  // pause needs a "working" status that arrives only with the first agent record.
  // THE STABLE KEY (field 2026-12-06, "the panel rebuild"): the header's fragment renders
  // the transcript as an UNKEYED sibling of the keyed focusedFinding Disclosure — every
  // focusedFinding update shifted sibling positions and React recreated the transcript
  // subtree (remove + re-add of the conversation root, 1-3s cadence = THE FLASH). A stable
  // key makes React MOVE the transcript instead of tearing it down. Zero state loss.
  return <>{transcript}</>; /* BISECT-C: ternary bypassed for flash measurement */
}

/** (The old dead StartingRow that stood here was removed 2026-12-06 — defined, never
 * rendered; the live one is transcript-turns.tsx's, which also carries Stop now.) */

const pendingChatContent = <section data-pending-chat={pendingChatSelection?.id} aria-label={pendingChatSelection ? `Opening ${pendingChatSelection.title}` : undefined} className="flex h-full min-h-0 flex-col"><ConversationSkeleton /></section>;

/** Stale-recovery attempts: module-level so a remount cannot re-arm them (see the effect). */
const recoveryAttempts = new Map<string, number>();

  const dockPanels: Record<DockPanelId,ReactNode> = {
        agents: null,
        details: <div className="h-full overflow-y-auto">{inspector}</div>,
        browser: snapshot ? <div className="h-full overflow-y-auto p-4"><BrowserPreviews snapshot={snapshot} emptyState /></div> : null,
      };
  const dockActive: DockPanelId|null = browserOpen ? "browser" : null;
  const selectDockPanel = (panel:DockPanelId|null) => {
        if (panel === "agents") { setAgentsOpen(true); setInspectOpen(false); setBrowserOpen(false); }
        else { closeAgents(); setInspectOpen(panel === "details"); setBrowserOpen(panel === "browser"); }
      };
  const bindChatNode=(node:ReactNode)=><BackendApiContext value={scopedApi}><QueryClientProvider client={queryClient}><BackendSelectionContext value={backendRegistry}><ChatHostSelectionScope backendId={client.backendId} reconnect={backendRegistry?.reconnect} onSelectHost={(host:string)=>void createChatOnHost(host)}>{node}</ChatHostSelectionScope></BackendSelectionContext></QueryClientProvider></BackendApiContext>;
  useEffect(() => {
    if (embeddedSessionId && onDockViewChange) onDockViewChange(chatResourceKey({backendId:client.backendId,id:embeddedSessionId}),{actions:bindChatNode(chatActions),panels:{agents:bindChatNode(dockPanels.agents),details:bindChatNode(dockPanels.details),browser:bindChatNode(dockPanels.browser)},activePanel:dockActive,select:selectDockPanel});
  }, [embeddedSessionId,onDockViewChange,snapshot,workerId,inspectOpen,browserOpen,workspace.draft,workspace.busy,workspace.error,scopedApi,queryClient,backendRegistry]);
  const historySlot = useSidebarHistory();
  const ownerView = activeChatId ? embeddedViews[activeChatId] : undefined;
  return <ChatHostSelectionScope backendId={client.backendId} reconnect={backendRegistry?.reconnect} onSelectHost={(host:string)=>void createChatOnHost(host)}>
    {embedded ? chatContent : <div className="console-frame relative flex min-w-0 overflow-hidden bg-background">
     
      {historySlot ? createPortal(rail,historySlot) : <aside ref={sessionRailElement} className="hidden w-64 shrink-0 lg:block">{rail}</aside>}
      <DockWorkspace primarySessionId={sessionId} primaryBackendId={client.backendId} persistenceKey={dockPersistenceKey} legacyPersistenceKey={dockLegacyKey} restoreReady={workspace.sessionsLoaded && dockChatsNormalized} chatIdRemap={dockRemap.current.ids} onRestoreLayoutState={restoreDockState} primaryTitle={pendingPrimary ? pendingChatSelection!.title : snapshot ? sessionLabel(snapshot.session.id, snapshot.messages.some(message => message.role === "user" || message.role === "assistant") ? snapshot.title || "Chat" : snapshot.title || "New chat") : "New chat"} primaryClosable={Boolean(snapshot?.messages.some(message => message.role === "user" || message.role === "assistant"))} onClosePrimary={replacement => { showPendingChat(null); if (replacement) routeNavigate(backendRouteHref(replacement.backendId, `/chats/${encodeURIComponent(replacement.id)}`)); else navigate(`/chats?new=1&host=${encodeURIComponent(client.backendId)}`); }} chat={pendingPrimary ? pendingChatContent : chatContent} actions={pendingPrimary ? undefined : chatActions} panels={ownerView?.panels ?? dockPanels} activePanel={pendingChatSelection ? null : ownerView?.activePanel ?? (activeChatId ? null : dockActive)} onActivePanelChange={ownerView?.select ?? selectDockPanel}
        extraChats={dockChatState.chats.map(item=>{const backendId=item.backendId??client.backendId,key=chatResourceKey({backendId,id:item.id});return {...item,backendId,title:pendingChatSelection?.paneKey===key?pendingChatSelection.title:item.title,actions:pendingChatSelection?.paneKey===key?undefined:embeddedViews[key]?.actions,content:pendingChatSelection?.paneKey===key?pendingChatContent:<ConsolePage embeddedSessionId={item.id} embeddedBackendId={backendId} onOpenDockChat={openDockChat} onDockViewChange={updateEmbeddedView} onCloseDockChat={closeDockChat} onDockRosterChange={updateHostRoster} onDockSessionResolved={resolveDockSession} />};})} activeChatId={activeChatId} onActiveChatChange={id => { showPendingChat(null); setActiveChatId(id); }} onOpenChat={(id,title,saved,backendId=client.backendId,onResolved)=>{if(!saved){openDockChat(id,title,backendId);return;}void runOnHost(backendId,api=>api.resumeConsoleSession(id,{})).then(created=>{onResolved?.({backendId,id:created.id});if(backendId===client.backendId)queryClient.setQueryData<DesktopConsoleSession[]>(["console-sessions"],previous=>[...(previous??[]).filter(item=>item.id!==created.id),created]);else setHostRosters(previous=>({...previous,[backendId]:[...(previous[backendId]??[]).filter(item=>item.id!==created.id),created]}));openDockChat(created.id,created.title||title,backendId);}).catch(error=>{if (!isRequestCancellation(error)) setNotice(error instanceof Error?error.message:"Couldn't resume that chat.");});}} onCloseChat={closeDockChat} />

    </div>}
    <Sheet open={railOpen} onOpenChange={setRailOpen}><SheetContent side="left" className="console-sidebar-surface flex w-80 flex-col p-0"><SheetHeader className=" px-4 py-4 pr-12"><SheetTitle>Chats</SheetTitle><SheetDescription className="sr-only">Current and past chats</SheetDescription></SheetHeader><div className="min-h-0 flex-1">{rail}</div></SheetContent></Sheet>


    <Dialog open={Boolean(rename)} onOpenChange={(open) => { if (!open) setRename(null); }}><DialogContent><DialogHeader><DialogTitle>Rename chat</DialogTitle><DialogDescription className="sr-only">Choose a new name.</DialogDescription>{dialogError}</DialogHeader><form className="space-y-4" onSubmit={(event) => { event.preventDefault(); if (!rename || !renameValue.trim()) return; void workspace.perform(() => configureConsoleSession(rename.id, { title: renameValue.trim() }), rename.id).then((result) => { if (result) setRename(null); }); }}><Input autoFocus value={renameValue} onChange={(event) => setRenameValue(event.target.value)} maxLength={200} aria-label="Chat name" /><Button disabled={!renameValue.trim() || workspace.busy}>Save</Button></form></DialogContent></Dialog>
    <Dialog open={Boolean(confirm)} onOpenChange={(open) => { if (!open) setConfirm(null); }}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{confirm?.kind === "delete-live" ? "Delete this chat?" : confirm?.kind === "delete" ? "Delete this chat?" : confirm?.kind === "clear" ? "Clear this chat?" : confirm?.kind === "drain" ? "Stop all sub-agents?" : "Close this chat?"}</DialogTitle>
          <DialogDescription>{confirm?.kind === "delete-live" ? "This stops it and permanently deletes its history. This can't be undone." : confirm?.kind === "delete" ? "This permanently deletes its history. This can't be undone." : confirm?.kind === "clear" ? "Suijin forgets the messages so far. Permissions stay the same." : confirm?.kind === "drain" ? "The chat stays open." : "This stops any running work. You can resume it later from history."}</DialogDescription>
          {dialogError}
        </DialogHeader>
        <p className="text-sm font-medium">{confirm?.title}</p>
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={() => setConfirm(null)}>Cancel</Button>
          <Button variant="destructive" disabled={workspace.busy} onClick={() => {
            if (!confirm) return;
            const action = confirm;
            setConfirm(null);
            // LEAVE FIRST (field 2026-11-17: staying on the deleted session's
            // route until the delete resolved meant typing during the gap
            // steered the half-deleted swarm and resurrected it — the "flash
            // of the old chat" the operator saw). Navigate optimistically.
            if ((action.kind === "delete-live" || action.kind === "delete") && !embedded) navigate("/chats", { replace: true });
            void workspace.perform(async () => {
              if (action.kind === "delete-live") return deleteConsoleSession(action.id);
              if (action.kind === "delete") return deleteSavedConsoleSession(action.id);
              if (action.kind === "close") return closeConsoleSession(action.id);
              return controlConsoleSession(action.id, action.kind === "drain" ? "workers/stop" : "clear");
            }, action.id).then((result) => {
              if (!result) return;
              if (action.kind === "clear") workspace.setRootDraft("");
              if (action.kind === "delete-live") {
                workspace.forgetDrafts(action.id);
                closeDockChat(chatResourceKey({backendId:client.backendId,id:action.id}));
                if (sessionId === action.id && embedded) onCloseDockChat?.(chatResourceKey({backendId:client.backendId,id:action.id}));
              }
            });
          }}>{confirm?.kind === "delete-live" || confirm?.kind === "delete" ? "Delete" : confirm?.kind === "clear" ? "Clear" : confirm?.kind === "drain" ? "Stop" : "Close"}</Button>
        </div>
      </DialogContent>
    </Dialog>

    <Dialog open={Boolean(exported)} onOpenChange={(open) => { if (!open) setExported(null); }}><DialogContent className="max-h-[90dvh] sm:max-w-3xl"><DialogHeader><DialogTitle>{exportKind === "worker" ? "Export sub-agent chat" : "Export chat"}</DialogTitle><DialogDescription>May contain sensitive data. Check before sharing.</DialogDescription>{dialogError}</DialogHeader><div className="flex flex-wrap gap-2"><Button size="sm" onClick={() => { if (!exported) return; void navigator.clipboard.writeText(exported.text).then(() => setCopyStatus("Copied"), () => setCopyStatus("Couldn't copy. Select the text below or download it.")); }}><Copy className="size-3" />Copy</Button><Button variant="outline" size="sm" onClick={() => download("json")}><Download className="size-3" />JSON</Button><Button variant="outline" size="sm" onClick={() => download("txt")}><Download className="size-3" />Text</Button></div>{copyStatus && <p role="status" className="text-xs text-muted-foreground">{copyStatus}</p>}<Textarea className="h-[45dvh] w-full resize-none rounded-[var(--radius-control)] border border-border bg-muted/20 p-3 font-mono text-xs leading-5" readOnly value={exported?.text ?? ""} aria-label="Chat text" /></DialogContent></Dialog>
    <Dialog open={capOpen} onOpenChange={setCapOpen}><DialogContent><DialogHeader><DialogTitle>Keep going</DialogTitle><DialogDescription>0 hit its output limit. Tell it what's left to do.</DialogDescription>{dialogError}</DialogHeader><Textarea className="min-h-28 rounded-[var(--radius-control)] border border-border bg-background p-3 text-sm" value={continuation} onChange={(event) => setContinuation(event.target.value)} aria-label="What's left to do" /><Button disabled={workspace.busy || !continuation.trim() || Boolean(active)} onClick={() => { if (!sessionId) return; void workspace.perform(() => webFetchJson<{ session: DesktopConsoleSession }>(`/api/console/sessions/${encodeURIComponent(sessionId)}/continue`, { method: "POST", body: JSON.stringify({ text: continuation.trim() }) })).then((result) => { if (result) setCapOpen(false); }); }}>Continue</Button></DialogContent></Dialog>
    <Dialog open={Boolean(feedback?.previewId)} onOpenChange={(open) => { if (!open) { void workspace.perform(() => webFetchJson<FeedbackResult>("/api/console/feedback", { method: "POST", body: JSON.stringify({ action: "cancel" }) })); setFeedback(null); } }}><DialogContent className="max-h-[90dvh] overflow-auto"><DialogHeader><DialogTitle>Send feedback?</DialogTitle><DialogDescription>Nothing has been sent yet. This is exactly what will be sent.</DialogDescription>{dialogError}</DialogHeader><JsonView value={feedback?.preview} /><Button disabled={workspace.busy} onClick={() => { if (!feedback?.previewId) return; void workspace.perform(() => webFetchJson<FeedbackResult>("/api/console/feedback", { method: "POST", body: JSON.stringify({ action: "send", previewId: feedback.previewId }) })).then((result) => { if (result) { setFeedback(null); setNotice(result.error ?? (result.submitted ? "Feedback sent. Thank you!" : "Feedback wasn't sent.")); } }); }}>Send feedback</Button></DialogContent></Dialog>
    <Dialog open={helpOpen} onOpenChange={setHelpOpen}><DialogContent className="max-h-[85dvh] overflow-auto sm:max-w-2xl"><DialogHeader><DialogTitle>Commands</DialogTitle><DialogDescription>Type / in the message box to use these.</DialogDescription>{dialogError}</DialogHeader><div className="space-y-2">{SLASH_COMMANDS.map((command) => <Button variant="outline" key={command.name} className="h-auto w-full flex-col items-start whitespace-normal p-3 text-left" onClick={() => { workspace.setDraft(`/${command.name}${command.name === "feedback" || command.name === "explain" ? " " : ""}`); setHelpOpen(false); }}><span className="font-mono text-xs">/{command.name}</span><span className="mt-1 text-xs leading-5 text-muted-foreground">{command.description}</span></Button>)}</div></DialogContent></Dialog>
  </ChatHostSelectionScope>;
}