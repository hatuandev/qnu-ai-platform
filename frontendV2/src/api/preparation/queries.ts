/**
 * TanStack Query hooks for Preparation domain.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  cancelPreparationIntent,
  createPreparationIntent,
  getPreparationBatchStatus,
  getPreparationIntent,
  listPreparationIntents,
} from "./requests";
import type { PreparationRequestInput } from "./types";

export const preparationKeys = {
  all: ["v1", "preparation"] as const,

  batchStatus: (workspaceId: string, intentIds: readonly string[]) =>
    [...preparationKeys.all, "batch-status", workspaceId, intentIds] as const,

  intents: (workspaceId: string, collectionId: string, sourceId: string) =>
    [
      ...preparationKeys.all,
      "intents",
      workspaceId,
      collectionId,
      sourceId,
    ] as const,

  intent: (workspaceId: string, collectionId: string, intentId: string) =>
    [
      ...preparationKeys.all,
      "intent",
      workspaceId,
      collectionId,
      intentId,
    ] as const,
};

export function usePreparationIntentQuery(
  workspaceId?: string | null,
  collectionId?: string | null,
  intentId?: string | null,
  options?: { enabled?: boolean; refetchIntervalMs?: number },
) {
  return useQuery({
    queryKey:
      workspaceId && collectionId && intentId
        ? preparationKeys.intent(workspaceId, collectionId, intentId)
        : [...preparationKeys.all, "intent", "empty"],
    queryFn: ({ signal }) => {
      if (!workspaceId || !collectionId || !intentId)
        throw new Error("workspaceId, collectionId and intentId are required");
      return getPreparationIntent(workspaceId, collectionId, intentId, {
        signal,
      });
    },
    enabled: Boolean(
      workspaceId && collectionId && intentId && (options?.enabled ?? true),
    ),
    refetchInterval: (query) => {
      const data = query.state.data;
      if (!data) return options?.refetchIntervalMs ?? 2000;
      const isRunning =
        data.status === "queued" ||
        data.status === "waiting_ocr" ||
        data.status === "compiling";
      return isRunning ? (options?.refetchIntervalMs ?? 2500) : false;
    },
  });
}

export function usePreparationIntentsQuery(
  workspaceId?: string | null,
  collectionId?: string | null,
  sourceId?: string | null,
) {
  return useQuery({
    queryKey:
      workspaceId && collectionId && sourceId
        ? preparationKeys.intents(workspaceId, collectionId, sourceId)
        : [...preparationKeys.all, "intents", "empty"],
    queryFn: ({ signal }) => {
      if (!workspaceId || !collectionId || !sourceId)
        throw new Error("workspaceId, collectionId and sourceId are required");
      return listPreparationIntents(workspaceId, collectionId, sourceId, 20, {
        signal,
      });
    },
    enabled: Boolean(workspaceId && collectionId && sourceId),
  });
}

export function usePreparationBatchStatusQuery(
  workspaceId?: string | null,
  intentIds: readonly string[] = [],
  options?: { enabled?: boolean; refetchIntervalMs?: number | false },
) {
  const normalizedIds = intentIds.slice(0, 100);
  const baseInterval = options?.refetchIntervalMs ?? 3000;
  return useQuery({
    queryKey: workspaceId
      ? preparationKeys.batchStatus(workspaceId, normalizedIds)
      : [...preparationKeys.all, "batch-status", "empty"],
    queryFn: ({ signal }) => {
      if (!workspaceId || normalizedIds.length === 0) {
        return Promise.resolve({ items: [] });
      }
      return getPreparationBatchStatus(workspaceId, normalizedIds, { signal });
    },
    enabled: Boolean(
      workspaceId && normalizedIds.length > 0 && (options?.enabled ?? true),
    ),
    refetchInterval: (query) => {
      if (baseInterval === false) return false;
      const items = query.state.data?.items;
      if (items && items.length > 0) {
        const hasActive = items.some(
          (entry) =>
            entry.intent.status === "queued" ||
            entry.intent.status === "waiting_ocr" ||
            entry.intent.status === "compiling",
        );
        if (!hasActive) return false;
      }
      return Math.min(
        30000,
        baseInterval * 2 ** Math.min(query.state.fetchFailureCount, 3),
      );
    },
    retry: false,
  });
}

export function useCreatePreparationIntentMutation(
  workspaceId?: string | null,
  collectionId?: string | null,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      sourceId,
      input,
      idempotencyKey,
      signal,
    }: {
      sourceId: string;
      input: PreparationRequestInput;
      idempotencyKey?: string;
      signal?: AbortSignal;
    }) => {
      if (!workspaceId || !collectionId)
        throw new Error("workspaceId and collectionId are required");
      return createPreparationIntent(
        workspaceId,
        collectionId,
        sourceId,
        input,
        idempotencyKey,
        { signal },
      );
    },
    onSuccess: (data, variables) => {
      if (workspaceId && collectionId) {
        void queryClient.invalidateQueries({
          queryKey: preparationKeys.intents(
            workspaceId,
            collectionId,
            variables.sourceId,
          ),
        });
        void queryClient.setQueryData(
          preparationKeys.intent(workspaceId, collectionId, data.intent.id),
          data.intent,
        );
      }
    },
  });
}

export function useCancelPreparationIntentMutation(
  workspaceId?: string | null,
  collectionId?: string | null,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (intentId: string) => {
      if (!workspaceId || !collectionId)
        throw new Error("workspaceId and collectionId are required");
      return cancelPreparationIntent(workspaceId, collectionId, intentId);
    },
    onSuccess: (data) => {
      if (workspaceId && collectionId) {
        void queryClient.setQueryData(
          preparationKeys.intent(workspaceId, collectionId, data.id),
          data,
        );
        void queryClient.invalidateQueries({
          queryKey: preparationKeys.intents(
            workspaceId,
            collectionId,
            data.source_id,
          ),
        });
      }
    },
  });
}
