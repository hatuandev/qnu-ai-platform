import assert from "node:assert/strict";
import test from "node:test";
import type { Suggestion, TextUnit } from "../api/ocr/requests.ts";
import {
  applySuggestionsToText,
  buildTextChanges,
  isForeignCjkSuggestion,
  type SuggestionDecision,
  splitTextAtSuggestion,
} from "./spelling-replacement-helpers.ts";

test("applySuggestionsToText: single replacement applies accurately", () => {
  const original = "Học sinh được miễm học phí học kỳ 1.";
  const replacements = [
    {
      start: original.indexOf("miễm"),
      end: original.indexOf("miễm") + 4,
      original: "miễm",
      replacement: "miễn",
    },
  ];

  const result = applySuggestionsToText(original, replacements);
  assert.equal(result.resultText, "Học sinh được miễn học phí học kỳ 1.");
  assert.equal(result.appliedCount, 1);
  assert.equal(result.errors.length, 0);
});

test("applySuggestionsToText: multiple replacements on same string apply right-to-left without offset drift", () => {
  const original =
    "Trường Đai hoc Quy Nhơn tuyển sinh năm 2026 tai tinh Bình Định.";
  // Suggestion A: "Đai hoc" -> "Đại học" (index 7)
  // Suggestion B: "tai tinh" -> "tại tỉnh" (index 43)
  const repA = {
    start: original.indexOf("Đai hoc"),
    end: original.indexOf("Đai hoc") + "Đai hoc".length,
    original: "Đai hoc",
    replacement: "Đại học",
  };
  const repB = {
    start: original.indexOf("tai tinh"),
    end: original.indexOf("tai tinh") + "tai tinh".length,
    original: "tai tinh",
    replacement: "tại tỉnh",
  };

  // Provide them in ascending or mixed order; algorithm MUST sort descending
  const result = applySuggestionsToText(original, [repA, repB]);
  assert.equal(
    result.resultText,
    "Trường Đại học Quy Nhơn tuyển sinh năm 2026 tại tỉnh Bình Định.",
  );
  assert.equal(result.appliedCount, 2);
  assert.equal(result.errors.length, 0);
});

test("applySuggestionsToText: detects mismatch if original snippet was changed", () => {
  const original = "Văn bản mẫu đã được chuẩn hóa.";
  const invalidRep = {
    start: 0,
    end: 7,
    original: "Tài liệu", // does not match "Văn bản"
    replacement: "Hồ sơ",
  };

  const result = applySuggestionsToText(original, [invalidRep]);
  assert.equal(result.resultText, original); // unchanged
  assert.equal(result.appliedCount, 0);
  assert.equal(result.errors.length, 1);
});

test("spelling offsets count Unicode code points like the backend", () => {
  const result = applySuggestionsToText("📌 bạ", [
    { start: 2, end: 4, original: "bạ", replacement: "bạn" },
  ]);
  assert.equal(result.resultText, "📌 bạn");
  assert.equal(result.appliedCount, 1);
  assert.deepEqual(result.errors, []);
});

test("buildTextChanges: converts user decisions into durable TextChange array", () => {
  const units: TextUnit[] = [
    {
      evidence_id: "ev_1",
      page: 1,
      kind: "text",
      text: "Đai hoc Quy Nhon là cơ sở công lập.",
      original_text: "Đai hoc Quy Nhon là cơ sở công lập.",
      bbox: {},
    },
    {
      evidence_id: "ev_2",
      page: 1,
      kind: "text",
      text: "Học phí theo quy định 2026.",
      original_text: "Học phí theo quy định 2026.",
      bbox: {},
    },
  ];

  const suggestions: Suggestion[] = [
    {
      evidence_id: "ev_1",
      start: 0,
      end: 7,
      original: "Đai hoc",
      replacement: "Đại học",
      reason: "Thiếu dấu thanh.",
    },
    {
      evidence_id: "ev_1",
      start: 8,
      end: 16,
      original: "Quy Nhon",
      replacement: "Quy Nhơn",
      reason: "Thiếu dấu thanh.",
    },
    {
      evidence_id: "ev_2",
      start: 0,
      end: 7,
      original: "Học phí",
      replacement: "Học phi",
      reason: "Sai từ điển.",
    },
  ];

  const decisions = new Map<string, SuggestionDecision>([
    ["ev_1:0:7", { status: "applied" }],
    ["ev_1:8:16", { status: "applied" }],
    ["ev_2:0:7", { status: "ignored" }], // ignored!
  ]);

  const { changes, totalApplied, errors } = buildTextChanges(
    units,
    suggestions,
    decisions,
  );

  assert.equal(totalApplied, 2);
  assert.equal(errors.length, 0);
  assert.equal(changes.length, 1); // only ev_1 changed
  assert.equal(changes[0].evidence_id, "ev_1");
  assert.equal(changes[0].before, "Đai hoc Quy Nhon là cơ sở công lập.");
  assert.equal(changes[0].after, "Đại học Quy Nhơn là cơ sở công lập.");
  assert.deepEqual(changes[0].spelling_edits, [
    { start: 0, end: 7, replacement: "Đại học" },
    { start: 8, end: 16, replacement: "Quy Nhơn" },
  ]);
});

test("buildTextChanges: applies custom manual edits and deduplicates repeated spans", () => {
  const units: TextUnit[] = [
    {
      evidence_id: "ev_w1",
      page: 1,
      kind: "text",
      text: "- Lưru : VT, HCTH.",
      original_text: "- Lưru : VT, HCTH.",
      bbox: {},
    },
  ];
  const suggestion: Suggestion = {
    evidence_id: "ev_w1",
    start: 2,
    end: 6,
    original: "Lưru",
    replacement: "Lưu",
    reason: "Lỗi OCR.",
    review_reason: "source_image_required",
  };
  const decisions = new Map<string, SuggestionDecision>([
    ["ev_w1:2:6", { status: "custom", customReplacement: "Lưu" }],
  ]);

  const { changes, totalApplied, errors } = buildTextChanges(
    units,
    [suggestion, { ...suggestion }],
    decisions,
  );

  assert.equal(totalApplied, 1);
  assert.deepEqual(errors, []);
  assert.equal(changes.length, 1);
  assert.equal(changes[0].after, "- Lưu : VT, HCTH.");
  assert.deepEqual(changes[0].spelling_edits, [
    { start: 2, end: 6, replacement: "Lưu" },
  ]);
});

test("applySuggestionsToText flags overlapping spans explicitly", () => {
  const result = applySuggestionsToText("Đoạn này bồi Luật.", [
    { start: 9, end: 12, original: "bồi", replacement: "bởi" },
    { start: 9, end: 17, original: "bồi Luật", replacement: "bởi Luật" },
  ]);

  assert.equal(result.errors.length, 1);
  assert.match(result.errors[0], /chồng lấn/);
});

test("splitTextAtSuggestion snaps legacy mid-word spans to clean whole words for display", () => {
  const text =
    "* Kinh phí thanh toán chế độ TTSP 1 từ nguồn ngân sách đào tạo hệ cử nhân su phạm chính quy.";
  const start = text.indexOf("su ph");
  const split = splitTextAtSuggestion(text, start, start + 5, "sư ph");
  assert.equal(split.original, "su");
  assert.equal(split.replacement, "sư");
  assert.equal(split.after, " phạm chính quy.");
  assert.equal(
    split.before + split.replacement + split.after,
    "* Kinh phí thanh toán chế độ TTSP 1 từ nguồn ngân sách đào tạo hệ cử nhân sư phạm chính quy.",
  );

  // Single mid-word letter like 'Ể' -> 'Ế' inside 'PHIỂU' expands to whole word
  const text2 = "PHIỂU TIÊU CHÍ ĐÁNH GIÁ";
  const split2 = splitTextAtSuggestion(text2, 3, 4, "Ế");
  assert.equal(split2.original, "PHIỂU");
  assert.equal(split2.replacement, "PHIẾU");
  assert.equal(split2.before, "");
  assert.equal(split2.after, " TIÊU CHÍ ĐÁNH GIÁ");
});

test("buildTextChanges supports deleting an OCR garbage block via empty customReplacement", () => {
  const units: TextUnit[] = [
    {
      evidence_id: "ev_p015_b010",
      kind: "paragraph",
      page: 15,
      text: "虎",
      original_text: "虎",
      bbox: {},
    },
  ];
  const suggestion: Suggestion = {
    evidence_id: "ev_p015_b010",
    start: 0,
    end: 1,
    original: "虎",
    replacement: "đ",
    reason: "Lỗi ký tự OCR (chữ Hán)",
    review_reason: "source_image_required",
  };
  const decisions = new Map<string, SuggestionDecision>([
    ["ev_p015_b010:0:1", { status: "custom", customReplacement: "" }],
  ]);

  const { changes, totalApplied, errors } = buildTextChanges(
    units,
    [suggestion],
    decisions,
  );

  assert.equal(totalApplied, 1);
  assert.deepEqual(errors, []);
  assert.equal(changes.length, 1);
  assert.equal(changes[0].before, "虎");
  assert.equal(changes[0].after, "");
  assert.deepEqual(changes[0].spelling_edits, [
    { start: 0, end: 1, replacement: "" },
  ]);
});

test("isForeignCjkSuggestion detects stray CJK chars and buildTextChanges applies VLM empty deletion", () => {
  assert.equal(isForeignCjkSuggestion({ original: "少" }), true);
  assert.equal(isForeignCjkSuggestion({ original: "也" }), true);
  assert.equal(isForeignCjkSuggestion({ original: "bồi" }), false);

  const units: TextUnit[] = [
    {
      evidence_id: "ev_p029_b006",
      kind: "paragraph",
      page: 29,
      text: "也",
      original_text: "也",
      bbox: {},
    },
  ];
  const vlmDeleteSuggestion: Suggestion = {
    evidence_id: "ev_p029_b006",
    start: 0,
    end: 1,
    original: "也",
    replacement: "",
    reason:
      "Đối chiếu ảnh gốc xác nhận là ký tự rác/nét nhiễu; đề xuất xóa bỏ.",
    review_reason: null,
  };
  const decisions = new Map<string, SuggestionDecision>([
    ["ev_p029_b006:0:1", { status: "applied" }],
  ]);
  const { changes, totalApplied, errors } = buildTextChanges(
    units,
    [vlmDeleteSuggestion],
    decisions,
  );
  assert.equal(totalApplied, 1);
  assert.deepEqual(errors, []);
  assert.equal(changes.length, 1);
  assert.equal(changes[0].before, "也");
  assert.equal(changes[0].after, "");
  assert.deepEqual(changes[0].spelling_edits, [
    { start: 0, end: 1, replacement: "" },
  ]);
});
