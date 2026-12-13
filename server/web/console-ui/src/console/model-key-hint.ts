import { providerLabel } from "./hero/model-picker";

/** One opinion on whether the composer chip's model can actually run: a model
 * counts as ready only when the catalog of CONNECTED providers lists it. Both
 * catalog sources list configured providers only (the hero's
 * `/api/console/available-models` skips unconfigured providers; the chat
 * composer's `/api/console/models` reports them as diagnostics), so a selected
 * model missing from the list means its key is missing. The chip says so
 * BEFORE the send (operator 2026-11-17), never only as an error afterwards. */
export function unconfiguredModelHint(
  runtime: { providerId?: string; model?: string } | null | undefined,
  listed: readonly { id: string; provider: string }[],
): string | null {
  const model = runtime?.model;
  const providerId = runtime?.providerId;
  if (!model || !providerId) return null;
  if (listed.some(row => row.id === model && row.provider === providerId)) return null;
  if (listed.length === 0) return "No model provider is connected yet — add a key in Settings.";
  return `${providerLabel(providerId)} isn't connected yet — add its key in Settings.`;
}
