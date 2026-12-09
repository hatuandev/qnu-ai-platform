import type { SuggestionDecision } from "./spelling-replacement-helpers";

const DRAFT_PREFIX = "qnu:spelling-draft";

export function spellingDraftStorageKey(
  checkId: string,
  version: number,
  canonicalSha256: string,
): string {
  return `${DRAFT_PREFIX}:${checkId}:${version}:${canonicalSha256}`;
}

export function loadSpellingDraft(
  checkId: string,
  version: number,
  canonicalSha256: string,
  validKeys: Set<string>,
  ignoredKeys: Set<string>,
): Map<string, SuggestionDecision> {
  const restored = new Map<string, SuggestionDecision>();
  if (typeof window === "undefined") return restored;
  try {
    const raw = window.localStorage.getItem(
      spellingDraftStorageKey(checkId, version, canonicalSha256),
    );
    if (!raw) return restored;
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return restored;
    for (const entry of parsed) {
      if (!Array.isArray(entry) || entry.length !== 2) continue;
      const [key, value] = entry;
      if (
        typeof key !== "string" ||
        !validKeys.has(key) ||
        ignoredKeys.has(key) ||
        typeof value !== "object" ||
        value === null
      ) {
        continue;
      }
      const record = value as Record<string, unknown>;
      if (record.status === "applied") {
        restored.set(key, { status: "applied" });
      } else if (
        record.status === "custom" &&
        typeof record.customReplacement === "string" &&
        (record.customReplacement === "" ||
          record.customReplacement.trim().length > 0)
      ) {
        restored.set(key, {
          status: "custom",
          customReplacement: record.customReplacement,
        });
      }
    }
  } catch {
    return new Map();
  }
  return restored;
}

export function saveSpellingDraft(
  checkId: string,
  version: number,
  canonicalSha256: string,
  decisions: Map<string, SuggestionDecision>,
): void {
  if (typeof window === "undefined") return;
  const key = spellingDraftStorageKey(checkId, version, canonicalSha256);
  const serializable: Array<[string, SuggestionDecision]> = [];
  for (const [itemKey, decision] of decisions.entries()) {
    if (decision.status === "applied" || decision.status === "custom") {
      serializable.push([itemKey, decision]);
    }
  }
  try {
    if (serializable.length === 0) {
      window.localStorage.removeItem(key);
    } else {
      window.localStorage.setItem(key, JSON.stringify(serializable));
    }
  } catch {
    // Ignore storage quota or private-mode errors gracefully.
  }
}

export function clearSpellingDraft(
  checkId: string,
  version: number,
  canonicalSha256: string,
): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(
      spellingDraftStorageKey(checkId, version, canonicalSha256),
    );
  } catch {
    // Ignore storage errors cleanly.
  }
}
