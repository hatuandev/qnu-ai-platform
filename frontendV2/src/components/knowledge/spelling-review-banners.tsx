import { Link } from "@tanstack/react-router";
import {
  CheckCircle2,
  Eye,
  Loader2,
  RotateCcw,
  ShieldAlert,
} from "lucide-react";
import type { DetectionResponse, ImageOcrFailure } from "@/api/ocr/requests";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import {
  formatSpellingProgressCount,
  formatVisualProgressText,
  type SpellingProgress,
  visualVerificationProgress,
} from "@/lib/spelling-review";

interface SpellingReviewBannersProps {
  imageFailures: ImageOcrFailure[];
  failedPages: number[];
  imageOcrAcknowledged: boolean;
  canAcknowledgeWarnings: boolean;
  onOpenAckDialog: () => void;
  latestCheck: DetectionResponse | null;
  coverage: SpellingProgress | null;
  percent: number | null;
  isTransitioningNextPass?: boolean;
  onResumeMissing?: () => void;
  isResumeDisabled?: boolean;
}

const RATE_LIMIT_REASONS = new Set([
  "ocr_provider_rate_limited",
  "provider_keys_unavailable",
  "quota_exceeded",
]);

const TIMEOUT_REASONS = new Set(["TimeoutError", "ocr_provider_timeout"]);

export function SpellingReviewBanners({
  imageFailures,
  failedPages,
  imageOcrAcknowledged,
  canAcknowledgeWarnings,
  onOpenAckDialog,
  latestCheck,
  coverage,
  percent,
  isTransitioningNextPass = false,
  onResumeMissing,
  isResumeDisabled = false,
}: SpellingReviewBannersProps) {
  const vision = latestCheck?.visual_verification;
  const visionProgress = visualVerificationProgress(vision);
  const isVisionRateLimited =
    vision?.status === "deferred" &&
    Boolean(vision.reason && RATE_LIMIT_REASONS.has(vision.reason));
  const isVisionTimeout =
    vision?.status === "deferred" &&
    Boolean(vision.reason && TIMEOUT_REASONS.has(vision.reason));
  const isVisionFiltered =
    vision?.status === "deferred" && !isVisionRateLimited && !isVisionTimeout;
  const showVisionSummary =
    vision?.status === "completed" &&
    ((vision.fallback_trace?.length ?? 0) > 0 ||
      (vision.skipped_count ?? 0) > 0);

  return (
    <>
      {imageFailures.length > 0 && (
        <Alert variant="warning">
          <ShieldAlert />
          <AlertTitle className="text-sm">
            Một số ảnh trong tệp chưa đọc được
          </AlertTitle>
          <AlertDescription className="space-y-2 text-xs text-foreground/80">
            <p>
              {failedPages.length > 0
                ? `Ảnh trên trang ${failedPages.join(", ")} chưa đọc được. `
                : "Một số ảnh chưa đọc được. "}
              Phần văn bản còn lại vẫn được giữ để rà soát; nội dung trong ảnh
              lỗi không được dùng làm bằng chứng trả lời.
            </p>
            {imageOcrAcknowledged ? (
              <p className="flex items-center gap-1.5 font-medium text-success">
                <CheckCircle2 className="size-3.5" />
                Quản trị viên đã xác nhận cảnh báo này.
              </p>
            ) : canAcknowledgeWarnings ? (
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  size="sm"
                  variant="outline"
                  className="h-7 gap-1.5 text-xs"
                  onClick={onOpenAckDialog}
                >
                  <ShieldAlert className="size-3.5" />
                  <span>Xác nhận cảnh báo</span>
                </Button>
                <span className="text-xs text-muted-foreground">
                  Cần thiết để mở khóa xuất bản khi chấp nhận thiếu nội dung
                  ảnh.
                </span>
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">
                Quản trị viên của đơn vị cần xác nhận trước khi xuất bản, hoặc
                đọc lại tệp để bổ sung nội dung ảnh.
              </p>
            )}
          </AlertDescription>
        </Alert>
      )}

      {coverage &&
        (!coverage.complete || isTransitioningNextPass) &&
        (() => {
          const isRunning =
            latestCheck?.status === "running" || isTransitioningNextPass;
          const missingCount =
            coverage.total !== null
              ? Math.max(0, coverage.total - coverage.checked)
              : null;
          const statusLabel = isRunning
            ? "Đang soát chính tả"
            : latestCheck?.status === "cancelled"
              ? "Đã dừng soát chính tả"
              : latestCheck?.status === "failed"
                ? "Soát chính tả gặp lỗi"
                : latestCheck?.status === "uncertain"
                  ? "Soát chính tả bị gián đoạn"
                  : missingCount && missingCount > 0
                    ? `Lượt soát đã kết thúc nhưng còn thiếu ${missingCount} đoạn`
                    : "Lượt soát đã kết thúc nhưng chưa đủ toàn bộ đoạn";
          const isVisionStage = isRunning && visionProgress.isRunning;
          const barPercent = isVisionStage
            ? (visionProgress.percent ?? 0)
            : percent;
          const progressText = formatSpellingProgressCount(coverage);
          return (
            <div
              className={
                isRunning
                  ? "space-y-2 rounded-xl border border-border/70 bg-card px-4 py-3 shadow-2xs"
                  : "flex flex-col gap-2.5 rounded-xl border border-warning/40 bg-warning/5 px-4 py-3 shadow-2xs sm:flex-row sm:items-center sm:justify-between"
              }
              role="status"
            >
              <div className="min-w-0 flex-1 space-y-2">
                <p
                  className={
                    isRunning
                      ? "text-xs text-muted-foreground"
                      : "text-xs font-medium text-foreground"
                  }
                >
                  {isVisionStage ? (
                    `${formatVisualProgressText(visionProgress)}.`
                  ) : (
                    <>
                      {statusLabel}
                      {percent !== null
                        ? ` · ${percent}% (${progressText})`
                        : ` · ${progressText}`}
                      .
                    </>
                  )}
                </p>
                {barPercent !== null && (
                  <Progress
                    value={barPercent}
                    className={
                      isRunning
                        ? "h-1.5 max-w-md"
                        : "h-1.5 max-w-md bg-warning/20 [&>[data-slot=progress-indicator]]:bg-warning"
                    }
                    aria-label={
                      isVisionStage
                        ? `Tiến độ đối chiếu ảnh gốc ${barPercent}%`
                        : `Tiến độ soát chính tả ${barPercent}%`
                    }
                  />
                )}
              </div>
              {!isRunning && onResumeMissing && (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={onResumeMissing}
                  disabled={isResumeDisabled}
                  className="h-8 shrink-0 gap-1.5 self-start text-xs sm:self-center"
                >
                  {isResumeDisabled ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <RotateCcw className="size-3.5" />
                  )}
                  <span>
                    {isResumeDisabled
                      ? "Đang chờ soát tiếp..."
                      : "Soát tiếp phần thiếu"}
                  </span>
                </Button>
              )}
            </div>
          );
        })()}

      {isVisionRateLimited && (
        <Alert variant="warning">
          <ShieldAlert />
          <AlertTitle className="text-sm">
            Đã dừng đối chiếu ảnh Vision do hết token hoặc giới hạn lượt gọi
          </AlertTitle>
          <AlertDescription className="text-xs text-foreground/80">
            {vision?.read_count
              ? `Đã đọc được ${vision.read_count}/${vision.selected ?? vision.read_count} vùng ảnh trước khi model hết hạn mức; `
              : "Model Vision đang hết lượt miễn phí hoặc quá hạn mức; "}
            các vị trí còn lại được giữ an toàn ở thẻ <strong>Cần dò</strong> để
            đối chiếu bản gốc thủ công. Bạn có thể thêm API Key hoặc cấu hình
            model dự phòng trong{" "}
            <Link
              to="/settings"
              className="font-medium underline underline-offset-2"
            >
              Cài đặt → Soát chính tả
            </Link>
            .
          </AlertDescription>
        </Alert>
      )}

      {isVisionTimeout && (
        <Alert variant="warning">
          <Eye />
          <AlertTitle className="text-sm">
            Đối chiếu ảnh gốc tạm dừng do quá thời gian chờ
          </AlertTitle>
          <AlertDescription className="text-xs text-foreground/80">
            {vision?.read_count && vision.read_count > 0
              ? `Đã đọc xong ${vision.read_count}/${vision.crops_total ?? vision.selected ?? vision.read_count} vùng ảnh và giữ lại kết quả đã đối chiếu; `
              : "Model Vision phản hồi quá thời gian chờ; "}
            các vị trí còn lại được giữ an toàn ở thẻ <strong>Cần dò</strong> để
            đối chiếu bản gốc thủ công.
          </AlertDescription>
        </Alert>
      )}

      {isVisionFiltered && (
        <Alert>
          <Eye />
          <AlertTitle className="text-sm">
            Một số vùng ảnh gốc chưa đối chiếu được tự động
          </AlertTitle>
          <AlertDescription className="text-xs text-muted-foreground">
            Bộ lọc phản hồi của model Vision tạm từ chối đọc trích đoạn này; các
            vị trí liên quan vẫn được giữ ở thẻ <strong>Cần dò</strong> để đối
            chiếu bản gốc.
          </AlertDescription>
        </Alert>
      )}

      {showVisionSummary && (
        <div className="flex items-center gap-2 rounded-lg border border-border/60 bg-muted/35 px-3 py-2 text-xs text-muted-foreground">
          <Eye className="size-3.5 shrink-0 text-primary" />
          <span>
            Đối chiếu Vision hoàn tất {vision?.read_count ?? 0}/
            {vision?.selected ?? 0} vùng
            {(vision?.fallback_trace?.length ?? 0) > 0
              ? " (đã tự chuyển sang model dự phòng)"
              : ""}
            {(vision?.skipped_count ?? 0) > 0
              ? `; ${vision?.skipped_count} vùng còn lại giữ ở Cần dò do bộ lọc nội dung`
              : ""}
            .
          </span>
        </div>
      )}
    </>
  );
}
