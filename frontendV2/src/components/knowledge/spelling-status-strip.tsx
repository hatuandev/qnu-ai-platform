import { useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  AlertTriangle,
  BadgeCheck,
  CheckCircle2,
  Loader2,
  RotateCcw,
  Sparkles,
  Square,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { knowledgeKeys } from "@/api/knowledge/queries";
import {
  ocrReviewKeys,
  useCancelTextReviewMutation,
  useRerunTextReviewMutation,
  useSpellingStatusQuery,
} from "@/api/ocr/queries";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import {
  formatSpellingMoment,
  formatSpellingProgressCount,
  spellingProgress,
  visualVerificationProgress,
} from "@/lib/spelling-review";

interface SpellingStatusStripProps {
  workspaceId?: string | null;
  collectionId: string;
  sourceId: string;
  revisionId: string;
  runId: string;
  textVersion: number;
  isPreparing?: boolean;
}

export function SpellingStatusStrip({
  workspaceId,
  collectionId,
  sourceId,
  revisionId,
  runId,
  textVersion,
  isPreparing = false,
}: SpellingStatusStripProps) {
  const queryClient = useQueryClient();
  const [awaitingStart, setAwaitingStart] = useState(false);
  const [handoffTimedOutKey, setHandoffTimedOutKey] = useState<string | null>(
    null,
  );
  const [keepPollingNextPass, setKeepPollingNextPass] = useState(false);
  const awaitingSinceRef = useRef<number | null>(null);
  const wasNonCompletedBeforeRef = useRef(false);
  const { data, dataUpdatedAt, isLoading, isError, refetch } =
    useSpellingStatusQuery(
      workspaceId,
      collectionId,
      sourceId,
      revisionId,
      runId,
      textVersion,
      isPreparing,
      awaitingStart || keepPollingNextPass,
    );
  const cancelMutation = useCancelTextReviewMutation(
    workspaceId,
    collectionId,
    sourceId,
    revisionId,
    runId,
  );
  const rerunMutation = useRerunTextReviewMutation(
    workspaceId,
    collectionId,
    sourceId,
    revisionId,
    runId,
  );
  const check = data?.check;
  const isSkipped = check?.scope === "skipped";
  const isSelected = check?.scope === "selected";
  const wasPreparing = useRef(isPreparing);
  useEffect(() => {
    if (wasPreparing.current && !isPreparing && !check && !isLoading) {
      void refetch();
    }
    wasPreparing.current = isPreparing;
  }, [check, isLoading, isPreparing, refetch]);

  // Clear optimistic "starting" window once ARQ creates the running check (or completes quickly)
  useEffect(() => {
    if (!awaitingStart) return;
    if (data?.running || check?.status === "running") {
      setAwaitingStart(false);
      awaitingSinceRef.current = null;
      wasNonCompletedBeforeRef.current = false;
      return;
    }
    if (
      wasNonCompletedBeforeRef.current &&
      check?.status === "completed" &&
      awaitingSinceRef.current !== null &&
      dataUpdatedAt > awaitingSinceRef.current
    ) {
      setAwaitingStart(false);
      awaitingSinceRef.current = null;
      wasNonCompletedBeforeRef.current = false;
      void queryClient.invalidateQueries({ queryKey: knowledgeKeys.all });
      void queryClient.invalidateQueries({ queryKey: ocrReviewKeys.all });
    }
  }, [awaitingStart, check?.status, data?.running, dataUpdatedAt, queryClient]);

  // Safety timeout so awaitingStart never polls forever if worker is offline or fast-finished
  useEffect(() => {
    if (!awaitingStart) return;
    const timer = window.setTimeout(() => {
      setAwaitingStart(false);
      awaitingSinceRef.current = null;
      wasNonCompletedBeforeRef.current = false;
      void refetch();
      void queryClient.invalidateQueries({ queryKey: knowledgeKeys.all });
      void queryClient.invalidateQueries({ queryKey: ocrReviewKeys.all });
    }, 15_000);
    return () => window.clearTimeout(timer);
  }, [awaitingStart, queryClient, refetch]);

  const wasRunningRef = useRef(false);
  const progress = check
    ? spellingProgress({
        checked: check.checked_count,
        total: check.total_evidence_count,
        status: check.status,
        passNumber: check.pass_number ?? data?.pass_number,
        totalPasses: check.total_passes ?? data?.total_passes,
        scope: check.scope,
        reviewedAt: check.reviewed_at,
      })
    : null;
  const handoffKey = progress?.awaitingNextPass
    ? `${progress.passNumber}:${progress.totalPasses}:${progress.checked}`
    : null;
  const isTransitioningNextPass = Boolean(
    handoffKey &&
      handoffKey !== handoffTimedOutKey &&
      (wasRunningRef.current || awaitingStart || keepPollingNextPass),
  );

  useEffect(() => {
    setKeepPollingNextPass(isTransitioningNextPass);
    if (!isTransitioningNextPass || !handoffKey) return;
    const timer = window.setTimeout(() => {
      setHandoffTimedOutKey(handoffKey);
      setKeepPollingNextPass(false);
      void refetch();
      void queryClient.invalidateQueries({ queryKey: knowledgeKeys.all });
      void queryClient.invalidateQueries({ queryKey: ocrReviewKeys.all });
    }, 15_000);
    return () => window.clearTimeout(timer);
  }, [handoffKey, isTransitioningNextPass, queryClient, refetch]);

  useEffect(() => {
    const nowRunning = Boolean(
      data?.running || check?.status === "running" || isTransitioningNextPass,
    );
    if (wasRunningRef.current && !nowRunning) {
      void queryClient.invalidateQueries({ queryKey: knowledgeKeys.all });
      void queryClient.invalidateQueries({ queryKey: ocrReviewKeys.all });
    }
    wasRunningRef.current = nowRunning;
  }, [check?.status, data?.running, isTransitioningNextPass, queryClient]);

  const percent = progress?.percent ?? null;
  const pending = check?.pending_count ?? 0;
  const ignored = check?.ignored_count ?? 0;
  const complete =
    !isSkipped && Boolean(progress?.complete) && !isTransitioningNextPass;
  const reviewed = check?.reviewed_at != null;
  const isWaiting = awaitingStart || (!check && data?.running === true);
  const running =
    awaitingStart ||
    isWaiting ||
    check?.status === "running" ||
    isTransitioningNextPass;
  const failed = check?.status === "failed";
  const interrupted = check?.status === "uncertain";
  const cancelled = check?.status === "cancelled";
  const visualMeta = check?.visual_verification;
  const visionProgress = visualVerificationProgress(visualMeta);
  const visualQuotaStopped =
    visualMeta?.status === "deferred" &&
    (visualMeta.reason === "ocr_provider_rate_limited" ||
      visualMeta.reason === "provider_keys_unavailable" ||
      visualMeta.reason === "quota_exceeded");
  const visualTimedOut =
    visualMeta?.status === "deferred" &&
    (visualMeta.reason === "TimeoutError" ||
      visualMeta.reason === "ocr_provider_timeout");
  const isVisionStage = running && visionProgress.isRunning;
  const displayPercent = isVisionStage
    ? (visionProgress.percent ?? 0)
    : percent;

  const label = isError
    ? "Không tải được kết quả soát chính tả"
    : isLoading
      ? "Đang tải kết quả soát chính tả…"
      : awaitingStart
        ? "Đang khởi động lượt soát chính tả…"
        : isSkipped
          ? "Bỏ qua soát tự động theo cài đặt"
          : !check
            ? isWaiting
              ? "Đang chờ soát chính tả…"
              : "Chưa có kết quả soát chính tả"
            : running
              ? isVisionStage
                ? visionProgress.isDeciding
                  ? "Đang chốt đối chiếu ảnh…"
                  : "Đang đối chiếu ảnh gốc…"
                : isSelected
                  ? "Đang soát đoạn theo cài đặt…"
                  : "Đang rà soát chính tả…"
              : cancelled
                ? "Đã dừng soát chính tả"
                : failed
                  ? "Soát chính tả gặp lỗi"
                  : interrupted
                    ? "Soát chính tả bị gián đoạn"
                    : reviewed
                      ? `${isSelected ? "Đã duyệt phần soát tự động" : "Đã duyệt chính tả"}${ignored > 0 ? ` · ${ignored} vị trí bỏ qua` : ""}`
                      : !complete
                        ? "Chưa hoàn tất soát chính tả"
                        : pending > 0
                          ? `Có ${pending} lỗi cần xem${ignored > 0 ? ` · ${ignored} đã bỏ qua` : ""}`
                          : progress?.total === 0
                            ? "Không có đoạn văn để soát"
                            : ignored > 0
                              ? `Đã bỏ qua ${ignored} vị trí · cần hoàn tất duyệt`
                              : isSelected
                                ? "Chưa phát hiện lỗi trong phần soát tự động"
                                : "Không phát hiện lỗi chính tả";

  const Icon =
    isLoading || running
      ? Loader2
      : reviewed
        ? BadgeCheck
        : complete && pending === 0
          ? CheckCircle2
          : isError || (check && !complete)
            ? AlertTriangle
            : Sparkles;

  const action = reviewed
    ? "Xem kết quả"
    : pending > 0
      ? "Xem gợi ý"
      : !check || isSkipped
        ? "Mở rà soát"
        : complete
          ? "Duyệt chính tả"
          : "Xem chi tiết";

  const isMutating =
    cancelMutation.isPending || rerunMutation.isPending || awaitingStart;

  const handleStop = () => {
    setAwaitingStart(false);
    cancelMutation.mutate(
      { version: textVersion },
      {
        onSuccess: () => {
          toast.info("Đã dừng lượt soát chính tả.");
          void refetch();
        },
        onError: (err) => {
          toast.error(
            err instanceof Error ? err.message : "Chưa dừng được lượt soát.",
          );
        },
      },
    );
  };

  const handleRestart = (retryMode: boolean) => {
    const previousStatus = check?.status;
    rerunMutation.mutate(
      {
        version: textVersion,
        retry: retryMode,
        force: !retryMode,
        cancel_running: previousStatus === "running",
      },
      {
        onSuccess: (result) => {
          if (result.status === "queued") {
            awaitingSinceRef.current = Date.now();
            wasNonCompletedBeforeRef.current = previousStatus !== "completed";
            setAwaitingStart(true);
          } else {
            setAwaitingStart(false);
          }
          toast.success(
            previousStatus === "running"
              ? "Đã dừng lượt cũ và chạy lại soát chính tả."
              : retryMode
                ? "Đã tiếp tục soát các đoạn còn thiếu."
                : "Đã chạy lại soát chính tả.",
          );
          void queryClient.invalidateQueries({ queryKey: knowledgeKeys.all });
          void queryClient.invalidateQueries({ queryKey: ocrReviewKeys.all });
          void refetch();
        },
        onError: (err) => {
          setAwaitingStart(false);
          toast.error(
            err instanceof Error
              ? err.message
              : "Chưa chạy lại được lượt soát.",
          );
        },
      },
    );
  };

  return (
    <div className="flex flex-wrap items-center gap-2 rounded-lg border border-border bg-muted/40 px-3 py-2 text-xs">
      <div className="flex flex-1 flex-wrap items-center gap-2" role="status">
        <Icon
          className={isLoading || running ? "size-4 animate-spin" : "size-4"}
        />
        <span>{label}</span>
        {progress && !complete && displayPercent !== null && (
          <span className="flex items-center gap-1.5">
            <Progress
              value={displayPercent}
              className={
                failed || interrupted || cancelled
                  ? "h-1.5 w-16 bg-destructive/15 sm:w-24 [&>[data-slot=progress-indicator]]:bg-destructive"
                  : "h-1.5 w-16 sm:w-24"
              }
              aria-label={
                isVisionStage
                  ? `Tiến độ đối chiếu ảnh gốc ${displayPercent}%`
                  : `Tiến độ soát chính tả ${displayPercent}%`
              }
            />
            <span className="font-mono text-xs tabular-nums text-muted-foreground">
              {displayPercent}%
            </span>
          </span>
        )}
        {progress && !complete && !isSkipped && (
          <span className="text-muted-foreground">
            {isVisionStage
              ? visionProgress.total !== null
                ? `${visionProgress.done}/${visionProgress.total} vùng ảnh`
                : "đang đọc ảnh gốc"
              : progress.overallTotal === null || progress.isMultiPass
                ? formatSpellingProgressCount(progress)
                : `${formatSpellingProgressCount(progress)} đã soát`}
          </span>
        )}
        {reviewed && check?.reviewed_at && (
          <span className="text-muted-foreground">
            lúc {formatSpellingMoment(check.reviewed_at)}
          </span>
        )}
        {visualQuotaStopped && (
          <span className="text-amber-700 dark:text-amber-400">
            · Vision đã dừng do hết token/lượt miễn phí
          </span>
        )}
        {visualTimedOut && (
          <span className="text-amber-700 dark:text-amber-400">
            · Vision tạm dừng do quá thời gian chờ
          </span>
        )}
      </div>
      {isError ? null : (
        <div className="flex flex-wrap items-center gap-1.5">
          {check?.status === "running" && (
            <>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-7 gap-1 text-xs"
                disabled={isMutating}
                onClick={handleStop}
                title="Dừng lượt soát đang chạy"
              >
                <Square className="size-3" />
                <span>Dừng</span>
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-7 gap-1 text-xs"
                disabled={isMutating}
                onClick={() => handleRestart(false)}
                title="Dừng lượt hiện tại và chạy lại từ đầu"
              >
                <RotateCcw className="size-3" />
                <span>Chạy lại</span>
              </Button>
            </>
          )}
          {(failed || interrupted || cancelled) && !reviewed && (
            <>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-7 gap-1 text-xs"
                disabled={isMutating}
                onClick={() => handleRestart(true)}
              >
                <RotateCcw className="size-3" />
                <span>Tiếp tục</span>
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-7 gap-1 text-xs"
                disabled={isMutating}
                onClick={() => handleRestart(false)}
              >
                <span>Chạy lại</span>
              </Button>
            </>
          )}
          <Button asChild variant="outline" size="sm" className="h-7 text-xs">
            <Link
              to="/knowledge/$sourceId/review"
              params={{ sourceId }}
              search={{ collectionId, revisionId, runId }}
            >
              {action}
            </Link>
          </Button>
        </div>
      )}
    </div>
  );
}
