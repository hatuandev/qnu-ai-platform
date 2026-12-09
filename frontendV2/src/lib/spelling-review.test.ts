import assert from "node:assert/strict";
import test from "node:test";
import type { DetectionResponse } from "../api/ocr/requests.ts";
import {
  currentSpellingCheck,
  formatSpellingProgressCount,
  formatVisualProgressText,
  isRecentPassHandoff,
  spellingCoverage,
  spellingProgress,
  visualVerificationProgress,
} from "./spelling-review.ts";

function makeCheck(overrides: Partial<DetectionResponse>): DetectionResponse {
  return {
    id: "spl_1",
    status: "completed",
    version: 0,
    canonical_sha256: "sha_0",
    checked_evidence_ids: ["ev_1"],
    suggestions: [],
    withheld_suggestions: [],
    rejected_suggestions: [],
    ignored_suggestions: [],
    error_code: null,
    usage_id: null,
    created_at: "2026-11-29T10:00:00Z",
    scope: "full",
    pass_number: 2,
    total_passes: 2,
    reviewed_at: null,
    reviewed_version: null,
    ...overrides,
  };
}

test("currentSpellingCheck prefers newer re-run check over prior reviewed check", () => {
  const approvedOld = makeCheck({
    id: "spl_old",
    version: 0,
    reviewed_version: 1,
    reviewed_at: "2026-11-29T10:05:00Z",
  });
  const rerunV1 = makeCheck({
    id: "spl_new_v1",
    version: 1,
    status: "running",
    pass_number: 1,
    created_at: "2026-11-29T10:10:00Z",
  });

  // Before re-run, v1 resolves to carried-over approved check
  assert.equal(currentSpellingCheck([approvedOld], 1)?.id, "spl_old");
  // Once re-run starts on v1, v1 resolves to the new check
  assert.equal(
    currentSpellingCheck([approvedOld, rerunV1], 1)?.id,
    "spl_new_v1",
  );

  // Re-run on same version v0 (after 0-change approval) also wins by newer created_at
  const approvedZeroChange = makeCheck({
    id: "spl_zero",
    version: 0,
    reviewed_version: 0,
    reviewed_at: "2026-11-29T10:05:00Z",
  });
  const rerunV0Completed = makeCheck({
    id: "spl_new_v0",
    version: 0,
    status: "completed",
    pass_number: 1,
    created_at: "2026-11-29T10:12:00Z",
  });
  assert.equal(
    currentSpellingCheck([approvedZeroChange, rerunV0Completed], 0)?.id,
    "spl_new_v0",
  );
});

test("currentSpellingCheck prefers newer cancelled pass over older completed pass", () => {
  const pass1Completed = makeCheck({
    id: "spl_pass1",
    version: 0,
    status: "completed",
    pass_number: 1,
    created_at: "2026-12-01T03:00:00Z",
  });
  const pass2Cancelled = makeCheck({
    id: "spl_pass2",
    version: 0,
    status: "cancelled",
    pass_number: 2,
    created_at: "2026-12-01T03:02:00Z",
  });

  assert.equal(
    currentSpellingCheck([pass1Completed, pass2Cancelled], 0)?.id,
    "spl_pass2",
  );
});

test("spellingProgress computes continuous 0-100% progress across 2 passes", () => {
  const pass1Mid = spellingProgress({
    checked: 318,
    total: 600,
    status: "running",
    passNumber: 1,
    totalPasses: 2,
  });
  assert.equal(pass1Mid.overallChecked, 318);
  assert.equal(pass1Mid.overallTotal, 1200);
  assert.equal(pass1Mid.percent, 26);
  assert.equal(pass1Mid.awaitingNextPass, false);
  assert.equal(formatSpellingProgressCount(pass1Mid), "318/1.200 lượt đoạn");

  const pass1DoneHandoff = spellingProgress({
    checked: 600,
    total: 600,
    status: "completed",
    passNumber: 1,
    totalPasses: 2,
  });
  assert.equal(pass1DoneHandoff.overallChecked, 600);
  assert.equal(pass1DoneHandoff.overallTotal, 1200);
  assert.equal(pass1DoneHandoff.percent, 50);
  assert.equal(pass1DoneHandoff.complete, true);
  assert.equal(pass1DoneHandoff.awaitingNextPass, true);

  const pass2Start = spellingProgress({
    checked: 0,
    total: 600,
    status: "running",
    passNumber: 2,
    totalPasses: 2,
  });
  assert.equal(pass2Start.overallChecked, 600);
  assert.equal(pass2Start.overallTotal, 1200);
  assert.equal(pass2Start.percent, 50);
  assert.equal(pass2Start.awaitingNextPass, false);

  const pass2Mid = spellingProgress({
    checked: 318,
    total: 600,
    status: "running",
    passNumber: 2,
    totalPasses: 2,
  });
  assert.equal(pass2Mid.overallChecked, 918);
  assert.equal(pass2Mid.overallTotal, 1200);
  assert.equal(pass2Mid.percent, 76);
  assert.equal(formatSpellingProgressCount(pass2Mid), "918/1.200 lượt đoạn");

  const pass2Done = spellingProgress({
    checked: 600,
    total: 600,
    status: "completed",
    passNumber: 2,
    totalPasses: 2,
  });
  assert.equal(pass2Done.overallChecked, 1200);
  assert.equal(pass2Done.overallTotal, 1200);
  assert.equal(pass2Done.percent, 100);
  assert.equal(pass2Done.complete, true);
  assert.equal(pass2Done.awaitingNextPass, false);
});

test("spellingProgress keeps single-pass wording and skips handoff for reviewed/skipped checks", () => {
  const singlePass = spellingProgress({
    checked: 318,
    total: 600,
    status: "running",
    passNumber: 1,
    totalPasses: 1,
  });
  assert.equal(singlePass.percent, 53);
  assert.equal(singlePass.isMultiPass, false);
  assert.equal(formatSpellingProgressCount(singlePass), "318/600 đoạn");

  const reviewedPass1 = spellingCoverage(
    makeCheck({
      status: "completed",
      checked_evidence_ids: ["ev_1", "ev_2"],
      total_evidence_count: 2,
      pass_number: 1,
      total_passes: 2,
      reviewed_at: "2026-12-04T08:00:00Z",
    }),
  );
  assert.equal(reviewedPass1.awaitingNextPass, false);

  const skippedPass1 = spellingCoverage(
    makeCheck({
      status: "completed",
      checked_evidence_ids: ["ev_1"],
      total_evidence_count: 1,
      scope: "skipped",
      pass_number: 1,
      total_passes: 2,
    }),
  );
  assert.equal(skippedPass1.awaitingNextPass, false);
});

test("isRecentPassHandoff distinguishes live pass handoff from old records", () => {
  const now = Date.parse("2026-12-04T08:30:00Z");
  assert.equal(isRecentPassHandoff("2026-12-04T08:25:00Z", now), true);
  assert.equal(isRecentPassHandoff("2026-12-03T08:00:00Z", now), false);
  assert.equal(isRecentPassHandoff(null, now), false);
});

test("visualVerificationProgress tracks preparing, reading, and deciding phases", () => {
  const preparing = visualVerificationProgress({
    status: "running",
    stage: "preparing",
    selected: 8,
    crops_total: 8,
    done_count: 0,
  });
  assert.equal(preparing.isRunning, true);
  assert.equal(preparing.isPreparing, true);
  assert.equal(preparing.percent, 0);
  assert.equal(
    formatVisualProgressText(preparing),
    "Đã soát xong văn bản · Đang cắt ảnh gốc để đối chiếu",
  );

  const reading = visualVerificationProgress({
    status: "running",
    stage: "reading",
    selected: 8,
    crops_total: 8,
    done_count: 3,
    read_count: 3,
  });
  assert.equal(reading.percent, 37);
  assert.equal(
    formatVisualProgressText(reading),
    "Đã soát xong văn bản · Đang đối chiếu ảnh gốc · 37% (3/8 vùng ảnh)",
  );

  const deciding = visualVerificationProgress({
    status: "running",
    stage: "deciding",
    selected: 8,
    crops_total: 8,
    done_count: 8,
  });
  assert.equal(deciding.isDeciding, true);
  assert.equal(deciding.percent, 100);
  assert.equal(
    formatVisualProgressText(deciding),
    "Đã soát xong văn bản · Đang chốt kết quả đối chiếu ảnh gốc",
  );

  const idle = visualVerificationProgress({ status: "completed", selected: 8 });
  assert.equal(idle.isRunning, false);
});
