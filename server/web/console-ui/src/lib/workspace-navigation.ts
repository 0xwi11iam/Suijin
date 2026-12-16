import { BookOpen, Crosshair, Database, FolderOpen, Library, MessageSquare, MessagesSquare, Network, Plug, Settings, ShieldCheck, Store, Workflow } from "lucide-react";

/** One destination inventory for desktop and touch navigation. */
export const WORKSPACE_DESTINATIONS = [
  { to: "/chats", label: "Chat", icon: MessageSquare },
  { to: "/findings", label: "Findings", icon: ShieldCheck },
  { to: "/engagements", label: "Engagements", icon: Crosshair },
  // The Swarm destination IS the Create Swarm entry (operator 2026-12-16): an existing
  // swarm opens from its folder in the sidebar, not from a fleet dashboard.
  { to: "/swarm/new", label: "Swarm", icon: Network },
  { to: "/mesh", label: "Mesh", icon: MessagesSquare },
  { to: "/data", label: "Data", icon: Database },
  { to: "/files", label: "Files", icon: FolderOpen },
  { to: "/plugins/skills", label: "Skills", icon: Library },
  { to: "/plugins", label: "Plugins", icon: Plug },
  { to: "/marketplace", label: "Marketplace", icon: Store },
  { to: "/memory", label: "Memory", icon: BookOpen },
  { to: "/settings", label: "Settings", icon: Settings },
] as const;

/** Compatibility URLs remain accepted, but share one canonical page identity. */
export function canonicalWorkspacePath(path: string): string {
  return path.replace(/^\/(operations|threads|scans|workflows|audits|launcher|launch|console|workers|scope|skills)(?=\/|$)/, (_, name: string) => {
    if (name === "operations") return "/dashboard";
    if (name === "threads") return "/findings";
    if (name === "scans") return "/runs";
    if (name === "console") return "/chats";
    if (name === "workers") return "/engines";
    if (name === "scope") return "/engagements";       // the old scope page is the engagements page now
    if (name === "skills") return "/plugins/skills";
    return "/automations";
  });
}
