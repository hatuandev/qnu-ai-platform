import { useQuery } from "@tanstack/react-query";
import {
  getOperationsSummary,
  listOperationsGroupedJobs,
  listOperationsJobs,
  listWorkspaceBackups,
} from "./requests";
import type { OperationsSummaryResponse } from "./types";

export const operationsKeys = {
  all: ["v1", "operations"] as const,
  jobs: (workspaceId: string, params?: Record<string, unknown>) =>
    [...operationsKeys.all, "jobs", workspaceId, params ?? {}] as const,
  groupedJobs: (workspaceId: string, params?: Record<string, unknown>) =>
    [...operationsKeys.all, "jobs-grouped", workspaceId, params ?? {}] as const,
  summary: (workspaceId: string) =>
    [...operationsKeys.all, "summary", workspaceId] as const,
  backups: (workspaceId: string, params?: Record<string, unknown>) =>
    [...operationsKeys.all, "backups", workspaceId, params ?? {}] as const,
};

export interface OperationsJobsFilterParams {
  kind?: string;
  status?: string;
  collection_id?: string;
  q?: string;
  created_from?: string;
  created_to?: string;
  limit?: number;
  offset?: number;
}

export function useOperationsJobsQuery(
  workspaceId?: string | null,
  params?: OperationsJobsFilterParams,
  options?: { enabled?: boolean },
) {
  const isEnabled = Boolean(workspaceId) && (options?.enabled ?? true);
  return useQuery({
    queryKey: workspaceId
      ? operationsKeys.jobs(workspaceId, params as Record<string, unknown>)
      : [...operationsKeys.all, "jobs", "empty"],
    queryFn: ({ signal }) => {
      if (!workspaceId) {
        return Promise.resolve({ items: [], total: 0, limit: 20, offset: 0 });
      }
      return listOperationsJobs(workspaceId, params, { signal });
    },
    enabled: isEnabled,
    refetchOnMount: "always",
    refetchInterval: (query) => {
      // Poll every 3s while active, and every 10s when idle so newly uploaded jobs appear automatically
      const hasActive = query.state.data?.items?.some((j) =>
        ["queued", "running", "syncing"].includes(j.status),
      );
      return hasActive ? 3000 : 10_000;
    },
  });
}

export function useOperationsGroupedJobsQuery(
  workspaceId?: string | null,
  params?: OperationsJobsFilterParams,
  options?: { enabled?: boolean },
) {
  const isEnabled = Boolean(workspaceId) && (options?.enabled ?? true);
  return useQuery({
    queryKey: workspaceId
      ? operationsKeys.groupedJobs(
          workspaceId,
          params as Record<string, unknown>,
        )
      : [...operationsKeys.all, "jobs-grouped", "empty"],
    queryFn: ({ signal }) => {
      if (!workspaceId) {
        return Promise.resolve({
          items: [],
          total: 0,
          total_jobs: 0,
          limit: 20,
          offset: 0,
        });
      }
      return listOperationsGroupedJobs(workspaceId, params, { signal });
    },
    enabled: isEnabled,
    refetchOnMount: "always",
    refetchInterval: (query) => {
      const hasActive = query.state.data?.items?.some(
        (g) => g.active_count > 0 || ["queued", "running"].includes(g.status),
      );
      return hasActive ? 3000 : 10_000;
    },
  });
}

export function useOperationsSummaryQuery(workspaceId?: string | null) {
  return useQuery({
    queryKey: workspaceId
      ? operationsKeys.summary(workspaceId)
      : [...operationsKeys.all, "summary", "empty"],
    queryFn: ({ signal }): Promise<OperationsSummaryResponse> => {
      if (!workspaceId) return Promise.resolve({});
      return getOperationsSummary(workspaceId, { signal });
    },
    enabled: Boolean(workspaceId),
    refetchInterval: (query) => {
      const h = query.state.data?.health;
      if (h && (h.running > 0 || h.queued > 0)) return 5000;
      return 30_000;
    },
  });
}

export function useWorkspaceBackupsQuery(
  workspaceId?: string | null,
  params?: { limit?: number; offset?: number },
) {
  return useQuery({
    queryKey: workspaceId
      ? operationsKeys.backups(workspaceId, params)
      : [...operationsKeys.all, "backups", "empty"],
    queryFn: ({ signal }) => {
      if (!workspaceId) {
        return Promise.resolve({ items: [], total: 0, limit: 20, offset: 0 });
      }
      return listWorkspaceBackups(workspaceId, params, { signal });
    },
    enabled: Boolean(workspaceId),
  });
}
