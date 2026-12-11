/** suijin: the rate tables and the pricing-discovery machinery died with the de-0
 * absorption (2026-12-07) — the console consumed none of it. What remains is the
 * type shape `types.ts` (ScanCostLedgerLike, the usage ledger) still speaks. */


export interface ModelRates {
  input: number;
  output: number;
  /** Cached-input rate ($/1M). Falls back to `input` if absent. */
  cachedInput?: number;
  /** Cache-write rate ($/1M); default is the five-minute Anthropic 1.25x input rate. */
  cacheWrite?: number;
}

export interface TokenUsageForPricing {
  inputTokens: number;
  outputTokens: number;
  cachedInputTokens?: number;
  /** Cache-creation tokens included in inputTokens, not additional prompt tokens. */
  cacheWriteTokens?: number;
}
/** Observed per-model usage from a runtime that performs several requests internally. */
export interface ModelTokenUsage {
  model: string;
  usage: TokenUsageForPricing;
}

