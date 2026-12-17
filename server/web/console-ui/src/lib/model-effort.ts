/**
 * The custom/provider model metadata helpers the Models page runs on.
 *
 * The operator connected a custom OpenAI-compatible provider and the page
 * could not answer for it: the provider had no id of its own, and the effort
 * picker only read metadata for the CATALOG provider, never for the typed
 * model id (operator 2026-12-15: "the connect custom provider is completely
 * broken"). Everything here is pure so the page stays thin and the rules
 * are testable.
 */

/** A provider name as an id: [a-z0-9_-] (the sanitization the card promises). */
export function sanitizeProviderName(raw: string): string {
  return String(raw ?? "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 64);
}

/** The env var a provider's key lives in: "my-stack" → "MY_STACK_API_KEY". */
export function envNameFor(raw: string): string {
  // EMPTY IS EMPTY (operator 2026-12-17): an unnamed provider has no key env to
  // invent - the page shows the field empty instead of a fake "API_KEY".
  const clean = String(raw ?? "").replace(/[^A-Za-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  return clean ? `${clean.toUpperCase()}_API_KEY` : "";
}

export interface DevModelMeta {
  reasoning?: boolean | { options?: unknown[] };
  reasoning_options?: { type?: string; values?: string[] }[];
  limit?: { context?: number };
}

export interface DevProviderNode {
  api?: string;
  env?: string[];
  models?: Record<string, DevModelMeta>;
}

export type DevCatalog = Record<string, DevProviderNode | undefined>;

/**
 * models.dev metadata for a model id. The provider's own node answers first
 * (with the known aliases). A provider models.dev does not list (a custom
 * gateway) or one where the id is absent falls back to the MODEL's entry
 * wherever the catalog carries it — the model's metadata is the model's own.
 */
export function modelMetaFor(catalog: DevCatalog | undefined, provider: string, model: string): DevModelMeta | undefined {
  if (!catalog || !model) return undefined;
  const alias: Record<string, string> = { "z-ai": "zai", zhipu: "zai" };
  const direct = catalog[provider] ?? catalog[alias[provider] ?? ""];
  const hit = direct?.models?.[model];
  if (hit) return hit;
  if (provider === "custom" || !direct) {
    for (const node of Object.values(catalog)) {
      const found = node?.models?.[model];
      if (found) return found;
    }
  }
  return undefined;
}

/** The effort values a model declares (reasoning_options: effort list, else a toggle). */
export function effortOptionsFromMeta(meta: DevModelMeta | undefined): string[] {
  const options = meta?.reasoning_options;
  if (!Array.isArray(options)) return [];
  for (const option of options) {
    if (option?.type === "effort" && Array.isArray(option.values) && option.values.length) return option.values;
  }
  if (options.some(option => option?.type === "toggle")) return ["on", "off"];
  return [];
}

/** Whether the model declares reasoning at all (drives the effort field's visibility). */
export function supportsReasoning(meta: DevModelMeta | undefined): boolean {
  return Boolean(meta?.reasoning);
}
