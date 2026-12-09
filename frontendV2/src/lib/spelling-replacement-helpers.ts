/**
 * Spelling suggestion sequential replacement helpers.
 *
 * Guarantees that multiple suggestions applied to the same text unit
 * are executed from right-to-left (descending character offsets)
 * so preceding character positions remain strictly invariant.
 */

import type { Suggestion, TextChange, TextUnit } from "@/api/ocr/requests";

export type SuggestionDecision =
  | { status: "pending" }
  | { status: "applied" }
  | { status: "ignored" }
  | { status: "custom"; customReplacement: string };

export interface AppliedResult {
  resultText: string;
  appliedCount: number;
  errors: string[];
}

const LETTER_RE = /\p{L}/u;
const CJK_CHAR_RE = /[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/;
const ISOLATED_FOREIGN_SYMBOL_RE = /^[\u0370-\u03ff\u0400-\u04ff\ufffd]{1,3}$/;

export function isForeignCjkSuggestion(
  s: Pick<Suggestion, "original">,
): boolean {
  return (
    CJK_CHAR_RE.test(s.original) ||
    s.original.includes("\ufffd") ||
    ISOLATED_FOREIGN_SYMBOL_RE.test(s.original.trim())
  );
}

const isLetter = (ch: string | undefined) =>
  ch !== undefined && LETTER_RE.test(ch);

export function splitTextAtSuggestion(
  text: string,
  start: number,
  end: number,
  replacement?: string,
) {
  const chars = Array.from(text);
  const rawOriginal = chars.slice(start, end).join("");
  if (
    replacement !== undefined &&
    start >= 0 &&
    end <= chars.length &&
    start < end
  ) {
    const leftMid =
      start > 0 && isLetter(chars[start - 1]) && isLetter(chars[start]);
    const rightMid =
      end < chars.length && isLetter(chars[end - 1]) && isLetter(chars[end]);
    if (leftMid || rightMid) {
      const beforeChars = chars.slice(start, end);
      const afterChars = Array.from(replacement);
      let prefix = 0;
      while (
        prefix < Math.min(beforeChars.length, afterChars.length) &&
        beforeChars[prefix] === afterChars[prefix]
      ) {
        prefix += 1;
      }
      let beforeEnd = beforeChars.length;
      let afterEnd = afterChars.length;
      while (
        beforeEnd > prefix &&
        afterEnd > prefix &&
        beforeChars[beforeEnd - 1] === afterChars[afterEnd - 1]
      ) {
        beforeEnd -= 1;
        afterEnd -= 1;
      }
      const diffStart = start + prefix;
      const diffEnd = start + beforeEnd;
      const diffRepl = afterChars.slice(prefix, afterEnd).join("");

      let newStart = diffStart;
      if (diffStart === diffEnd || isLetter(chars[diffStart])) {
        while (newStart > 0 && isLetter(chars[newStart - 1])) {
          newStart -= 1;
        }
      }
      let newEnd = diffEnd;
      if (diffStart === diffEnd || isLetter(chars[diffEnd - 1])) {
        while (newEnd < chars.length && isLetter(chars[newEnd])) {
          newEnd += 1;
        }
      }
      if (newStart < newEnd) {
        const snappedOriginal = chars.slice(newStart, newEnd).join("");
        const snappedReplacement =
          chars.slice(newStart, diffStart).join("") +
          diffRepl +
          chars.slice(diffEnd, newEnd).join("");
        if (snappedOriginal !== snappedReplacement) {
          return {
            before: chars.slice(0, newStart).join(""),
            original: snappedOriginal,
            replacement: snappedReplacement,
            after: chars.slice(newEnd).join(""),
          };
        }
      }
    }
  }
  return {
    before: chars.slice(0, start).join(""),
    original: rawOriginal,
    replacement: replacement ?? rawOriginal,
    after: chars.slice(end).join(""),
  };
}

/**
 * Apply multiple text replacements on a single original string from right to left.
 */
export function applySuggestionsToText(
  originalText: string,
  replacements: Array<{
    start: number;
    end: number;
    original: string;
    replacement: string;
  }>,
): AppliedResult {
  const errors: string[] = [];
  let chars = Array.from(originalText);
  let appliedCount = 0;

  // Sort descending by start offset to prevent character drift
  const sorted = [...replacements].sort(
    (a, b) => b.start - a.start || b.end - a.end,
  );
  let minAppliedStart = Number.POSITIVE_INFINITY;

  for (const rep of sorted) {
    if (rep.start < 0 || rep.end > chars.length || rep.start >= rep.end) {
      errors.push(
        `Vị trí [${rep.start}, ${rep.end}] vượt ngoài độ dài chuỗi (${chars.length}).`,
      );
      continue;
    }

    if (rep.end > minAppliedStart) {
      errors.push(
        `Vị trí sửa bị chồng lấn tại [${rep.start}, ${rep.end}] ("${rep.original}").`,
      );
      continue;
    }

    const actualOriginal = chars.slice(rep.start, rep.end).join("");
    if (actualOriginal !== rep.original) {
      errors.push(
        `Nguyên văn không khớp tại [${rep.start}, ${rep.end}]: mong đợi "${rep.original}", thực tế "${actualOriginal}".`,
      );
      continue;
    }

    chars = [
      ...chars.slice(0, rep.start),
      ...rep.replacement,
      ...chars.slice(rep.end),
    ];
    minAppliedStart = rep.start;
    appliedCount++;
  }

  return {
    resultText: chars.join(""),
    appliedCount,
    errors,
  };
}

/**
 * Builds durable TextChange array from text units and user review decisions.
 */
export function buildTextChanges(
  units: TextUnit[],
  suggestions: Suggestion[],
  decisions: Map<string, SuggestionDecision>,
): {
  changes: TextChange[];
  totalApplied: number;
  errors: string[];
} {
  const unitMap = new Map(units.map((u) => [u.evidence_id, u]));
  const suggestionsByEvidence = new Map<
    string,
    Array<{
      start: number;
      end: number;
      original: string;
      replacement: string;
    }>
  >();

  let totalApplied = 0;
  const allErrors: string[] = [];

  // Group approved/custom suggestions by evidence_id (deduplicated by span key)
  const seenKeys = new Set<string>();
  for (const s of suggestions) {
    const key = `${s.evidence_id}:${s.start}:${s.end}`;
    if (seenKeys.has(key)) continue;
    seenKeys.add(key);
    const decision = decisions.get(key);

    if (!decision) continue;

    let targetReplacement: string | null = null;
    if (decision.status === "applied") {
      targetReplacement = s.replacement;
    } else if (decision.status === "custom") {
      targetReplacement = decision.customReplacement;
    }

    if (targetReplacement !== null) {
      const list = suggestionsByEvidence.get(s.evidence_id) || [];
      list.push({
        start: s.start,
        end: s.end,
        original: s.original,
        replacement: targetReplacement,
      });
      suggestionsByEvidence.set(s.evidence_id, list);
    }
  }

  const changes: TextChange[] = [];

  for (const [evidenceId, repList] of suggestionsByEvidence.entries()) {
    const unit = unitMap.get(evidenceId);
    if (!unit) {
      allErrors.push(`Không tìm thấy đơn vị văn bản [${evidenceId}].`);
      continue;
    }

    const { resultText, appliedCount, errors } = applySuggestionsToText(
      unit.text,
      repList,
    );

    totalApplied += appliedCount;
    allErrors.push(...errors);

    if (resultText !== unit.text) {
      changes.push({
        evidence_id: evidenceId,
        before: unit.text,
        after: resultText,
        spelling_edits: repList.map(({ start, end, replacement }) => ({
          start,
          end,
          replacement,
        })),
      });
    }
  }

  return {
    changes,
    totalApplied,
    errors: allErrors,
  };
}
