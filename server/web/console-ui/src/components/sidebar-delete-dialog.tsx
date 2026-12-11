import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

export interface SidebarDeleteRequest {
  id: string;
  title: string;
  hostName: string;
  /** What is being deleted — "chat", "agent", "swarm" — so the dialog never lies
   * about the thing it is confirming. Defaults to "chat". */
  noun?: string;
  /** Runs the real delete through the requesting rail's mounted API + query cache. */
  perform: () => Promise<void>;
}

const EVENT = "suijin:confirm-delete";

export function requestSidebarDelete(request: SidebarDeleteRequest) {
  window.dispatchEvent(new CustomEvent<SidebarDeleteRequest>(EVENT, { detail: request }));
}

/** MOUNTED ONCE, at the shell (field 2026-12-06): the "Delete chat?" dialog used to live as
 * state inside HostSidebarChatHistory — a component that three different owners mount and
 * unmount into one sidebar slot as routes change (/chats vs everything else swaps the
 * portaling instance; the mobile sheet mounts a second tree). Any swap reset `deletion`
 * and the dialog vanished mid-confirm, so the delete never happened while the row sat
 * there "Working". The dialog now lives above every route swap; the rail only asks.
 * The `perform` closure carries the requester's own api/cache, so a delete still runs
 * through the right backend even after the asking instance is gone. */
export function SidebarDeleteDialog() {
  const [request, setRequest] = useState<SidebarDeleteRequest | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    const open = (event: Event) => { setRequest((event as CustomEvent<SidebarDeleteRequest>).detail); setError(""); };
    window.addEventListener(EVENT, open);
    return () => window.removeEventListener(EVENT, open);
  }, []);
  const remove = async () => {
    if (!request || busy) return;
    setBusy(true);
    try {
      await request.perform();
      setRequest(null);
    } catch {
      setError(`Couldn’t delete this ${request.noun || "chat"}. Try again.`);
    } finally {
      setBusy(false);
    }
  };
  // MOUNT-ONLY-WHEN-ASKING (field 2026-12-06): with `open={Boolean(request)}` the closed
  // dialog stayed in the DOM whenever the exit animation never completed (seen in the
  // embedded webview: data-state=closed, opacity 1, forever) — a ghost "Delete chat?" over
  // the page after every successful delete. Conditionally mounting the whole Dialog makes
  // the confirm GONE in the same render that clears the request, animation or not.
  if (!request) return null;
  return <Dialog open onOpenChange={open => { if (!open) setRequest(null); }}>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>Delete {request.noun || "chat"}?</DialogTitle>
        <DialogDescription>Delete “{request.title}” from {request.hostName}? This cannot be undone.</DialogDescription>
      </DialogHeader>
      {error && <p role="alert" className="px-1 text-xs text-destructive">{error}</p>}
      <DialogFooter>
        <Button variant="outline" disabled={busy} onClick={() => setRequest(null)}>Cancel</Button>
        <Button variant="destructive" disabled={busy} onClick={() => void remove()}>{request.noun === "agent" ? "Delete agent" : request.noun === "swarm" ? "Delete swarm" : "Delete chat"}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}
