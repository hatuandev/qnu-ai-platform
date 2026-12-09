/**
 * HTTP request functions for Lifecycle domain.
 */

import { v1Client } from "../v1-client";
import { lifecyclePaths } from "./endpoints";
import type {
  LifecycleActionReceipt,
  LifecycleActionRequest,
  LifecyclePreviewRequest,
} from "./types";

export async function createLifecyclePreview(
  workspaceId: string,
  data: LifecyclePreviewRequest,
  options?: { signal?: AbortSignal },
): Promise<LifecycleActionReceipt> {
  return v1Client.post<LifecycleActionReceipt>(
    lifecyclePaths.previews(workspaceId),
    data,
    {
      ...options,
      timeoutMs: 120_000,
    },
  );
}

export async function commitLifecycleAction(
  workspaceId: string,
  data: LifecycleActionRequest,
  idempotencyKey?: string,
  options?: { signal?: AbortSignal },
): Promise<LifecycleActionReceipt> {
  return v1Client.post<LifecycleActionReceipt>(
    lifecyclePaths.actions(workspaceId),
    data,
    {
      idempotencyKey,
      signal: options?.signal,
      timeoutMs: 120_000,
    },
  );
}

export async function getLifecycleAction(
  workspaceId: string,
  actionId: string,
  options?: { signal?: AbortSignal },
): Promise<LifecycleActionReceipt> {
  return v1Client.get<LifecycleActionReceipt>(
    lifecyclePaths.action(workspaceId, actionId),
    options,
  );
}

export async function listPendingDeletions(
  workspaceId: string,
  params?: { kind?: "collection" | "source"; collectionId?: string | null },
  options?: { signal?: AbortSignal },
): Promise<LifecycleActionReceipt[]> {
  return v1Client.get<LifecycleActionReceipt[]>(
    lifecyclePaths.deletions(workspaceId),
    {
      searchParams: {
        kind: params?.kind,
        collection_id: params?.collectionId ?? undefined,
      },
      signal: options?.signal,
    },
  );
}
