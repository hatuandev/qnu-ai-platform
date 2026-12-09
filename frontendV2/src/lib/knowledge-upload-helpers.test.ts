import assert from "node:assert/strict";
import test from "node:test";
import {
  executeUploadPoolBatch,
  getOrCreateUploadIdempotencyKey,
  pruneUploadIdempotencyKeys,
} from "./knowledge-upload-helpers.ts";

function makeFakeFile(name: string): File {
  return { name, size: 1024, lastModified: 1 } as File;
}

test("getOrCreateUploadIdempotencyKey preserves key for failed file retry and prunes removed files", () => {
  const keyMap = new Map<File, string>();
  const fileA = makeFakeFile("a.pdf");
  const fileB = makeFakeFile("b.pdf");

  const firstKeyA = getOrCreateUploadIdempotencyKey(keyMap, fileA, 0);
  const retryKeyA = getOrCreateUploadIdempotencyKey(keyMap, fileA, 0);
  const keyB = getOrCreateUploadIdempotencyKey(keyMap, fileB, 1);

  assert.equal(retryKeyA, firstKeyA);
  assert.notEqual(keyB, firstKeyA);

  pruneUploadIdempotencyKeys(keyMap, [fileA]);
  assert.equal(keyMap.has(fileA), true);
  assert.equal(keyMap.has(fileB), false);
});

test("executeUploadPoolBatch invalidates once after batch and reuses idempotency key on retry", async () => {
  const fileA = makeFakeFile("a.pdf");
  const fileB = makeFakeFile("b.pdf");
  const fileC = makeFakeFile("c.pdf");
  const idempotencyKeys = new Map<File, string>();
  const seenKeysByFile = new Map<string, string[]>();
  let batchInvalidateCount = 0;
  let shouldFailB = true;

  const firstRun = await executeUploadPoolBatch({
    files: [fileA, fileB, fileC],
    concurrency: 3,
    idempotencyKeys,
    uploadFile: async ({ file, idempotencyKey }) => {
      const list = seenKeysByFile.get(file.name) ?? [];
      list.push(idempotencyKey);
      seenKeysByFile.set(file.name, list);
      if (file === fileB && shouldFailB) {
        throw new Error("timeout");
      }
      return { id: file.name };
    },
    onBatchComplete: () => {
      batchInvalidateCount += 1;
    },
  });

  assert.equal(firstRun.succeededSources.length, 2);
  assert.equal(firstRun.failedEntries.length, 1);
  assert.equal(firstRun.failedEntries[0].file, fileB);
  assert.equal(batchInvalidateCount, 1);

  shouldFailB = false;
  const retryRun = await executeUploadPoolBatch({
    files: [fileB],
    concurrency: 3,
    idempotencyKeys,
    uploadFile: async ({ file, idempotencyKey }) => {
      const list = seenKeysByFile.get(file.name) ?? [];
      list.push(idempotencyKey);
      seenKeysByFile.set(file.name, list);
      return { id: file.name };
    },
    onBatchComplete: () => {
      batchInvalidateCount += 1;
    },
  });

  assert.equal(retryRun.succeededSources.length, 1);
  assert.equal(retryRun.failedEntries.length, 0);
  assert.equal(batchInvalidateCount, 2);
  const keysForB = seenKeysByFile.get("b.pdf") ?? [];
  assert.equal(keysForB.length, 2);
  assert.equal(keysForB[0], keysForB[1]);
});

test("executeUploadPoolBatch stops queued files on abort and skips invalidation if nothing succeeded", async () => {
  const files = [
    makeFakeFile("1.pdf"),
    makeFakeFile("2.pdf"),
    makeFakeFile("3.pdf"),
    makeFakeFile("4.pdf"),
  ];
  const controller = new AbortController();
  const started: string[] = [];
  let batchInvalidateCount = 0;

  const result = await executeUploadPoolBatch({
    files,
    concurrency: 2,
    idempotencyKeys: new Map(),
    signal: controller.signal,
    uploadFile: async ({ file }) => {
      started.push(file.name);
      controller.abort();
      throw new Error("aborted");
    },
    onBatchComplete: () => {
      batchInvalidateCount += 1;
    },
  });

  assert.equal(result.aborted, true);
  assert.equal(result.succeededSources.length, 0);
  assert.equal(batchInvalidateCount, 0);
  assert.ok(started.length <= 2);
});
