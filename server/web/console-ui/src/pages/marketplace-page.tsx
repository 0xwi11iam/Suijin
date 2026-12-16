import { useQuery } from "@tanstack/react-query";
import { Store } from "lucide-react";
import { useBackendApi } from "@/api";
import { PageContent } from "@/components/page-header";
import { LoadingState } from "@/components/state-panel";

/**
 * /marketplace — WIP by its own label, real data behind it (operator 2026-12-16):
 * the pack catalog comes from GET /api/ops/marketplace (the marketplace loader's
 * index: remote, or the bundled catalog when unreachable). No install action is
 * offered from the web yet, so none is faked.
 */

interface MarketPack { id: string; version?: string; description?: string; [key: string]: unknown }
interface MarketAnswer { packs: MarketPack[]; error: string }

export function MarketplacePage() {
  const { webFetchJson } = useBackendApi();
  const catalog = useQuery({
    queryKey: ["ops", "marketplace"],
    queryFn: ({ signal }) => webFetchJson<MarketAnswer>("/api/ops/marketplace", { signal }),
    staleTime: 60_000,
  });
  return <PageContent>
    <header className="flex items-baseline gap-3">
      <h1 className="text-xl font-semibold tracking-[-0.02em]">Marketplace</h1>
      <span className="text-xs text-muted-foreground">WIP</span>
    </header>
    {catalog.isPending && <LoadingState label="Reading the catalog" variant="detail" />}
    {catalog.error && <p role="alert" className="text-sm text-destructive">{catalog.error.message}</p>}
    {catalog.data?.error && <p role="alert" className="text-sm text-destructive">{catalog.data.error}</p>}
    {catalog.data && !catalog.data.error && catalog.data.packs.length === 0 && (
      <div className="flex flex-col items-center gap-2 py-16 text-center text-muted-foreground">
        <Store aria-hidden="true" className="size-6" strokeWidth={1.5} />
        <p className="text-sm">No packs in the catalog yet.</p>
      </div>
    )}
    {catalog.data && catalog.data.packs.length > 0 && (
      <ul aria-label="Packs" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {catalog.data.packs.map(pack => (
          <li key={pack.id} className="rounded-[var(--radius-panel)] border border-border/60 bg-card p-4">
            <div className="flex items-baseline justify-between gap-3">
              <h2 className="truncate font-medium">{pack.id}</h2>
              {pack.version && <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{pack.version}</span>}
            </div>
            {pack.description && <p className="mt-1 line-clamp-2 text-sm text-muted-foreground">{pack.description}</p>}
          </li>
        ))}
      </ul>
    )}
  </PageContent>;
}
