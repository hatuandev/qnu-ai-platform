/**
 * TanStack Query hooks for Lifecycle domain.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { knowledgeKeys } from "../knowledge/queries";
import {
  commitLifecycleAction,
  createLifecyclePreview,
  getLifecycleAction,
  listPendingDeletions,
} from "./requests";
import type {
  LifecycleActionReceipt,
  LifecycleActionRequest,
  LifecyclePreviewRequest,
} from "./types";

export const lifecycleKeys = {
  all: ["v1", "lifecycle"] as const,

  action: (workspaceId: string, actionId: string) =>
    [...lifecycleKeys.all, "action", workspaceId, actionId] as const,

  deletions: (
    workspaceId: string,
    kind?: "collection" | "source",
    collectionId?: string | null,
  ) =>
    [
      ...lifecycleKeys.all,
      "deletions",
      workspaceId,
      kind ?? "all",
      collectionId ?? "all",
    ] as const,
};

export function usePendingDeletionsQuery(
  workspaceId?: string | null,
  params?: { kind?: "collection" | "source"; collectionId?: string | null },
  enabled = true,
) {
  return useQuery({
    queryKey: workspaceId
      ? lifecycleKeys.deletions(workspaceId, params?.kind, params?.collectionId)
      : [...lifecycleKeys.all, "deletions", "empty"],
    queryFn: ({ signal }) => {
      if (!workspaceId) throw new Error("workspaceId is required");
      return listPendingDeletions(workspaceId, params, { signal });
    },
    enabled: Boolean(workspaceId && enabled),
    refetchInterval: (query) => {
      const items = query.state.data;
      return items && items.length > 0 ? 2500 : false;
    },
  });
}

export function useLifecycleActionQuery(
  workspaceId?: string | null,
  actionId?: string | null,
) {
  return useQuery({
    queryKey:
      workspaceId && actionId
        ? lifecycleKeys.action(workspaceId, actionId)
        : [...lifecycleKeys.all, "action", "empty"],
    queryFn: ({ signal }) => {
      if (!workspaceId || !actionId)
        throw new Error("workspaceId and actionId are required");
      return getLifecycleAction(workspaceId, actionId, { signal });
    },
    enabled: Boolean(workspaceId && actionId),
    refetchInterval: (query) => {
      const data = query.state.data;
      if (!data) return 2000;
      return data.status === "pending" || data.status === "preview"
        ? 2000
        : false;
    },
  });
}

export function useCreateLifecyclePreviewMutation(workspaceId?: string | null) {
  return useMutation({
    mutationFn: ({
      data,
      signal,
    }: {
      data: LifecyclePreviewRequest;
      signal?: AbortSignal;
    }) => {
      if (!workspaceId) throw new Error("workspaceId is required");
      return createLifecyclePreview(workspaceId, data, { signal });
    },
  });
}

export function useCommitLifecycleActionMutation(workspaceId?: string | null) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      data,
      idempotencyKey,
    }: {
      data: LifecycleActionRequest;
      idempotencyKey?: string;
    }) => {
      if (!workspaceId) throw new Error("workspaceId is required");
      return commitLifecycleAction(workspaceId, data, idempotencyKey);
    },
    onSuccess: (receipt: LifecycleActionReceipt) => {
      if (workspaceId) {
        void queryClient.setQueryData(
          lifecycleKeys.action(workspaceId, receipt.id),
          receipt,
        );
        // Refresh active background deletions immediately so UI shows purge status
        if (receipt.action === "delete") {
          void queryClient.invalidateQueries({
            queryKey: [...lifecycleKeys.all, "deletions", workspaceId],
          });
        }
        // If source delete, invalidate knowledge sources
        if (receipt.kind === "source") {
          void queryClient.invalidateQueries({
            queryKey: [...knowledgeKeys.all, "sources", workspaceId],
          });
        }
        // If collection delete, drop list entry and cached collection detail
        if (receipt.kind === "collection") {
          queryClient.removeQueries({
            queryKey: knowledgeKeys.collection(
              workspaceId,
              receipt.resource_id,
            ),
          });
          void queryClient.invalidateQueries({
            queryKey: [...knowledgeKeys.all, "collections", workspaceId],
          });
        }
      }
    },
  });
}
