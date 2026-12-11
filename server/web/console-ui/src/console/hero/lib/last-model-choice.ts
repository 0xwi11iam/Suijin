/** Remembers the operator's recent model picks per backend so the hero's picker
 * shows them again first. The 0 engine's model-choice orchestrator died with the
 * de-0 absorption (2026-12-07): the console only ever used the recent trio.
 * localStorage, private-mode safe - a failed write just skips the memory. */
export interface ModelChoice { providerId: string; model: string }

interface ChoiceCandidate { id: string; provider: string; enabled?: boolean }

const recentKey = (backendId: string) => `suijin-recent-models:${backendId}`;

function readStore(key: string): unknown {
  try {
    return JSON.parse(localStorage.getItem(key) ?? "null");
  } catch {
    return null; // private mode or a torn write: the memory is simply empty
  }
}

function writeStore(key: string, value: unknown): void {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* private mode: silently skipped */
  }
}

export const RECENT_MODEL_LIMIT = 3;

/** Last distinct models the operator picked on this backend, most recent first. */
export function readRecentModels(backendId: string): ModelChoice[] {
  const value = readStore(recentKey(backendId));
  if (!Array.isArray(value)) return [];
  const seen = new Set<string>();
  const out: ModelChoice[] = [];
  for (const item of value as Partial<ModelChoice>[]) {
    if (!item || typeof item.providerId !== "string" || typeof item.model !== "string" || !item.providerId || !item.model) continue;
    const id = `${item.providerId}\u0000${item.model}`;
    if (seen.has(id)) continue;
    seen.add(id); out.push({ providerId: item.providerId, model: item.model });
  }
  return out.slice(0, RECENT_MODEL_LIMIT);
}

export function recordRecentModel(backendId: string, choice: ModelChoice): void {
  const next = [choice, ...readRecentModels(backendId).filter(item => item.providerId !== choice.providerId || item.model !== choice.model)];
  writeStore(recentKey(backendId), next.slice(0, RECENT_MODEL_LIMIT).map(item => ({ providerId: item.providerId, model: item.model })));
}

/** Recent picks that still exist (enabled) in the catalog, resolved to catalog rows; stale ids are dropped. */
export function resolveRecentModels<T extends ChoiceCandidate>(recents: readonly ModelChoice[], models: readonly T[]): T[] {
  const rows = new Map(models.map(model => [`${model.provider}\u0000${model.id}`, model]));
  return recents.flatMap(choice => { const row = rows.get(`${choice.providerId}\u0000${choice.model}`); return row && row.enabled !== false ? [row] : []; }).slice(0, RECENT_MODEL_LIMIT);
}
