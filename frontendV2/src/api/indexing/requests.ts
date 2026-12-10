import { v1Client } from "../v1-client";
import { indexingPaths } from "./endpoints";

export type IndexRunCreatedResponse = {
  id: string;
  generation: number;
  status: string;
  created?: boolean;
};

export function startCollectionIndexingRun(
  workspaceId: string,
  collectionId: string,
  options?: { idempotencyKey?: string; signal?: AbortSignal },
) {
  const idempotencyKey =
    options?.idempotencyKey ??
    `republish-${collectionId}-${Date.now().toString(36)}`;
  return v1Client.post<IndexRunCreatedResponse>(
    indexingPaths.runs(workspaceId, collectionId),
    {},
    {
      idempotencyKey,
      signal: options?.signal,
      timeoutMs: 120_000,
    },
  );
}
