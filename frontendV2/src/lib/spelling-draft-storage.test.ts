import assert from "node:assert/strict";
import test from "node:test";
import {
  clearSpellingDraft,
  loadSpellingDraft,
  saveSpellingDraft,
  spellingDraftStorageKey,
} from "./spelling-draft-storage.ts";
import type { SuggestionDecision } from "./spelling-replacement-helpers.ts";

function installMockWindowStorage() {
  const store = new Map<string, string>();
  const mockLocalStorage = {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => {
      store.set(key, value);
    },
    removeItem: (key: string) => {
      store.delete(key);
    },
  };
  (
    globalThis as unknown as {
      window: { localStorage: typeof mockLocalStorage };
    }
  ).window = {
    localStorage: mockLocalStorage,
  };
  return store;
}

test("saveSpellingDraft persists applied/custom edits across reloads and ignores server dispositions", () => {
  const store = installMockWindowStorage();
  const decisions = new Map<string, SuggestionDecision>([
    ["ev_1:0:5", { status: "applied" }],
    ["ev_2:10:15", { status: "custom", customReplacement: "chứng chỉ" }],
    ["ev_3:2:6", { status: "ignored" }],
  ]);

  saveSpellingDraft("spl_1", 0, "sha_1", decisions);
  assert.equal(store.has(spellingDraftStorageKey("spl_1", 0, "sha_1")), true);

  const restored = loadSpellingDraft(
    "spl_1",
    0,
    "sha_1",
    new Set(["ev_1:0:5", "ev_2:10:15", "ev_3:2:6"]),
    new Set(["ev_3:2:6"]),
  );

  assert.deepEqual(
    [...restored.entries()],
    [
      ["ev_1:0:5", { status: "applied" }],
      ["ev_2:10:15", { status: "custom", customReplacement: "chứng chỉ" }],
    ],
  );

  clearSpellingDraft("spl_1", 0, "sha_1");
  assert.equal(store.size, 0);
});

test("loadSpellingDraft skips stale keys and server-ignored items", () => {
  installMockWindowStorage();
  saveSpellingDraft(
    "spl_1",
    0,
    "sha_1",
    new Map<string, SuggestionDecision>([
      ["ev_stale:0:3", { status: "applied" }],
      ["ev_ignored:1:4", { status: "custom", customReplacement: "mới" }],
      ["ev_valid:2:6", { status: "applied" }],
    ]),
  );

  const restored = loadSpellingDraft(
    "spl_1",
    0,
    "sha_1",
    new Set(["ev_valid:2:6", "ev_ignored:1:4"]),
    new Set(["ev_ignored:1:4"]),
  );

  assert.deepEqual(
    [...restored.entries()],
    [["ev_valid:2:6", { status: "applied" }]],
  );
});

test("saveSpellingDraft and loadSpellingDraft preserve explicit OCR garbage deletion (empty string)", () => {
  installMockWindowStorage();
  saveSpellingDraft(
    "spl_del",
    0,
    "sha_del",
    new Map<string, SuggestionDecision>([
      ["ev_p015_b010:0:1", { status: "custom", customReplacement: "" }],
    ]),
  );

  const restored = loadSpellingDraft(
    "spl_del",
    0,
    "sha_del",
    new Set(["ev_p015_b010:0:1"]),
    new Set(),
  );

  assert.deepEqual(
    [...restored.entries()],
    [["ev_p015_b010:0:1", { status: "custom", customReplacement: "" }]],
  );
});
