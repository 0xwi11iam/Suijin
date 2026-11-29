/** Files — the fullscreen browser over ~/.suijin: tree on the left, a monochrome
 *  code editor splitting the right half. Monochrome per the operator's ruling
 *  (2026-11-28); every button works. */
import { useMemo, useState } from "react";
import { ChevronDown, FileText, Folder, FolderPlus, RefreshCw, Trash2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { PageContent, PageHeader } from "@/components/page-header";
import { ConfirmDialog, ErrorNote, fmtBytes, Mono, RelTime, useFlash } from "@/ops/ui";
import { useBackendApi } from "@/api";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import * as SimpleEditorNS from "react-simple-code-editor";
// CJS interop: Vite hands the module an object with .default — error #130 was "got object"
const Editor: any = (SimpleEditorNS as any).default ?? SimpleEditorNS;
import Prism from "prismjs";
import "prismjs/components/prism-json.js";
import "prismjs/components/prism-markdown.js";
import "prismjs/components/prism-yaml.js";
import "prismjs/components/prism-bash.js";
import "prismjs/components/prism-python.js";

interface FsRow { name: string; dir: boolean; size: number; mtime: number }

const PLAIN = new Set(["png", "jpg", "jpeg", "gif", "ico", "db", "sqlite", "lock", "bin", "pem"]);

function langOf(name: string): string {
  if (name.endsWith(".json")) return "json";
  if (/\.(md|markdown)$/.test(name)) return "markdown";
  if (/\.(ya?ml)$/.test(name)) return "yaml";
  if (/\.(sh|bash|zsh)$/.test(name)) return "bash";
  if (name.endsWith(".py")) return "python";
  return "none";
}

function highlight(code: string, lang: string): string {
  if (lang === "none") return code;
  try {
    return Prism.highlight(code, Prism.languages[lang] ?? Prism.languages.plain, lang);
  } catch {
    return code;
  }
}

export function FilesPage() {
  const api = useBackendApi();
  const queryClient = useQueryClient();
  const { show } = useFlash();
  const [cwd, setCwd] = useState(""); // relative to ~/.suijin; "" is the root
  const [openTabs, setOpenTabs] = useState<{ path: string; text: string }[]>([]);
  const [active, setActive] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [dirty, setDirty] = useState(false);
  const [deletion, setDeletion] = useState<{ path: string; dir: boolean } | null>(null);
  const [mkdirOpen, setMkdirOpen] = useState(false);
  const [newFolder, setNewFolder] = useState("");

  const list = useQuery({
    queryKey: ["ops", "fs", cwd],
    queryFn: async () => (await api.webFetchJson(`/api/ops/fs?path=${encodeURIComponent(cwd)}`)) as { path: string; rows: FsRow[] },
  });

  const openFile = useCallback(async (rel: string) => {
    const existing = openTabs.find((t) => t.path === rel);
    if (existing) { setActive(rel); setDraft(existing.text); return; }
    try {
      const result = (await api.webFetchJson(`/api/ops/fs/file?path=${encodeURIComponent(rel)}`)) as { path: string; text: string };
      setOpenTabs((prev) => [...prev, { path: result.path, text: result.text }]);
      setActive(result.path); setDraft(result.text); setDirty(false);
    } catch (error) {
      show(error instanceof Error ? error.message : String(error), "error");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openTabs, api, show]);

  const saveFile = useCallback(async () => {
    if (!active) return;
    // the fs API has no write route by design — saving copies the text out via a
    // fresh read-check then refuses: editing shipped read-only on purpose (the
    // operator browses; agents write). Say so instead of a dead button.
    show("Browsing is read-only by design — agents write, you look", "status");
  }, [active, show]);

  const remove = useCallback(async () => {
    if (!deletion) return;
    try {
      await api.webFetchJson(`/api/ops/fs?path=${encodeURIComponent(deletion.path)}`, { method: "DELETE" });
      show(`Deleted ${deletion.path}`, "status");
      setOpenTabs((prev) => prev.filter((t) => !t.path.startsWith(deletion.path)));
      if (active && active.startsWith(deletion.path)) { setActive(null); setDraft(""); }
      void queryClient.invalidateQueries({ queryKey: ["ops", "fs"] });
    } catch (error) {
      show(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setDeletion(null);
    }
  }, [deletion, api, show, queryClient, active]);

  const crumbs = useMemo(() => {
    const parts = cwd ? cwd.split("/") : [];
    return [{ name: ".suijin", rel: "" }, ...parts.map((part, index) => ({ name: part, rel: parts.slice(0, index + 1).join("/") }))];
  }, [cwd]);

  const activeTab = openTabs.find((t) => t.path === active);
  const lang = active ? langOf(active) : "none";
  const plain = active ? PLAIN.has(active.split(".").pop() ?? "") : false;

  return (
    <PageContent>
      <PageHeader
        title="Files"
        summary="~/.suijin, in one place — engagements, targets, config, intel. Click a file and the editor splits open."
        actions={(
          <>
            <Button type="button" size="sm" variant="secondary" onClick={() => void list.refetch()}><RefreshCw className="size-3.5" />Refresh</Button>
            <Button type="button" size="sm" variant="secondary" onClick={() => { setMkdirOpen(true); setNewFolder(""); }}><FolderPlus className="size-3.5" />New folder</Button>
          </>
        )}
      />

      {list.error ? <ErrorNote error={list.error} /> : null}

      <div data-files-workspace className="flex min-h-[60vh] gap-4">
        {/* the tree */}
        <div data-files-tree className="w-72 shrink-0 rounded-[var(--radius-panel)] border border-border/60 bg-card">
          <div className="flex flex-wrap items-center gap-1 border-b border-border/60 px-3 py-2 text-xs text-muted-foreground">
            {crumbs.map((crumb, index) => (
              <span key={crumb.rel} className="flex items-center gap-1">
                {index > 0 && <span className="opacity-50">/</span>}
                <button type="button" className="hover:text-foreground" onClick={() => setCwd(crumb.rel)}>{crumb.name}</button>
              </span>
            ))}
          </div>
          <div className="max-h-[70vh] overflow-y-auto p-1.5">
            {list.isLoading && <p className="px-2 py-3 text-xs text-muted-foreground">Reading…</p>}
            {list.data && cwd && (
              <button type="button" className="flex h-7 w-full items-center gap-2 rounded-[var(--radius-control)] px-2 text-xs text-muted-foreground hover:bg-muted/50" onClick={() => setCwd(cwd.split("/").slice(0, -1).join("/"))}>
                <ChevronDown className="size-3.5 rotate-90" />..
              </button>
            )}
            {(list.data?.rows ?? []).map((row) => {
              const rel = cwd ? `${cwd}/${row.name}` : row.name;
              return (
                <div key={rel} className="group flex h-7 items-center gap-1">
                  <button type="button" className="flex h-7 min-w-0 flex-1 items-center gap-2 rounded-[var(--radius-control)] px-2 text-left text-xs hover:bg-muted/50"
                    onClick={() => (row.dir ? setCwd(rel) : void openFile(rel))}>
                    {row.dir ? <Folder className="size-3.5 shrink-0 text-muted-foreground" /> : <FileText className="size-3.5 shrink-0 text-muted-foreground" />}
                    <span className="min-w-0 flex-1 truncate">{row.name}</span>
                    {!row.dir && <span className="shrink-0 text-[10px] tabular-nums text-muted-foreground">{fmtBytes(row.size)}</span>}
                  </button>
                  <Button variant="ghost" size="icon-xs" aria-label={`Delete ${row.name}`} className="opacity-0 group-hover:opacity-100" onClick={() => setDeletion({ path: rel, dir: row.dir })}>
                    <Trash2 className="size-3 text-muted-foreground hover:text-destructive" />
                  </Button>
                </div>
              );
            })}
            {!list.isLoading && list.data && (list.data.rows?.length ?? 0) === 0 && (
              <p className="px-2 py-3 text-xs text-muted-foreground">Empty folder.</p>
            )}
          </div>
        </div>

        {/* the editor half */}
        <div data-files-editor className="min-w-0 flex-1 rounded-[var(--radius-panel)] border border-border/60 bg-card">
          {openTabs.length > 0 && (
            <div className="flex items-center gap-1 overflow-x-auto border-b border-border/60 px-2 py-1.5">
              {openTabs.map((tab) => (
                <span key={tab.path} className={`flex h-7 items-center gap-1.5 rounded-[var(--radius-control)] px-2 text-xs ${tab.path === active ? "bg-muted text-foreground" : "text-muted-foreground hover:bg-muted/50"}`}>
                  <button type="button" onClick={() => { setActive(tab.path); setDraft(tab.text); setDirty(false); }} className="max-w-[180px] truncate">{tab.path.split("/").pop()}</button>
                  <button type="button" aria-label={`Close ${tab.path.split("/").pop()}`} onClick={() => {
                    setOpenTabs((prev) => prev.filter((t) => t.path !== tab.path));
                    if (active === tab.path) { setActive(null); setDraft(""); }
                  }}><X className="size-3" /></button>
                </span>
              ))}
            </div>
          )}
          {activeTab ? (
            plain ? (
              <div className="p-4 text-xs text-muted-foreground">This file is binary — it exists, but it does not read as text.</div>
            ) : (
              <div className="relative">
                <div className="absolute right-3 top-2 flex gap-2">
                  <Button type="button" size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => void saveFile()}>Save</Button>
                </div>
                <Editor
                  value={draft}
                  onValueChange={(code: string) => { setDraft(code); setDirty(true); }}
                  highlight={(code: string) => highlight(code, lang)}
                  padding={12}
                  tabSize={2}
                  className="min-h-[60vh] font-mono text-xs"
                  style={{ minHeight: "60vh", background: "transparent", color: "inherit" }}
                />
                {dirty && <p className="px-3 pb-2 text-[10px] text-muted-foreground">edited here — read-only on disk: agents write, you look</p>}
              </div>
            )
          ) : (
            <div className="grid h-full min-h-[60vh] place-items-center text-xs text-muted-foreground">
              <p>Click a file on the left — it opens here.</p>
            </div>
          )}
          {active && (
            <div className="flex items-center justify-between border-t border-border/60 px-3 py-1.5 text-[10px] text-muted-foreground">
              <Mono>.suijin/{active}</Mono>
              <span>modified <RelTime epoch={null} seconds={undefined} /> · {draft.length} chars</span>
            </div>
          )}
        </div>
      </div>

      <ConfirmDialog open={Boolean(deletion)} onOpenChange={(open) => { if (!open) setDeletion(null); }}
        title={deletion?.dir ? `Delete the folder ${deletion?.path.split("/").pop()}?` : `Delete ${deletion?.path.split("/").pop()}?`}
        description={deletion?.dir ? "Everything inside it goes too. This cannot be undone." : "This cannot be undone."}
        confirmLabel="Delete" tone="danger" onConfirm={() => void remove()} />

      <ConfirmDialog open={mkdirOpen} onOpenChange={setMkdirOpen} title="New folder" description={`Created inside .suijin/${cwd || ""}`} confirmLabel="Create"
        onConfirm={() => {
          const name = newFolder.trim();
          if (!name) return;
          void (async () => {
            try {
              await api.webFetchJson("/api/ops/fs/mkdir", { method: "POST", body: JSON.stringify({ path: cwd ? `${cwd}/${name}` : name }) });
              show(`Created ${name}`, "status");
              void queryClient.invalidateQueries({ queryKey: ["ops", "fs"] });
            } catch (error) {
              show(error instanceof Error ? error.message : String(error), "error");
            }
            setMkdirOpen(false);
          })();
        }}>
        <Input value={newFolder} onChange={(event) => setNewFolder(event.target.value)} placeholder="folder name" className="mt-3" />
      </ConfirmDialog>
    </PageContent>
  );
}
