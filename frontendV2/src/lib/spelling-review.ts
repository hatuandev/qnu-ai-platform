import type { SourceSummaryResponse } from "@/api/knowledge/types";
import type {
  DetectionResponse,
  VisualVerificationSummary,
} from "@/api/ocr/requests";

const USABLE_RUN_STATUSES = new Set(["completed", "completed_with_warnings"]);

export function spellingScope(
  summary: SourceSummaryResponse | undefined,
  preferredRunId?: string | null,
) {
  const runs = summary?.processing_runs ?? [];
  const runId =
    preferredRunId ??
    summary?.active_run_id ??
    summary?.derivations[0]?.ocr_run_id;
  const run = runId
    ? runs.find((item) => item.id === runId)
    : runs.find((item) => USABLE_RUN_STATUSES.has(item.status));
  if (!run || !USABLE_RUN_STATUSES.has(run.status)) return null;
  return {
    runId: run.id,
    revisionId: run.revision_id,
    textVersion: run.latest_text_version?.version ?? 0,
  };
}

export function currentSpellingCheck(
  checks: DetectionResponse[] | undefined,
  version: number | undefined,
) {
  if (!checks || version === undefined) return undefined;
  const relevant = checks.filter(
    (check) =>
      check.scope !== "skipped" &&
      (check.version === version || check.reviewed_version === version),
  );
  const fullChecks = relevant.filter((check) => check.scope !== "selected");
  const candidates = fullChecks.length ? fullChecks : relevant;
  const currentVersionChecks = candidates.filter(
    (check) => check.version === version,
  );
  const pool = [
    ...(currentVersionChecks.length ? currentVersionChecks : candidates),
  ].sort((a, b) => {
    const timeDiff =
      new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
    if (timeDiff !== 0) return timeDiff;
    return (b.pass_number ?? 1) - (a.pass_number ?? 1);
  });
  return pool.find((check) => check.status === "running") ?? pool[0];
}

export function formatSpellingMoment(value: string) {
  const moment = new Date(value);
  if (Number.isNaN(moment.getTime())) return "";
  return moment.toLocaleString("vi-VN", {
    hour: "2-digit",
    minute: "2-digit",
    day: "2-digit",
    month: "2-digit",
  });
}

export interface SpellingProgressInput {
  checked: number;
  total: number | null | undefined;
  status: string;
  passNumber?: number | null;
  totalPasses?: number | null;
  scope?: "full" | "selected" | "skipped";
  reviewedAt?: string | null;
}

export interface SpellingProgress {
  checked: number;
  total: number | null;
  complete: boolean;
  overallChecked: number;
  overallTotal: number | null;
  percent: number | null;
  passNumber: number;
  totalPasses: number;
  isMultiPass: boolean;
  awaitingNextPass: boolean;
}

const RECENT_PASS_HANDOFF_WINDOW_MS = 30 * 60_000;

export function spellingProgress(
  input: SpellingProgressInput,
): SpellingProgress {
  const totalPasses = Math.max(1, Math.floor(input.totalPasses ?? 1));
  const passNumber = Math.min(
    totalPasses,
    Math.max(1, Math.floor(input.passNumber ?? 1)),
  );
  const isMultiPass = totalPasses > 1;
  const total =
    typeof input.total === "number" && input.total >= 0 ? input.total : null;
  const checked = Math.max(
    0,
    total !== null ? Math.min(input.checked, total) : input.checked,
  );
  const overallChecked =
    total !== null ? (passNumber - 1) * total + checked : checked;
  const overallTotal = total !== null ? totalPasses * total : null;
  const complete =
    input.status === "completed" && total !== null && checked === total;
  const awaitingNextPass =
    complete &&
    isMultiPass &&
    passNumber < totalPasses &&
    input.scope !== "skipped" &&
    input.reviewedAt == null &&
    total !== null &&
    total > 0;

  return {
    checked,
    total,
    complete,
    overallChecked,
    overallTotal,
    percent: spellingPercent(overallChecked, overallTotal),
    passNumber,
    totalPasses,
    isMultiPass,
    awaitingNextPass,
  };
}

export function isRecentPassHandoff(
  createdAt: string | null | undefined,
  nowMs = Date.now(),
): boolean {
  if (!createdAt) return false;
  const createdMs = Date.parse(createdAt);
  if (Number.isNaN(createdMs)) return false;
  return (
    nowMs - createdMs >= 0 && nowMs - createdMs <= RECENT_PASS_HANDOFF_WINDOW_MS
  );
}

export function formatSpellingProgressCount(
  progress: Pick<
    SpellingProgress,
    "checked" | "overallChecked" | "overallTotal" | "isMultiPass"
  >,
): string {
  if (progress.overallTotal === null) {
    return `${progress.checked.toLocaleString("vi-VN")} đoạn đã soát`;
  }
  const done = progress.overallChecked.toLocaleString("vi-VN");
  const total = progress.overallTotal.toLocaleString("vi-VN");
  return progress.isMultiPass
    ? `${done}/${total} lượt đoạn`
    : `${done}/${total} đoạn`;
}

export function spellingCoverage(check: DetectionResponse): SpellingProgress {
  return spellingProgress({
    checked: new Set(check.checked_evidence_ids).size,
    total: check.total_evidence_count ?? null,
    status: check.status,
    passNumber: check.pass_number,
    totalPasses: check.total_passes,
    scope: check.scope,
    reviewedAt: check.reviewed_at,
  });
}

export function spellingPercent(checked: number, total: number | null) {
  if (!total || total <= 0) return null;
  return Math.min(100, Math.floor((checked / total) * 100));
}

export interface VisualProgress {
  isRunning: boolean;
  isPreparing: boolean;
  isDeciding: boolean;
  done: number;
  total: number | null;
  percent: number | null;
  modelName: string | null;
}

export function visualVerificationProgress(
  vision: VisualVerificationSummary | null | undefined,
): VisualProgress {
  const isRunning = vision?.status === "running";
  const isPreparing = isRunning && vision?.stage === "preparing";
  const isDeciding = isRunning && vision?.stage === "deciding";
  const total =
    typeof vision?.crops_total === "number" && vision.crops_total >= 0
      ? vision.crops_total
      : typeof vision?.selected === "number" && vision.selected >= 0
        ? vision.selected
        : null;
  const rawDone =
    typeof vision?.done_count === "number"
      ? vision.done_count
      : (vision?.read_count ?? 0) + (vision?.skipped_count ?? 0);
  const done = Math.max(0, total !== null ? Math.min(rawDone, total) : rawDone);
  const percent = isDeciding
    ? 100
    : total !== null && total > 0
      ? Math.min(100, Math.floor((done / total) * 100))
      : null;

  return {
    isRunning,
    isPreparing,
    isDeciding,
    done,
    total,
    percent,
    modelName: vision?.model_name ?? null,
  };
}

export function formatVisualProgressText(progress: VisualProgress): string {
  if (progress.isDeciding) {
    return "Đã soát xong văn bản · Đang chốt kết quả đối chiếu ảnh gốc";
  }
  if (progress.isPreparing) {
    return "Đã soát xong văn bản · Đang cắt ảnh gốc để đối chiếu";
  }
  if (progress.percent !== null && progress.total !== null) {
    return `Đã soát xong văn bản · Đang đối chiếu ảnh gốc · ${progress.percent}% (${progress.done}/${progress.total} vùng ảnh)`;
  }
  return "Đã soát xong văn bản · Đang đối chiếu ảnh gốc";
}
