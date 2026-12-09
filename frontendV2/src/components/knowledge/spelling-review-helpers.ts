import type { Suggestion } from "@/api/ocr/requests";
import type { SpellingFilter } from "@/components/knowledge/spelling-review-types";
import type { SuggestionDecision } from "@/lib/spelling-replacement-helpers";

export type SuggestionCounts = {
  pending: number;
  applied: number;
  ignored: number;
  withheld: number;
  total: number;
};

export type SpellingFilterTab = {
  id: Exclude<SpellingFilter, "all">;
  label: string;
  count: number;
  title?: string;
};

export const suggestionKey = (item: {
  evidence_id: string;
  start: number;
  end: number;
}) => `${item.evidence_id}:${item.start}:${item.end}`;

export function computeTabSuggestions(
  allSuggestions: Suggestion[],
  withheldSuggestions: Suggestion[],
  viewDecisions: Map<string, SuggestionDecision>,
  filter: SpellingFilter,
  withheldOnlyUnresolved: boolean,
): Suggestion[] {
  if (filter === "withheld") {
    const activeWithheld = withheldSuggestions.filter(
      (s) => viewDecisions.get(suggestionKey(s))?.status !== "ignored",
    );
    if (withheldOnlyUnresolved) {
      return activeWithheld.filter((s) => !viewDecisions.has(suggestionKey(s)));
    }
    const unresolved: Suggestion[] = [];
    const resolved: Suggestion[] = [];
    for (const s of activeWithheld) {
      if (viewDecisions.has(suggestionKey(s))) {
        resolved.push(s);
      } else {
        unresolved.push(s);
      }
    }
    return [...unresolved, ...resolved];
  }

  if (filter === "ignored") {
    const seen = new Set<string>();
    const result: Suggestion[] = [];
    for (const s of [...withheldSuggestions, ...allSuggestions]) {
      const key = suggestionKey(s);
      if (seen.has(key)) continue;
      seen.add(key);
      if (viewDecisions.get(key)?.status === "ignored") result.push(s);
    }
    return result;
  }

  if (filter === "applied") {
    const seen = new Set<string>();
    const result: Suggestion[] = [];
    for (const s of [...allSuggestions, ...withheldSuggestions]) {
      const key = suggestionKey(s);
      if (seen.has(key)) continue;
      seen.add(key);
      const status = viewDecisions.get(key)?.status;
      if (status === "applied" || status === "custom") result.push(s);
    }
    return result;
  }

  return allSuggestions.filter((s) => {
    const key = suggestionKey(s);
    const d = viewDecisions.get(key);
    const status = d?.status || "pending";
    if (filter === "pending") return status === "pending";
    return true;
  });
}

export function filterSuggestionsByQuery(
  tabSuggestions: Suggestion[],
  searchQuery: string,
  unitPageById: Map<string, number>,
): Suggestion[] {
  const needle = searchQuery.trim().toLowerCase();
  if (!needle) return tabSuggestions;
  return tabSuggestions.filter((s) => {
    const page = unitPageById.get(s.evidence_id);
    const pageText = page != null ? `trang ${page}` : "";
    return (
      s.original.toLowerCase().includes(needle) ||
      s.replacement.toLowerCase().includes(needle) ||
      s.reason.toLowerCase().includes(needle) ||
      pageText.includes(needle)
    );
  });
}

export function computeSuggestionCounts(
  allSuggestions: Suggestion[],
  withheldSuggestions: Suggestion[],
  viewDecisions: Map<string, SuggestionDecision>,
): SuggestionCounts {
  let pending = 0;
  let applied = 0;
  let withheld = 0;
  const seen = new Set<string>();
  const ignoredKeys = new Set<string>();

  for (const s of allSuggestions) {
    const key = suggestionKey(s);
    seen.add(key);
    const status = viewDecisions.get(key)?.status || "pending";
    if (status === "pending") pending++;
    else if (status === "applied" || status === "custom") applied++;
    else if (status === "ignored") ignoredKeys.add(key);
  }

  for (const s of withheldSuggestions) {
    const key = suggestionKey(s);
    const status = viewDecisions.get(key)?.status;
    if (status === "ignored") {
      ignoredKeys.add(key);
    } else if (status === "applied" || status === "custom") {
      applied++;
    } else {
      withheld++;
    }
    seen.add(key);
  }

  return {
    pending,
    applied,
    ignored: ignoredKeys.size,
    withheld,
    total: seen.size,
  };
}

export function collectOpenSuggestions(
  allSuggestions: Suggestion[],
  withheldSuggestions: Suggestion[],
  viewDecisions: Map<string, SuggestionDecision>,
): Suggestion[] {
  const seen = new Set<string>();
  const result: Suggestion[] = [];
  for (const s of [...allSuggestions, ...withheldSuggestions]) {
    const key = suggestionKey(s);
    if (seen.has(key)) continue;
    seen.add(key);
    if (!viewDecisions.has(key)) result.push(s);
  }
  return result;
}
