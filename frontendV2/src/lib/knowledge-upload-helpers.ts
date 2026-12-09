import { runConcurrentPool } from "./async-pool.ts";

export type UploadBatchStatus = "queued" | "uploading" | "success" | "error";

export interface UploadBatchProgressEvent {
  file: File;
  status: Exclude<UploadBatchStatus, "queued">;
  message?: string;
  activeCount: number;
  completedCount: number;
  total: number;
}

export interface UploadBatchResult<TSource> {
  succeededSources: TSource[];
  failedEntries: Array<{ file: File; reason: string }>;
  aborted: boolean;
}

export function getOrCreateUploadIdempotencyKey(
  keyMap: Map<File, string>,
  file: File,
  index: number,
  generateKey?: (file: File, index: number) => string,
): string {
  const existing = keyMap.get(file);
  if (existing) {
    return existing;
  }
  const key = generateKey
    ? generateKey(file, index)
    : `up_${Date.now()}_${index}_${Math.random().toString(36).substring(2, 9)}`;
  keyMap.set(file, key);
  return key;
}

export function pruneUploadIdempotencyKeys(
  keyMap: Map<File, string>,
  activeFiles: readonly File[],
): void {
  const activeSet = new Set(activeFiles);
  for (const file of keyMap.keys()) {
    if (!activeSet.has(file)) {
      keyMap.delete(file);
    }
  }
}

export async function executeUploadPoolBatch<TSource>({
  files,
  concurrency,
  idempotencyKeys,
  signal,
  uploadFile,
  onProgress,
  onBatchComplete,
}: {
  files: readonly File[];
  concurrency: number;
  idempotencyKeys: Map<File, string>;
  signal?: AbortSignal;
  uploadFile: (params: {
    file: File;
    index: number;
    idempotencyKey: string;
    signal?: AbortSignal;
  }) => Promise<TSource>;
  onProgress?: (event: UploadBatchProgressEvent) => void;
  onBatchComplete?: (succeededSources: TSource[]) => Promise<void> | void;
}): Promise<UploadBatchResult<TSource>> {
  const total = files.length;
  const succeededSources: TSource[] = [];
  const failedEntries: Array<{ file: File; reason: string }> = [];
  let activeCount = 0;
  let completedCount = 0;

  await runConcurrentPool(files, concurrency, async (file, index) => {
    if (signal?.aborted) {
      return;
    }

    activeCount += 1;
    onProgress?.({
      file,
      status: "uploading",
      activeCount,
      completedCount,
      total,
    });

    const idempotencyKey = getOrCreateUploadIdempotencyKey(
      idempotencyKeys,
      file,
      index,
    );

    let outcome: "success" | "error" = "error";
    let errorMessage: string | undefined;

    try {
      const source = await uploadFile({
        file,
        index,
        idempotencyKey,
        signal,
      });
      succeededSources.push(source);
      outcome = "success";
    } catch (err: unknown) {
      errorMessage =
        err instanceof Error ? err.message : "Có lỗi xảy ra khi tải lên";
      if (!signal?.aborted) {
        failedEntries.push({ file, reason: errorMessage });
      }
    } finally {
      activeCount = Math.max(0, activeCount - 1);
      completedCount += 1;
      onProgress?.({
        file,
        status: outcome,
        message: errorMessage,
        activeCount,
        completedCount,
        total,
      });
    }
  });

  if (succeededSources.length > 0) {
    await onBatchComplete?.(succeededSources);
  }

  return {
    succeededSources,
    failedEntries,
    aborted: Boolean(signal?.aborted),
  };
}
