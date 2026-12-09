import { useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  AlertCircle,
  ArrowUpRight,
  CheckCheck,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  FileText,
  Loader2,
  StopCircle,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { compilationKeys } from "@/api/compilation/queries";
import { knowledgeKeys } from "@/api/knowledge/queries";
import {
  type PreparationBatchStatusItem,
  useCancelPreparationIntentMutation,
  usePreparationBatchStatusQuery,
} from "@/api/preparation";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import {
  type BackgroundTask,
  useBackgroundTasksStore,
} from "@/lib/background-tasks-store";
import { resolveDocumentTaskProgress } from "@/lib/document-task-progress";
import { useUiStore } from "@/lib/ui-store";
import { cn } from "@/lib/utils";

const activeStatuses = new Set(["queued", "waiting_ocr", "compiling"]);
const SOURCES_INVALIDATE_COALESCE_MS = 600;

const pendingSourceInvalidations = new Map<
  string,
  ReturnType<typeof setTimeout>
>();

function scheduleSourcesInvalidation(
  queryClient: ReturnType<typeof useQueryClient>,
  workspaceId: string,
  collectionId: string,
) {
  const key = `${workspaceId}:${collectionId}`;
  if (pendingSourceInvalidations.has(key)) return;
  const timer = setTimeout(() => {
    pendingSourceInvalidations.delete(key);
    void queryClient.invalidateQueries({
      queryKey: [...knowledgeKeys.all, "sources", workspaceId, collectionId],
    });
  }, SOURCES_INVALIDATE_COALESCE_MS);
  pendingSourceInvalidations.set(key, timer);
}

function toTimestamp(value: string | null | undefined): number | null {
  if (!value) return null;
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? null : parsed;
}

function formatDuration(ms: number): string {
  const totalSeconds = Math.max(0, Math.round(ms / 1000));
  if (totalSeconds < 60) return `${totalSeconds} giây`;
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  if (minutes < 60) {
    return `${minutes} phút ${String(seconds).padStart(2, "0")} giây`;
  }
  const hours = Math.floor(minutes / 60);
  return `${hours} giờ ${String(minutes % 60).padStart(2, "0")} phút`;
}

function TaskItemRow({
  task,
  statusItem,
  disconnected,
  nowMs,
}: {
  task: BackgroundTask;
  statusItem?: PreparationBatchStatusItem;
  disconnected: boolean;
  nowMs: number;
}) {
  const dismissTask = useBackgroundTasksStore((s) => s.dismissTask);
  const isRunning = activeStatuses.has(task.status);
  const intentData = statusItem?.intent;

  const cancelMutation = useCancelPreparationIntentMutation(
    task.workspaceId,
    task.collectionId,
  );

  const handleCancel = async () => {
    try {
      await cancelMutation.mutateAsync(task.id);
      toast.info(`Đã gửi yêu cầu dừng "${task.sourceTitle}".`);
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Không thể dừng tác vụ");
    }
  };

  const presentation = useMemo(() => {
    const cmp = statusItem?.compilation_progress;
    return resolveDocumentTaskProgress({
      status: intentData?.status || task.status,
      step: intentData?.step || task.step,
      errorCode: intentData?.error_code || task.errorCode,
      ocrProgress: statusItem?.ocr_progress,
      compilationProgress: cmp
        ? {
            completed: cmp.completed,
            total: cmp.total,
            segmented: cmp.segmented,
            elapsedSeconds: cmp.elapsed_seconds,
          }
        : null,
    });
  }, [
    intentData,
    statusItem?.ocr_progress,
    statusItem?.compilation_progress,
    task.status,
    task.step,
    task.errorCode,
  ]);

  const timing = useMemo(() => {
    const processingStartMs = toTimestamp(
      intentData?.started_at ?? task.startedAt,
    );
    const finishedMs = toTimestamp(intentData?.finished_at ?? task.finishedAt);
    const createdMs = toTimestamp(intentData?.created_at ?? task.createdAt);

    let processingMs = task.durationMs ?? null;
    if (processingStartMs !== null) {
      if (finishedMs !== null) {
        processingMs = Math.max(0, finishedMs - processingStartMs);
      } else if (isRunning) {
        processingMs = Math.max(0, nowMs - processingStartMs);
      }
    }

    const totalEndMs = finishedMs ?? (isRunning ? nowMs : null);
    const totalMs =
      createdMs !== null && totalEndMs !== null
        ? Math.max(0, totalEndMs - createdMs)
        : processingMs;

    return { processingMs, totalMs };
  }, [
    intentData?.started_at,
    intentData?.finished_at,
    intentData?.created_at,
    task.startedAt,
    task.finishedAt,
    task.createdAt,
    task.durationMs,
    isRunning,
    nowMs,
  ]);

  const timingTitle =
    timing.processingMs === null
      ? undefined
      : timing.totalMs !== null && timing.totalMs > timing.processingMs + 1000
        ? `Thời gian xử lý: ${formatDuration(timing.processingMs)} · Tổng từ lúc gửi: ${formatDuration(timing.totalMs)}`
        : `Thời gian xử lý: ${formatDuration(timing.processingMs)}`;

  return (
    <div
      hidden={task.isDismissed}
      className="py-2 px-3 hover:bg-muted/20 transition-colors text-xs space-y-1"
    >
      <div className="flex items-center justify-between gap-2 min-h-5">
        <div className="flex items-center gap-2 min-w-0 flex-1">
          <div className="shrink-0 flex items-center justify-center">
            {isRunning ? (
              <Loader2 className="size-3.5 animate-spin text-primary" />
            ) : presentation.isOverallComplete ? (
              <CheckCircle2 className="size-3.5 text-emerald-600 dark:text-emerald-400" />
            ) : presentation.isFailed ? (
              <AlertCircle className="size-3.5 text-destructive" />
            ) : presentation.isUncertain ? (
              <AlertCircle className="size-3.5 text-amber-500" />
            ) : presentation.isCancelled ? (
              <StopCircle className="size-3.5 text-muted-foreground" />
            ) : (
              <FileText className="size-3.5 text-muted-foreground" />
            )}
          </div>

          {presentation.isOverallComplete ? (
            <Link
              to="/knowledge/$sourceId"
              params={{ sourceId: task.sourceId }}
              search={{ collectionId: task.collectionId }}
              className="flex-1 min-w-0 font-medium text-foreground hover:text-primary hover:underline truncate leading-tight"
              title={`Mở bản nháp: ${task.sourceTitle || task.fileName}`}
            >
              {task.sourceTitle || task.fileName}
            </Link>
          ) : (
            <p
              className="flex-1 min-w-0 font-medium text-foreground truncate leading-tight"
              title={task.sourceTitle || task.fileName}
            >
              {task.sourceTitle || task.fileName}
            </p>
          )}
        </div>

        <div
          className={cn(
            "flex items-center shrink-0",
            isRunning ? "gap-2" : "gap-1.5",
          )}
        >
          {isRunning && (
            <>
              {presentation.unifiedPercent !== null && (
                <span className="tabular-nums text-xs font-semibold text-primary">
                  {presentation.unifiedPercent}%
                </span>
              )}
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={handleCancel}
                    disabled={cancelMutation.isPending}
                    className="size-7 p-0 text-muted-foreground hover:text-destructive hover:bg-destructive/10"
                    aria-label={`Dừng tác vụ ${task.sourceTitle}`}
                  >
                    <StopCircle className="size-3.5" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="top">Dừng tác vụ</TooltipContent>
              </Tooltip>
            </>
          )}

          {presentation.isOverallComplete && (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  asChild
                  variant="ghost"
                  size="sm"
                  className="size-7 p-0 text-emerald-600 dark:text-emerald-400 hover:text-emerald-700 hover:bg-emerald-500/10"
                >
                  <Link
                    to="/knowledge/$sourceId"
                    params={{ sourceId: task.sourceId }}
                    search={{ collectionId: task.collectionId }}
                    aria-label={`Mở bản nháp ${task.sourceTitle}`}
                  >
                    <ArrowUpRight className="size-3.5" />
                  </Link>
                </Button>
              </TooltipTrigger>
              <TooltipContent side="top">Mở bản nháp</TooltipContent>
            </Tooltip>
          )}

          {!isRunning && !presentation.isOverallComplete && (
            <span
              className={cn(
                "text-xs font-medium px-1.5 py-0.5 rounded",
                presentation.isFailed && "bg-destructive/10 text-destructive",
                presentation.isCancelled && "bg-muted text-muted-foreground",
                presentation.isUncertain &&
                  "bg-amber-500/10 text-amber-600 dark:text-amber-400",
              )}
            >
              {presentation.statusLabel}
            </span>
          )}

          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => dismissTask(task.id)}
                className="size-7 p-0 text-muted-foreground hover:text-foreground rounded-full"
                aria-label={`Ẩn tác vụ ${task.sourceTitle}`}
              >
                <X className="size-3.5" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="top">Ẩn tác vụ</TooltipContent>
          </Tooltip>
        </div>
      </div>

      <div className="space-y-1 pl-5.5">
        {!presentation.isOverallComplete && (
          <Progress
            value={
              presentation.isIndeterminate
                ? undefined
                : (presentation.unifiedPercent ?? 0)
            }
            aria-label="Tiến độ xử lý tài liệu"
            className={cn(
              "h-1 w-full",
              presentation.isIndeterminate && "animate-pulse",
            )}
          />
        )}

        <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground leading-tight">
          <span className="truncate min-w-0">
            {disconnected
              ? "Mất kết nối theo dõi. Đang kết nối lại…"
              : isRunning
                ? presentation.stepLabel
                : presentation.isOverallComplete
                  ? "Hoàn tất"
                  : presentation.detail}
          </span>
          {timing.processingMs !== null && (
            <span
              className="shrink-0 tabular-nums text-muted-foreground"
              title={timingTitle}
            >
              {formatDuration(timing.processingMs)}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}

export function BackgroundTasksBar() {
  const queryClient = useQueryClient();
  const tasks = useBackgroundTasksStore((s) => s.tasks);
  const updateTaskStatus = useBackgroundTasksStore((s) => s.updateTaskStatus);
  const isExpanded = useBackgroundTasksStore((s) => s.isExpanded);
  const toggleExpanded = useBackgroundTasksStore((s) => s.toggleExpanded);
  const clearCompleted = useBackgroundTasksStore((s) => s.clearCompleted);
  const workspaceId = useUiStore((s) => s.activeWorkspaceId);

  const scopedTasks = useMemo(
    () =>
      tasks.filter(
        (t) =>
          t.workspaceId === workspaceId &&
          t.kind === "preparation" &&
          (!t.isDismissed || activeStatuses.has(t.status)),
      ),
    [tasks, workspaceId],
  );
  const visibleTasks = useMemo(
    () => scopedTasks.filter((t) => !t.isDismissed),
    [scopedTasks],
  );
  const activeCount = visibleTasks.filter((t) =>
    activeStatuses.has(t.status),
  ).length;
  const completedCount = visibleTasks.filter(
    (t) => t.status === "ready",
  ).length;

  const trackedIds = useMemo(
    () => scopedTasks.map((t) => t.id).slice(0, 100),
    [scopedTasks],
  );

  // Single batched status query for up to 100 tasks instead of 2*N polling loops.
  const batchQuery = usePreparationBatchStatusQuery(workspaceId, trackedIds, {
    enabled: Boolean(workspaceId && trackedIds.length > 0),
    refetchIntervalMs: activeCount > 0 ? 3000 : false,
  });

  const statusById = useMemo(() => {
    const map = new Map<string, PreparationBatchStatusItem>();
    for (const item of batchQuery.data?.items ?? []) {
      map.set(item.intent.id, item);
    }
    return map;
  }, [batchQuery.data?.items]);

  // Synchronize server state into the store and emit once-only completion toasts.
  useEffect(() => {
    const items = batchQuery.data?.items;
    if (!items || items.length === 0) return;

    const currentById = new Map(
      useBackgroundTasksStore.getState().tasks.map((t) => [t.id, t]),
    );
    for (const item of items) {
      const intentData = item.intent;
      const task = currentById.get(intentData.id);
      if (!task) continue;

      const startedMs = toTimestamp(intentData.started_at);
      const finishedMs = toTimestamp(intentData.finished_at);
      const durationMs =
        startedMs !== null && finishedMs !== null
          ? Math.max(0, finishedMs - startedMs)
          : null;

      updateTaskStatus(task.id, {
        status: intentData.status,
        step: intentData.step || undefined,
        errorCode: intentData.error_code,
        startedAt: intentData.started_at,
        finishedAt: intentData.finished_at,
        durationMs,
      });

      if (intentData.status === "ready" && task.status !== "ready") {
        toast.success(`Tài liệu "${task.sourceTitle}" đã chuẩn bị xong.`, {
          id: `preparation-ready:${task.workspaceId}:${task.id}`,
          description: "Mở bản nháp để kiểm tra và duyệt.",
        });
        scheduleSourcesInvalidation(
          queryClient,
          task.workspaceId,
          task.collectionId,
        );
        void queryClient.invalidateQueries({
          queryKey: knowledgeKeys.sourceSummary(
            task.workspaceId,
            task.collectionId,
            task.sourceId,
          ),
        });
        if (intentData.compilation_run_id) {
          void queryClient.invalidateQueries({
            queryKey: compilationKeys.draft(
              task.workspaceId,
              task.collectionId,
              intentData.compilation_run_id,
            ),
          });
          void queryClient.invalidateQueries({
            queryKey: compilationKeys.editContext(
              task.workspaceId,
              task.collectionId,
              intentData.compilation_run_id,
            ),
          });
        }
      }
    }
  }, [batchQuery.data?.items, updateTaskStatus, queryClient]);

  // Single shared 1-second clock for all expanded running tasks.
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    if (!isExpanded || activeCount === 0) return;
    setNowMs(Date.now());
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [isExpanded, activeCount]);

  return (
    <TooltipProvider delayDuration={250}>
      <section
        hidden={visibleTasks.length === 0}
        aria-label="Tác vụ xử lý tài liệu"
        className="fixed bottom-4 right-4 z-40 w-[340px] max-w-[calc(100vw-2rem)] rounded-xl border border-border bg-card text-foreground shadow-lg overflow-hidden"
      >
        <div className="flex items-center justify-between gap-2 px-3 py-1.5 border-b border-border/70 bg-card select-none">
          <button
            type="button"
            onClick={toggleExpanded}
            aria-expanded={isExpanded}
            aria-label={
              isExpanded ? "Thu gọn bảng tác vụ" : "Mở rộng bảng tác vụ"
            }
            className="flex items-center gap-1.5 text-xs font-medium text-foreground hover:opacity-80 transition-opacity min-w-0"
          >
            <span className="truncate">Tác vụ nền ({visibleTasks.length})</span>
            {activeCount > 0 ? (
              <span className="inline-flex items-center gap-1 shrink-0 text-xs font-medium text-primary bg-primary/10 px-1.5 py-0.5 rounded-full">
                <span className="size-1.5 rounded-full bg-primary animate-pulse" />
                {activeCount} đang chạy
              </span>
            ) : completedCount > 0 ? (
              <span className="inline-flex items-center gap-1 shrink-0 text-xs font-medium text-emerald-600 dark:text-emerald-400 bg-emerald-500/10 px-1.5 py-0.5 rounded-full">
                {completedCount} xong
              </span>
            ) : null}
          </button>

          <div className="flex items-center gap-1.5 shrink-0">
            {completedCount > 0 && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={clearCompleted}
                    className="size-7 p-0 text-muted-foreground hover:text-foreground"
                    aria-label="Dọn các tác vụ đã xong"
                  >
                    <CheckCheck className="size-3.5" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="top">
                  Dọn các tác vụ đã xong
                </TooltipContent>
              </Tooltip>
            )}
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={toggleExpanded}
                  className="size-7 p-0 text-muted-foreground hover:text-foreground"
                  aria-label={isExpanded ? "Thu gọn" : "Mở rộng"}
                >
                  {isExpanded ? (
                    <ChevronDown className="size-3.5" />
                  ) : (
                    <ChevronUp className="size-3.5" />
                  )}
                </Button>
              </TooltipTrigger>
              <TooltipContent side="top">
                {isExpanded ? "Thu gọn" : "Mở rộng"}
              </TooltipContent>
            </Tooltip>
          </div>
        </div>

        <div
          hidden={!isExpanded}
          className="divide-y divide-border/60 max-h-[min(18rem,40dvh)] overflow-y-auto"
        >
          {scopedTasks.map((task) => (
            <TaskItemRow
              key={task.id}
              task={task}
              statusItem={statusById.get(task.id)}
              disconnected={
                activeStatuses.has(task.status) && batchQuery.isError
              }
              nowMs={nowMs}
            />
          ))}
        </div>
      </section>
    </TooltipProvider>
  );
}
