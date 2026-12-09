import assert from "node:assert/strict";
import test from "node:test";
import type { Suggestion, TextUnit } from "../api/ocr/requests.ts";
import {
  findReplaceMatches,
  isNumericOnlyQuery,
} from "./spelling-find-replace.ts";
import {
  buildTextChanges,
  type SuggestionDecision,
} from "./spelling-replacement-helpers.ts";

test("findReplaceMatches: finds all whole-word matches, links flagged suggestions, and builds clean TextChanges", () => {
  const units: TextUnit[] = [
    {
      evidence_id: "ev_92",
      page: 116,
      kind: "table_cell",
      text: "Khởi nghiệp, urom tạo khởi nghiệp và thương mại hóa.",
      original_text: "Khởi nghiệp, urom tạo khởi nghiệp và thương mại hóa.",
      bbox: {},
      row: 3,
      column: 1,
    },
    {
      evidence_id: "ev_93",
      page: 116,
      kind: "table_cell",
      text: "urom tạo, hoạt động urom tạo, khởi nghiệp/urom tạo, cơ chế urom tạo và durom.",
      original_text:
        "urom tạo, hoạt động urom tạo, khởi nghiệp/urom tạo, cơ chế urom tạo và durom.",
      bbox: {},
      row: 3,
      column: 2,
    },
  ];

  const flaggedStart = Array.from(units[0].text).join("").indexOf("urom");
  const suggestions: Suggestion[] = [
    {
      evidence_id: "ev_92",
      start: flaggedStart,
      end: flaggedStart + 4,
      original: "urom",
      replacement: "ươm",
      reason: "OCR lỗi mặt chữ",
    },
  ];

  const { matches, totalFound } = findReplaceMatches({
    units,
    findText: "urom",
    wholeWord: true,
    matchCase: false,
    suggestions,
    decisions: new Map(),
    existingExtraEdits: new Map(),
  });

  // 1 in ev_92 + 4 in ev_93 ("durom" excluded by wholeWord=true)
  assert.equal(totalFound, 5);
  assert.equal(matches.length, 5);
  assert.equal(
    matches[0].linkedSuggestionKey,
    `ev_92:${flaggedStart}:${flaggedStart + 4}`,
  );
  assert.equal(
    matches.slice(1).every((m) => m.linkedSuggestionKey === null),
    true,
  );

  const mergedSuggestions: Suggestion[] = [
    ...suggestions,
    ...matches
      .filter((m) => !m.linkedSuggestionKey)
      .map((m) => ({
        evidence_id: m.evidence_id,
        start: m.start,
        end: m.end,
        original: m.original,
        replacement: "ươm",
        reason: "Tìm & thay thế",
      })),
  ];
  const decisions = new Map<string, SuggestionDecision>();
  for (const m of matches) {
    decisions.set(m.id, { status: "custom", customReplacement: "ươm" });
  }

  const { changes, totalApplied, errors } = buildTextChanges(
    units,
    mergedSuggestions,
    decisions,
  );
  assert.deepEqual(errors, []);
  assert.equal(totalApplied, 5);
  assert.equal(changes.length, 2);
  assert.equal(
    changes.find((c) => c.evidence_id === "ev_92")?.after,
    "Khởi nghiệp, ươm tạo khởi nghiệp và thương mại hóa.",
  );
  assert.equal(
    changes.find((c) => c.evidence_id === "ev_93")?.after,
    "ươm tạo, hoạt động ươm tạo, khởi nghiệp/ươm tạo, cơ chế ươm tạo và durom.",
  );
});

test("isNumericOnlyQuery: flags numeric strings and allows word queries", () => {
  assert.equal(isNumericOnlyQuery("2025"), true);
  assert.equal(isNumericOnlyQuery("83.074.000"), true);
  assert.equal(isNumericOnlyQuery("urom"), false);
});
