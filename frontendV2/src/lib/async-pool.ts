/**
 * Runs an async worker over `items` with at most `concurrency` in-flight tasks.
 * Failures in individual items are handled by `worker` (or rejected at the end)
 * without preventing the pool from processing all items.
 */
export async function runConcurrentPool<T>(
  items: readonly T[],
  concurrency: number,
  worker: (item: T, index: number) => Promise<void>,
): Promise<void> {
  if (items.length === 0) return;
  const limit = Math.max(1, Math.min(Math.floor(concurrency), items.length));
  let cursor = 0;

  async function runWorker(): Promise<void> {
    while (cursor < items.length) {
      const index = cursor++;
      await worker(items[index], index);
    }
  }

  await Promise.all(Array.from({ length: limit }, () => runWorker()));
}
