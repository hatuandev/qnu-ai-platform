import type { Suggestion, TextUnit } from "@/api/ocr/requests";
import type { SuggestionDecision } from "@/lib/spelling-replacement-helpers";

export type FindReplaceMatch = {
  id: string;
  evidence_id: string;
  page: number;
  locationLabel: string;
  start: number;
  end: number;
  original: string;
  beforeSnippet: string;
  afterSnippet: string;
  linkedSuggestionKey: string | null;
};

export type FindReplaceEdit = {
  key: string;
  evidence_id: string;
  start: number;
  end: number;
  original: string;
  replacement: string;
};

export type FindReplaceBatch = {
  id: string;
  findText: string;
  replacement: string;
  extraKeys: string[];
  linkedPrevDecisions: Array<{
    key: string;
    prev: SuggestionDecision | undefined;
  }>;
  totalCount: number;
};

const WORD_CHAR_RE = /[\p{L}\p{N}]/u;
const NUMERIC_ONLY_RE = /^[\d.,\s/%-]+$/;

export function isNumericOnlyQuery(query: string): boolean {
  const trimmed = query.trim();
  return trimmed.length > 0 && NUMERIC_ONLY_RE.test(trimmed);
}

function formatUnitLocation(unit: TextUnit): string {
  if (unit.row != null && unit.column != null) {
    return `Ô bảng (H${unit.row}, C${unit.column})`;
  }
  return "Đoạn văn";
}

function spansOverlap(
  aStart: number,
  aEnd: number,
  bStart: number,
  bEnd: number,
): boolean {
  return aStart < bEnd && bStart < aEnd;
}

/**
 * Scan all review document units using Unicode code-point offsets matching
 * `applySuggestionsToText` so every match can be saved atomically via `buildTextChanges`.
 */
export function findReplaceMatches(params: {
  units: TextUnit[];
  findText: string;
  wholeWord: boolean;
  matchCase: boolean;
  suggestions: Suggestion[];
  decisions: Map<string, SuggestionDecision>;
  existingExtraEdits: Map<string, FindReplaceEdit>;
  maxMatches?: number;
}): { matches: FindReplaceMatch[]; totalFound: number } {
  const {
    units,
    findText,
    wholeWord,
    matchCase,
    suggestions,
    decisions,
    existingExtraEdits,
    maxMatches = 300,
  } = params;

  const needle = findText;
  if (!needle) return { matches: [], totalFound: 0 };

  const needleChars = Array.from(
    matchCase ? needle : needle.toLocaleLowerCase("vi"),
  );
  const needleLen = needleChars.length;
  if (needleLen === 0) return { matches: [], totalFound: 0 };

  // Index existing suggestions and occupied spans per evidence_id
  const exactSuggestionByKey = new Map<string, Suggestion>();
  const occupiedByEvidence = new Map<
    string,
    Array<{ start: number; end: number }>
  >();

  for (const s of suggestions) {
    const key = `${s.evidence_id}:${s.start}:${s.end}`;
    exactSuggestionByKey.set(key, s);
    const dec = decisions.get(key);
    if (dec && (dec.status === "applied" || dec.status === "custom")) {
      const list = occupiedByEvidence.get(s.evidence_id) ?? [];
      list.push({ start: s.start, end: s.end });
      occupiedByEvidence.set(s.evidence_id, list);
    }
  }

  for (const edit of existingExtraEdits.values()) {
    const list = occupiedByEvidence.get(edit.evidence_id) ?? [];
    list.push({ start: edit.start, end: edit.end });
    occupiedByEvidence.set(edit.evidence_id, list);
  }

  const matches: FindReplaceMatch[] = [];
  let totalFound = 0;

  for (const unit of units) {
    const rawChars = Array.from(unit.text);
    const cmpChars = matchCase
      ? rawChars
      : Array.from(unit.text.toLocaleLowerCase("vi"));

    // Guard against rare Unicode case-folding length drift
    if (cmpChars.length !== rawChars.length) continue;

    const occupied = occupiedByEvidence.get(unit.evidence_id) ?? [];
    const locationLabel = formatUnitLocation(unit);
    let idx = 0;

    while (idx <= cmpChars.length - needleLen) {
      let matched = true;
      for (let j = 0; j < needleLen; j++) {
        if (cmpChars[idx + j] !== needleChars[j]) {
          matched = false;
          break;
        }
      }
      if (!matched) {
        idx += 1;
        continue;
      }

      const start = idx;
      const end = idx + needleLen;

      if (wholeWord) {
        const beforeCh = start > 0 ? rawChars[start - 1] : undefined;
        const afterCh = end < rawChars.length ? rawChars[end] : undefined;
        if (
          (beforeCh !== undefined && WORD_CHAR_RE.test(beforeCh)) ||
          (afterCh !== undefined && WORD_CHAR_RE.test(afterCh))
        ) {
          idx += 1;
          continue;
        }
      }

      const isOccupied = occupied.some((occ) =>
        spansOverlap(start, end, occ.start, occ.end),
      );
      if (isOccupied) {
        idx = end;
        continue;
      }

      totalFound += 1;
      if (matches.length < maxMatches) {
        const key = `${unit.evidence_id}:${start}:${end}`;
        const linked = exactSuggestionByKey.has(key) ? key : null;
        const snippetStart = Math.max(0, start - 36);
        const snippetEnd = Math.min(rawChars.length, end + 36);
        const beforeSnippet =
          (snippetStart > 0 ? "…" : "") +
          rawChars.slice(snippetStart, start).join("");
        const afterSnippet =
          rawChars.slice(end, snippetEnd).join("") +
          (snippetEnd < rawChars.length ? "…" : "");

        matches.push({
          id: key,
          evidence_id: unit.evidence_id,
          page: unit.page,
          locationLabel,
          start,
          end,
          original: rawChars.slice(start, end).join(""),
          beforeSnippet,
          afterSnippet,
          linkedSuggestionKey: linked,
        });
      }

      idx = end;
    }
  }

  return { matches, totalFound };
}
