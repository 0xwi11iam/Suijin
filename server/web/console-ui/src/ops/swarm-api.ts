/**
 * The swarm queries and the one control door every Swarm control shares.
 *
 * Reads are polled like the rest of the console; every press goes through
 * `useSwarmRun`, which reports the route's own answer (or its error) to the
 * page's flash line and invalidates the swarm queries so the board re-reads
 * the truth instead of keeping a hopeful local copy.
 */
import { useCallback } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { OpsBoxes, OpsOverview, OpsSwarm } from "./api";
import { useFlash } from "./ui";
import { useBackendApi } from "@/api";
import { controlOutcome, type SwarmAuditRecord, type SwarmAuditVerify, type SwarmDetail, type SwarmMetrics } from "./swarm";

export const SWARM_KEY = ["ops", "swarm"] as const;

function useJson() {
  const { webFetchJson } = useBackendApi();
  return webFetchJson;
}

export function useSwarmOverview(interval = 3000) {
  const webFetchJson = useJson();
  return useQuery({ queryKey: [...SWARM_KEY, "overview"], queryFn: ({ signal }) => webFetchJson<OpsOverview>("/api/ops/overview", { signal }), refetchInterval: interval });
}

export function useSwarms(interval = 3000) {
  const webFetchJson = useJson();
  return useQuery({ queryKey: [...SWARM_KEY, "swarms"], queryFn: ({ signal }) => webFetchJson<{ swarms: OpsSwarm[] }>("/api/ops/swarms", { signal }), refetchInterval: interval });
}

export function useSwarmDetail(swarmId: string | undefined, interval = 3000) {
  const webFetchJson = useJson();
  return useQuery({
    queryKey: [...SWARM_KEY, "detail", swarmId],
    queryFn: ({ signal }) => webFetchJson<SwarmDetail>(`/api/ops/swarms/${encodeURIComponent(swarmId ?? "")}`, { signal }),
    enabled: Boolean(swarmId),
    refetchInterval: interval,
  });
}

export function useSwarmMetrics(swarmId: string | undefined, interval = 4000) {
  const webFetchJson = useJson();
  return useQuery({
    queryKey: [...SWARM_KEY, "metrics", swarmId],
    queryFn: ({ signal }) => webFetchJson<SwarmMetrics>(`/api/ops/swarm/${encodeURIComponent(swarmId ?? "")}/metrics`, { signal }),
    enabled: Boolean(swarmId),
    refetchInterval: interval,
  });
}

export function useSwarmAudit(swarmId: string | undefined, enabled = true) {
  const webFetchJson = useJson();
  return useQuery({
    queryKey: [...SWARM_KEY, "audit", swarmId],
    queryFn: ({ signal }) => webFetchJson<{ swarm: string; records: SwarmAuditRecord[] }>(`/api/ops/swarm/${encodeURIComponent(swarmId ?? "")}/audit`, { signal }),
    enabled: Boolean(swarmId) && enabled,
  });
}

export function useBoxes(interval = 4000) {
  const webFetchJson = useJson();
  return useQuery({ queryKey: [...SWARM_KEY, "boxes"], queryFn: ({ signal }) => webFetchJson<OpsBoxes>("/api/ops/boxes", { signal }), refetchInterval: interval });
}

type Method = "POST" | "DELETE";

/** One control action: runs, reports, re-reads. `pending` is the whole page's busy flag. */
export function useSwarmRun() {
  const { webFetchJson } = useBackendApi();
  const queryClient = useQueryClient();
  const { show } = useFlash();
  const action = useMutation({
    mutationFn: ({ path, method, body }: { path: string; method: Method; body?: unknown }) =>
      // The ops routes take a JSON body on every control (the handlers read `body or {}`),
      // so a verb with no arguments still sends `{}` with its content type.
      webFetchJson<unknown>(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) }),
    onSettled: () => queryClient.invalidateQueries({ queryKey: SWARM_KEY }),
  });
  const run = useCallback(async (path: string, options: { method?: Method; body?: unknown; ok?: string } = {}) => {
    try {
      const result = await action.mutateAsync({ path, method: options.method ?? "POST", body: options.body });
      const outcome = controlOutcome(result, options.ok);
      show(outcome.message, outcome.failed ? "error" : "status");
      return result;
    } catch (cause) {
      show(cause instanceof Error ? cause.message : String(cause), "error");
      return null;
    }
  }, [action, show]);
  return { run, pending: action.isPending, error: action.error instanceof Error ? action.error : null };
}

/** GET helpers the audit panel uses after a verify press. */
export function useSwarmVerify(swarmId: string | undefined) {
  const { webFetchJson } = useBackendApi();
  const queryClient = useQueryClient();
  const verify = useMutation({
    mutationFn: () => webFetchJson<SwarmAuditVerify>(`/api/ops/swarm/${encodeURIComponent(swarmId ?? "")}/audit/verify`),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: SWARM_KEY }),
  });
  return verify;
}
