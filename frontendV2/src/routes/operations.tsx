import { useQueryClient } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import {
  Activity,
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Download,
  ExternalLink,
  FileJson,
  FileSpreadsheet,
  FileText,
  Info,
  Layers,
  List,
  Loader2,
  RefreshCw,
  RotateCcw,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { Fragment, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { ApiProblemError } from "@/api/client";
import { useCollectionsQuery } from "@/api/knowledge/queries";
import {
  operationsKeys,
  useOperationsGroupedJobsQuery,
  useOperationsJobsQuery,
  useOperationsSummaryQuery,
} from "@/api/operations/queries";
import {
  acceptOperationAction,
  canInspectJobArtifacts,
  clearOperationsJobsLog,
  downloadOperationsJobsLog,
  getOperationJobDetail,
  previewJobRecovery,
} from "@/api/operations/requests";
import type {
  OperationJobGroup,
  OperationJobItem,
} from "@/api/operations/types";
import { useWorkspacesQuery } from "@/api/workspaces/queries";
import { ConfirmDialog } from "@/components/admin/confirm-dialog";
import { CopyButton } from "@/components/admin/copy-button";
import { DataPagination } from "@/components/admin/data-pagination";
import { EmptyState } from "@/components/admin/empty-state";
import { PageHeader } from "@/components/admin/page-header";
import { JobArtifactViewer } from "@/components/operations/job-artifact-viewer";
import { JobLiveLogPanel } from "@/components/operations/job-live-log-panel";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useUiStore } from "@/lib/ui-store";

export const Route = createFileRoute("/operations")({
  component: OperationsPage,
});

const DEFAULT_PAGE_SIZE = 20;

type DateRangePreset = "all" | "today" | "7d" | "30d";

function computeCreatedFrom(preset: DateRangePreset): string | undefined {
  if (preset === "all") return undefined;
  const now = new Date();
  if (preset === "today") {
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    return start.toISOString();
  }
  const days = preset === "7d" ? 7 : 30;
  return new Date(now.getTime() - days * 24 * 60 * 60 * 1000).toISOString();
}

function formatDate(iso?: string | null): string {
  if (!iso) return "—";
  try {
    const d = new Date(iso);
    return d.toLocaleString("vi-VN", {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch {
    return iso;
  }
}

function formatDuration(
  startIso?: string | null,
  endIso?: string | null,
  status?: string | null,
): string {
  if (!startIso) return "—";
  const isActive = status === "running" || status === "queued";
  if (!endIso && !isActive) return "—";
  try {
    const start = new Date(startIso).getTime();
    const end = endIso ? new Date(endIso).getTime() : Date.now();
    const diffMs = Math.max(0, end - start);
    if (diffMs < 1000) return `${diffMs}ms`;
    if (diffMs < 60000) return `${(diffMs / 1000).toFixed(1)}s`;
    return `${Math.floor(diffMs / 60000)}m ${Math.round((diffMs % 60000) / 1000)}s`;
  } catch {
    return "—";
  }
}

function kindLabel(kind: string): { label: string; badgeColor: string } {
  switch (kind) {
    case "ocr":
      return {
        label: "Bóc tách tài liệu",
        badgeColor: "bg-blue-500/10 text-blue-600 border-blue-500/20",
      };
    case "index":
      return {
        label: "Lập chỉ mục kho",
        badgeColor: "bg-teal-500/10 text-teal-600 border-teal-500/20",
      };
    case "compiler":
      return {
        label: "Biên dịch tài liệu",
        badgeColor: "bg-indigo-500/10 text-indigo-600 border-indigo-500/20",
      };
    case "auto_review":
      return {
        label: "Rà soát tự động",
        badgeColor: "bg-violet-500/10 text-violet-600 border-violet-500/20",
      };
    case "review":
      return {
        label: "Rà soát biên dịch",
        badgeColor: "bg-sky-500/10 text-sky-600 border-sky-500/20",
      };
    case "spelling":
      return {
        label: "Soát chính tả",
        badgeColor: "bg-purple-500/10 text-purple-600 border-purple-500/20",
      };
    case "turn":
      return {
        label: "Hội thoại AI",
        badgeColor:
          "bg-slate-500/10 text-slate-600 dark:text-slate-300 border-slate-500/20",
      };
    case "backup":
      return {
        label: "Sao lưu bằng chứng",
        badgeColor: "bg-amber-500/10 text-amber-600 border-amber-500/20",
      };
    default:
      return {
        label: "Tác vụ hệ thống",
        badgeColor: "bg-muted text-muted-foreground border-border/40",
      };
  }
}

function fallbackTargetLabel(job: OperationJobItem): string {
  switch (job.kind) {
    case "index":
      return job.collection_name || "Kho tri thức";
    case "ocr":
    case "spelling":
      return "Tài liệu nguồn";
    case "compiler":
    case "auto_review":
    case "review":
      return job.collection_name || "Bản biên dịch tài liệu";
    case "turn":
      return "Lượt hỏi đáp AI";
    case "backup":
      return "Gói sao lưu bằng chứng đơn vị";
    default:
      return "Tác vụ vận hành";
  }
}

function progressPercent(job: OperationJobItem): number | null {
  if (
    job.progress_total === null ||
    job.progress_total === undefined ||
    job.progress_total <= 0
  ) {
    return null;
  }
  const done = job.progress_done ?? 0;
  return Math.max(
    0,
    Math.min(100, Math.round((done / job.progress_total) * 100)),
  );
}

function formatProgress(job: OperationJobItem): string {
  if (job.progress_total !== null && job.progress_total !== undefined) {
    const done = job.progress_done ?? 0;
    const pct = progressPercent(job);
    const pctText = pct !== null ? ` (${pct}%)` : "";
    const doneFmt = done.toLocaleString("vi-VN");
    const totalFmt = job.progress_total.toLocaleString("vi-VN");
    if (job.kind === "ocr") return `${doneFmt} / ${totalFmt} trang${pctText}`;
    if (job.kind === "index" || job.kind === "spelling") {
      return `${doneFmt} / ${totalFmt} đoạn${pctText}`;
    }
    return `${doneFmt} / ${totalFmt}${pctText}`;
  }
  if (job.kind === "turn") {
    if (job.usage_tokens && job.usage_tokens > 0) {
      return `${job.usage_tokens.toLocaleString("vi-VN")} token`;
    }
    return "1 lượt hỏi";
  }
  if (job.usage_tokens && job.usage_tokens > 0) {
    return `${job.usage_tokens.toLocaleString("vi-VN")} token`;
  }
  return "—";
}

function JobProgressDisplay({ job }: { job: OperationJobItem }) {
  const text = formatProgress(job);
  const pct = progressPercent(job);
  const isActive = job.status === "running" || job.status === "queued";
  if (!isActive || pct === null) {
    return <span>{text}</span>;
  }
  return (
    <div className="space-y-1 min-w-[120px]">
      <span className="block whitespace-nowrap">{text}</span>
      <div className="h-1.5 w-28 rounded-full bg-muted overflow-hidden">
        <div
          className="h-full rounded-full bg-primary transition-[width] duration-300"
          style={{
            width: `${Math.max(pct, job.status === "running" ? 4 : 0)}%`,
          }}
        />
      </div>
    </div>
  );
}

function isSupersededIndexJob(job: OperationJobItem): boolean {
  return job.kind === "index" && job.error_code === "index_publication_changed";
}

function statusBadge(status: string, errorCode?: string | null) {
  if (errorCode === "index_publication_changed") {
    return (
      <Badge
        variant="outline"
        className="bg-muted/60 text-muted-foreground border-border/60 text-xs gap-1"
      >
        <Info className="size-3" />
        <span>Đã thay thế</span>
      </Badge>
    );
  }
  switch (status) {
    case "completed":
      return (
        <Badge
          variant="outline"
          className="bg-emerald-500/10 text-emerald-600 border-emerald-500/20 text-xs gap-1"
        >
          <CheckCircle2 className="size-3" />
          <span>Hoàn thành</span>
        </Badge>
      );
    case "running":
      return (
        <Badge
          variant="outline"
          className="bg-blue-500/10 text-blue-600 border-blue-500/20 text-xs gap-1"
        >
          <RefreshCw className="size-3 animate-spin" />
          <span>Đang chạy</span>
        </Badge>
      );
    case "queued":
      return (
        <Badge
          variant="outline"
          className="bg-amber-500/10 text-amber-600 border-amber-500/20 text-xs gap-1"
        >
          <Clock className="size-3" />
          <span>Chờ xử lý</span>
        </Badge>
      );
    case "failed":
      return (
        <Badge
          variant="outline"
          className="bg-red-500/10 text-red-600 border-red-500/20 text-xs gap-1"
        >
          <AlertCircle className="size-3" />
          <span>Thất bại</span>
        </Badge>
      );
    case "cancelled":
      return (
        <Badge variant="outline" className="text-xs text-muted-foreground">
          Đã hủy
        </Badge>
      );
    case "uncertain":
      return (
        <Badge
          variant="outline"
          className="bg-amber-500/10 text-amber-600 border-amber-500/20 text-xs"
        >
          Cần kiểm tra
        </Badge>
      );
    default:
      return (
        <Badge variant="outline" className="text-xs">
          {status}
        </Badge>
      );
  }
}

function describeErrorCode(code: string): string {
  const map: Record<string, string> = {
    chat_provider_uncertain:
      "Kết nối tới mô hình AI bị ngắt hoặc quá thời gian chờ phản hồi giữa chừng (hệ thống không tự gửi lại để tránh trùng chi phí/kết quả). Kiểm tra nhà cung cấp AI hoặc bấm chạy lại thủ công.",
    chat_provider_timeout:
      "Mô hình AI phản hồi quá thời gian quy định. Có thể do tải cao hoặc hàng đợi xử lý đang đông.",
    chat_provider_auth_failed:
      "Khóa API của nhà cung cấp AI không hợp lệ hoặc đã hết quyền truy cập. Kiểm tra lại cấu hình trong ModelOps.",
    chat_provider_rate_limited:
      "Nhà cung cấp AI đang giới hạn tần suất gọi (HTTP 429). Hãy chờ ít phút hoặc giảm số tác vụ chạy đồng thời.",
    chat_provider_unavailable:
      "Nhà cung cấp AI hoặc cổng trung gian tạm thời quá tải hoặc lỗi 5xx. Bạn có thể thử lại hoặc cấu hình mô hình dự phòng cho trợ lý.",
    chat_provider_quota_exceeded:
      "Nhà cung cấp AI đã vượt hạn mức sử dụng (quota).",
    ocr_spelling_interrupted:
      "Phiên soát chính tả bị gián đoạn giữa chừng (worker khởi động lại hoặc mất kết nối).",
    ocr_spelling_incomplete:
      "Phiên soát chính tả chưa hoàn tất đủ số đoạn (mô hình AI trả định dạng gợi ý không hợp lệ ở một vài đoạn sau khi đã thử lại). Mở trang Rà soát chính tả và chọn Soát tiếp phần thiếu.",
    model_quota_exceeded:
      "Vượt hạn mức sử dụng mô hình AI được cấu hình cho đơn vị.",
    provider_timeout:
      "Nhà cung cấp mô hình AI phản hồi quá thời gian quy định.",
    provider_unavailable:
      "Không thể kết nối tới nhà cung cấp mô hình AI tại thời điểm xử lý.",
    provider_changed:
      "Cấu hình mô hình đã thay đổi sau khi tác vụ bắt đầu; cần tạo lượt chạy mới.",
    model_context_limit_exceeded:
      "Dữ liệu đầu vào vượt quá giới hạn ngữ cảnh của mô hình đang cấu hình.",
    answer_context_budget_exceeded:
      "Bằng chứng bắt buộc vượt ngân sách ngữ cảnh của lượt hỏi.",
    answer_table_value_not_extractive:
      "Câu trả lời sinh ra có số liệu không khớp nguyên văn với bảng nguồn nên bị chặn.",
    answer_citation_invalid:
      "Trích dẫn do mô hình trả về không khớp mã bằng chứng hợp lệ.",
    answer_evidence_changed:
      "Chỉ mục hoặc tài liệu nguồn đã thay đổi trong lúc mô hình đang trả lời.",
    backup_interrupted:
      "Tác vụ sao lưu bị gián đoạn giữa chừng. Hãy kiểm tra trạng thái worker và chạy lại.",
    backup_limit_exceeded:
      "Gói sao lưu vượt quá giới hạn dung lượng hoặc số lượng tệp cho phép.",
    compilation_review_recovery_exhausted:
      "Quá trình rà soát tài liệu đã thử phục hồi tối đa nhưng vẫn còn phần lỗi hợp đồng.",
    native_version_changed:
      "Phiên bản bộ bóc tách đã được cập nhật; cần tạo lượt bóc tách mới.",
    index_publication_changed:
      "Danh sách tài liệu đã xuất bản trong kho thay đổi khi lượt này đang chạy, nên hệ thống chủ động dừng lượt cũ để lập chỉ mục cho bản mới hơn đầy đủ dữ liệu.",
    index_chunk_too_large:
      "Một đơn vị văn bản/bảng vượt quá giới hạn kích thước chunk của mô hình embedding.",
  };
  return (
    map[code] ||
    "Tác vụ dừng do lỗi kỹ thuật trong quá trình xử lý. Tải file log hoặc sao chép mã lỗi để kiểm tra chi tiết."
  );
}

function formatApiError(err: unknown, fallback: string): string {
  if (err instanceof ApiProblemError) return err.message || fallback;
  if (err instanceof Error && err.message) return err.message;
  return fallback;
}

function stepDisplayLabel(step: OperationJobItem): string {
  if (isSupersededIndexJob(step)) {
    return "Đã thay thế bởi lượt lập chỉ mục mới hơn";
  }
  if (step.detail_summary) {
    return step.detail_summary;
  }
  if (step.kind === "turn" && step.turn_no) {
    return `Lượt hỏi đáp #${step.turn_no}`;
  }
  return kindLabel(step.kind).label;
}

function pickInitialPass(step: OperationJobItem): OperationJobItem {
  const passes = step.passes;
  if (!passes || passes.length <= 1) return step;
  const activeOrFailed = [...passes]
    .reverse()
    .find((p) =>
      ["running", "queued", "failed", "uncertain"].includes(p.status),
    );
  return activeOrFailed ?? passes[passes.length - 1] ?? step;
}

function OperationsPage() {
  const [viewMode, setViewMode] = useState<"grouped" | "flat">("grouped");
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>(
    {},
  );
  const [searchInput, setSearchInput] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [kindFilter, setKindFilter] = useState<string>("all");
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [collectionFilter, setCollectionFilter] = useState<string>("all");
  const [dateRange, setDateRange] = useState<DateRangePreset>("all");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);

  const [selectedJob, setSelectedJob] = useState<OperationJobItem | null>(null);
  const [selectedJobPasses, setSelectedJobPasses] = useState<
    OperationJobItem[]
  >([]);
  const [drawerTab, setDrawerTab] = useState<"logs" | "markdown" | "json">(
    "logs",
  );
  const [isLoadingJobDetail, setIsLoadingJobDetail] = useState(false);
  const [isRecoveringJob, setIsRecoveringJob] = useState(false);
  const [isExporting, setIsExporting] = useState(false);
  const [clearLogsConfirmOpen, setClearLogsConfirmOpen] = useState(false);
  const [isClearingLogs, setIsClearingLogs] = useState(false);

  const queryClient = useQueryClient();
  const storeWorkspaceId = useUiStore((s) => s.activeWorkspaceId);

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedQuery(searchInput.trim());
      setPage(1);
    }, 300);
    return () => clearTimeout(timer);
  }, [searchInput]);

  const { data: workspacesData, isLoading: isLoadingWorkspaces } =
    useWorkspacesQuery();
  const effectiveWorkspaceId = useMemo(() => {
    if (storeWorkspaceId) return storeWorkspaceId;
    return workspacesData?.items?.[0]?.id ?? null;
  }, [storeWorkspaceId, workspacesData]);

  const { data: collectionsData } = useCollectionsQuery(
    effectiveWorkspaceId ?? undefined,
    { page: 1, pageSize: 100 },
  );
  const collections = collectionsData?.items ?? [];

  const createdFrom = useMemo(() => computeCreatedFrom(dateRange), [dateRange]);

  const queryParams = useMemo(
    () => ({
      kind: kindFilter !== "all" ? kindFilter : undefined,
      status: statusFilter !== "all" ? statusFilter : undefined,
      collection_id: collectionFilter !== "all" ? collectionFilter : undefined,
      q: debouncedQuery || undefined,
      created_from: createdFrom,
      limit: pageSize,
      offset: (page - 1) * pageSize,
    }),
    [
      kindFilter,
      statusFilter,
      collectionFilter,
      debouncedQuery,
      createdFrom,
      page,
      pageSize,
    ],
  );

  const {
    data: groupedData,
    isLoading: isLoadingGrouped,
    refetch: refetchGrouped,
    isRefetching: isRefetchingGrouped,
  } = useOperationsGroupedJobsQuery(effectiveWorkspaceId, queryParams, {
    enabled: viewMode === "grouped",
  });

  const {
    data: jobsData,
    isLoading: isLoadingFlatJobs,
    refetch: refetchFlatJobs,
    isRefetching: isRefetchingFlatJobs,
  } = useOperationsJobsQuery(effectiveWorkspaceId, queryParams, {
    enabled: viewMode === "flat",
  });

  const { data: summaryData, refetch: refetchSummary } =
    useOperationsSummaryQuery(effectiveWorkspaceId);
  const health = summaryData?.health;

  const jobGroups: OperationJobGroup[] = groupedData?.items ?? [];
  const jobs = jobsData?.items ?? [];
  const isLoadingJobs =
    viewMode === "grouped" ? isLoadingGrouped : isLoadingFlatJobs;
  const isRefetchingJobs =
    viewMode === "grouped" ? isRefetchingGrouped : isRefetchingFlatJobs;
  const totalJobs =
    viewMode === "grouped" ? (groupedData?.total ?? 0) : (jobsData?.total ?? 0);

  const refetchJobs = () => {
    if (viewMode === "grouped") {
      return refetchGrouped();
    }
    return refetchFlatJobs();
  };

  const toggleGroupExpanded = (groupKey: string) => {
    setExpandedGroups((prev) => ({ ...prev, [groupKey]: !prev[groupKey] }));
  };

  const hasActiveFilters =
    Boolean(debouncedQuery) ||
    kindFilter !== "all" ||
    statusFilter !== "all" ||
    collectionFilter !== "all" ||
    dateRange !== "all";

  const handleResetFilters = () => {
    setSearchInput("");
    setDebouncedQuery("");
    setKindFilter("all");
    setStatusFilter("all");
    setCollectionFilter("all");
    setDateRange("all");
    setPage(1);
  };

  const handleExportLog = async (format: "log" | "csv" | "json") => {
    if (!effectiveWorkspaceId || isExporting) return;
    setIsExporting(true);
    try {
      await downloadOperationsJobsLog(effectiveWorkspaceId, {
        format,
        kind: queryParams.kind,
        status: queryParams.status,
        collection_id: queryParams.collection_id,
        q: queryParams.q,
        created_from: queryParams.created_from,
        limit: 500,
      });
      toast.success(`Đã tải file nhật ký (.${format}).`);
    } catch (err) {
      toast.error(formatApiError(err, "Không thể tải file nhật ký lúc này."));
    } finally {
      setIsExporting(false);
    }
  };

  const handleConfirmClearLogs = async () => {
    if (!effectiveWorkspaceId || isClearingLogs) return;
    setIsClearingLogs(true);
    try {
      const res = await clearOperationsJobsLog(effectiveWorkspaceId);
      setClearLogsConfirmOpen(false);
      setSelectedJob(null);
      setSelectedJobPasses([]);
      setPage(1);
      await queryClient.invalidateQueries({ queryKey: operationsKeys.all });
      toast.success(
        res.cleared_jobs > 0
          ? `Đã dọn ${res.cleared_jobs.toLocaleString("vi-VN")} mục nhật ký tác vụ đã kết thúc.`
          : "Đã làm sạch danh sách nhật ký tác vụ.",
      );
    } catch (err) {
      toast.error(formatApiError(err, "Không thể xóa nhật ký tác vụ lúc này."));
    } finally {
      setIsClearingLogs(false);
    }
  };

  const handleOpenJobDetail = async (
    job: OperationJobItem,
    passesOverride?: OperationJobItem[],
  ) => {
    const passes =
      passesOverride ?? (job.passes && job.passes.length > 1 ? job.passes : []);
    const targetJob =
      passesOverride || !job.passes || job.passes.length <= 1
        ? job
        : pickInitialPass(job);
    setSelectedJobPasses(passes);
    setSelectedJob(targetJob);
    setDrawerTab("logs");
    if (!effectiveWorkspaceId) return;
    setIsLoadingJobDetail(true);
    try {
      const fresh = await getOperationJobDetail(
        effectiveWorkspaceId,
        targetJob.kind,
        targetJob.id,
      );
      setSelectedJob((current) =>
        current &&
        current.id === targetJob.id &&
        current.kind === targetJob.kind
          ? fresh
          : current,
      );
    } catch {
      // Keep the row snapshot already shown in the sheet
    } finally {
      setIsLoadingJobDetail(false);
    }
  };

  const handleRecoverSelectedJob = async () => {
    if (!effectiveWorkspaceId || !selectedJob || isRecoveringJob) return;
    setIsRecoveringJob(true);
    try {
      const preview = await previewJobRecovery(
        effectiveWorkspaceId,
        selectedJob.kind,
        selectedJob.id,
        "Kích hoạt phục hồi tác vụ từ giao diện Tiến trình & Tác vụ.",
      );
      await acceptOperationAction(
        effectiveWorkspaceId,
        preview.id,
        preview.preview_sha256,
      );
      toast.success("Đã gửi yêu cầu kích hoạt chạy lại tác vụ.");
      void refetchJobs();
      await handleOpenJobDetail(selectedJob);
    } catch (err) {
      toast.error(
        formatApiError(err, "Không thể kích hoạt phục hồi tác vụ này."),
      );
    } finally {
      setIsRecoveringJob(false);
    }
  };

  return (
    <div className="w-full max-w-[1600px] mx-auto px-4 py-6 sm:px-6 sm:py-7 lg:px-8 space-y-5">
      <PageHeader
        eyebrow="Hệ thống"
        title="Tiến trình & Tác vụ"
        description="Theo dõi tiến trình xử lý tài liệu, lập chỉ mục kho tri thức và lịch sử lượt hỏi đáp AI trong đơn vị."
        actions={
          <div className="flex items-center gap-2">
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  variant="outline"
                  className="gap-1.5"
                  disabled={!effectiveWorkspaceId || isExporting}
                >
                  {isExporting ? (
                    <Loader2 className="size-4 animate-spin" />
                  ) : (
                    <Download className="size-4" />
                  )}
                  <span>Tải file log</span>
                  <ChevronDown className="size-3.5 opacity-60" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-52">
                <DropdownMenuItem
                  onClick={() => void handleExportLog("log")}
                  className="text-xs gap-2"
                >
                  <FileText className="size-3.5 text-muted-foreground" />
                  <span>Nhật ký văn bản (.log)</span>
                </DropdownMenuItem>
                <DropdownMenuItem
                  onClick={() => void handleExportLog("csv")}
                  className="text-xs gap-2"
                >
                  <FileSpreadsheet className="size-3.5 text-muted-foreground" />
                  <span>Bảng Excel (.csv)</span>
                </DropdownMenuItem>
                <DropdownMenuItem
                  onClick={() => void handleExportLog("json")}
                  className="text-xs gap-2"
                >
                  <FileJson className="size-3.5 text-muted-foreground" />
                  <span>Dữ liệu có cấu trúc (.json)</span>
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>

            <Button
              variant="outline"
              className="gap-1.5"
              onClick={() => setClearLogsConfirmOpen(true)}
              disabled={
                !effectiveWorkspaceId || totalJobs === 0 || isClearingLogs
              }
            >
              {isClearingLogs ? (
                <Loader2 className="size-4 animate-spin" />
              ) : (
                <Trash2 className="size-4" />
              )}
              <span>Xóa nhật ký</span>
            </Button>

            <Button
              variant="outline"
              className="gap-1.5"
              onClick={() => {
                void refetchJobs();
                void refetchSummary();
              }}
              disabled={isRefetchingJobs}
            >
              <RefreshCw
                className={`size-4 ${isRefetchingJobs ? "animate-spin" : ""}`}
              />
              <span>Làm mới</span>
            </Button>
          </div>
        }
      />

      {/* Compact live queue & health strip */}
      {health && (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <button
            type="button"
            onClick={() => {
              setStatusFilter("active");
              setPage(1);
            }}
            className="inline-flex items-center gap-1.5 rounded-md border border-border/60 bg-background px-2.5 py-1.5 hover:bg-muted/50 transition-colors"
          >
            <span
              className={`size-2 rounded-full ${health.running > 0 ? "bg-blue-500 animate-pulse" : "bg-emerald-500"}`}
            />
            <span className="text-muted-foreground">Đang chạy:</span>
            <strong className="tabular-nums text-foreground">
              {health.running}
            </strong>
            <span className="text-border">·</span>
            <span className="text-muted-foreground">Chờ xử lý:</span>
            <strong className="tabular-nums text-foreground">
              {health.queued}
            </strong>
          </button>

          <button
            type="button"
            onClick={() => {
              setStatusFilter("failed");
              setDateRange("today");
              setPage(1);
            }}
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 transition-colors ${
              health.failed_24h + health.uncertain_24h > 0
                ? "border-destructive/30 bg-destructive/5 text-destructive hover:bg-destructive/10"
                : "border-border/60 bg-background text-muted-foreground hover:bg-muted/50"
            }`}
          >
            <AlertCircle className="size-3.5" />
            <span>Sự cố 24h:</span>
            <strong className="tabular-nums">
              {health.failed_24h + health.uncertain_24h}
            </strong>
          </button>

          {health.stuck_leases > 0 && (
            <button
              type="button"
              onClick={() => {
                setStatusFilter("active");
                setPage(1);
              }}
              className="inline-flex items-center gap-1.5 rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-1.5 text-amber-700 dark:text-amber-400 hover:bg-amber-500/20 transition-colors"
            >
              <Clock className="size-3.5" />
              <span>Quá hạn lease:</span>
              <strong className="tabular-nums">{health.stuck_leases}</strong>
            </button>
          )}
        </div>
      )}

      {/* Flat filter bar */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-2.5 pb-3 border-b border-border/60">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative w-full sm:w-64">
            <Search className="size-3.5 text-muted-foreground absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
            <Input
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Tìm tài liệu, kho, mã lỗi..."
              className="h-8 pl-8 pr-7 text-xs"
            />
            {searchInput && (
              <button
                type="button"
                aria-label="Xóa từ khóa tìm kiếm"
                onClick={() => setSearchInput("")}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
              >
                <X className="size-3.5" />
              </button>
            )}
          </div>

          <Select
            value={kindFilter}
            onValueChange={(v) => {
              setKindFilter(v);
              setPage(1);
            }}
          >
            <SelectTrigger className="h-8 w-[165px] text-xs">
              <SelectValue placeholder="Loại tác vụ" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all" className="text-xs">
                Mọi loại tác vụ
              </SelectItem>
              <SelectItem value="ocr" className="text-xs">
                Bóc tách tài liệu
              </SelectItem>
              <SelectItem value="compiler" className="text-xs">
                Biên dịch tài liệu
              </SelectItem>
              <SelectItem value="spelling" className="text-xs">
                Soát chính tả
              </SelectItem>
              <SelectItem value="index" className="text-xs">
                Lập chỉ mục kho
              </SelectItem>
              <SelectItem value="auto_review" className="text-xs">
                Rà soát tự động
              </SelectItem>
              <SelectItem value="review" className="text-xs">
                Rà soát biên dịch
              </SelectItem>
              <SelectItem value="turn" className="text-xs">
                Hội thoại AI
              </SelectItem>
              <SelectItem value="backup" className="text-xs">
                Sao lưu bằng chứng
              </SelectItem>
            </SelectContent>
          </Select>

          {collections.length > 0 && (
            <Select
              value={collectionFilter}
              onValueChange={(v) => {
                setCollectionFilter(v);
                setPage(1);
              }}
            >
              <SelectTrigger className="h-8 w-[180px] text-xs">
                <SelectValue placeholder="Kho tri thức" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all" className="text-xs">
                  Mọi kho tri thức
                </SelectItem>
                {collections.map((col) => (
                  <SelectItem key={col.id} value={col.id} className="text-xs">
                    {col.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Select
            value={statusFilter}
            onValueChange={(v) => {
              setStatusFilter(v);
              setPage(1);
            }}
          >
            <SelectTrigger className="h-8 w-full sm:w-auto sm:min-w-[155px] text-xs">
              <SelectValue placeholder="Trạng thái" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all" className="text-xs">
                Mọi trạng thái
              </SelectItem>
              <SelectItem value="active" className="text-xs">
                Đang xử lý
              </SelectItem>
              <SelectItem value="completed" className="text-xs">
                Hoàn thành
              </SelectItem>
              <SelectItem value="failed" className="text-xs">
                Lỗi thực sự
              </SelectItem>
              <SelectItem value="superseded" className="text-xs">
                Đã thay thế
              </SelectItem>
              <SelectItem value="cancelled" className="text-xs">
                Đã hủy
              </SelectItem>
            </SelectContent>
          </Select>

          <Select
            value={dateRange}
            onValueChange={(v) => {
              setDateRange(v as DateRangePreset);
              setPage(1);
            }}
          >
            <SelectTrigger className="h-8 w-full sm:w-auto sm:min-w-[150px] text-xs">
              <SelectValue placeholder="Thời gian" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all" className="text-xs">
                Mọi thời điểm
              </SelectItem>
              <SelectItem value="today" className="text-xs">
                Hôm nay
              </SelectItem>
              <SelectItem value="7d" className="text-xs">
                7 ngày qua
              </SelectItem>
              <SelectItem value="30d" className="text-xs">
                30 ngày qua
              </SelectItem>
            </SelectContent>
          </Select>

          {hasActiveFilters && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-8 px-2.5 text-xs text-muted-foreground hover:text-foreground gap-1"
              onClick={handleResetFilters}
            >
              <X className="size-3.5" />
              <span>Xóa lọc</span>
            </Button>
          )}

          <div className="inline-flex items-center rounded-md border border-border/70 bg-muted/35 p-0.5 text-xs">
            <button
              type="button"
              aria-pressed={viewMode === "grouped"}
              onClick={() => {
                setViewMode("grouped");
                setPage(1);
              }}
              className={`inline-flex h-7 items-center gap-1.5 rounded-sm px-2.5 whitespace-nowrap transition-colors ${
                viewMode === "grouped"
                  ? "bg-background font-medium text-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground"
              }`}
            >
              <Layers className="size-3.5" />
              <span>Gộp đối tượng</span>
            </button>
            <button
              type="button"
              aria-pressed={viewMode === "flat"}
              onClick={() => {
                setViewMode("flat");
                setPage(1);
              }}
              className={`inline-flex h-7 items-center gap-1.5 rounded-sm px-2.5 whitespace-nowrap transition-colors ${
                viewMode === "flat"
                  ? "bg-background font-medium text-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground"
              }`}
            >
              <List className="size-3.5" />
              <span>Tất cả dòng</span>
            </button>
          </div>
        </div>
      </div>

      {/* Jobs Table */}
      <div className="rounded-lg border border-border/60 bg-card overflow-hidden">
        {isLoadingJobs || isLoadingWorkspaces ? (
          <div className="py-16 text-center text-xs text-muted-foreground">
            <RefreshCw className="size-5 animate-spin mx-auto mb-2 text-primary" />
            <span>Đang tải danh sách tác vụ...</span>
          </div>
        ) : (viewMode === "grouped" ? jobGroups.length : jobs.length) === 0 ? (
          <EmptyState
            icon={Activity}
            title={
              hasActiveFilters
                ? "Không có tác vụ phù hợp bộ lọc"
                : "Chưa có tác vụ nào"
            }
            description={
              hasActiveFilters
                ? "Hãy điều chỉnh từ khóa, loại tác vụ, trạng thái hoặc mốc thời gian để xem thêm."
                : effectiveWorkspaceId
                  ? "Các hoạt động bóc tách tài liệu, lập chỉ mục kho, hội thoại AI và sao lưu sẽ hiển thị tại đây."
                  : "Vui lòng chọn đơn vị làm việc để xem lịch sử hoạt động."
            }
          />
        ) : (
          <Table>
            <TableHeader>
              <TableRow className="h-10">
                <TableHead>Đối tượng & Nội dung</TableHead>
                <TableHead className="w-[165px] whitespace-nowrap">
                  Loại tác vụ
                </TableHead>
                <TableHead className="w-[130px] whitespace-nowrap">
                  Trạng thái
                </TableHead>
                <TableHead className="w-[140px] whitespace-nowrap">
                  Kết quả
                </TableHead>
                <TableHead className="w-[165px] whitespace-nowrap">
                  Thời điểm
                </TableHead>
                <TableHead className="w-[95px] text-right whitespace-nowrap">
                  Thời lượng
                </TableHead>
                <TableHead className="w-[36px]" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {viewMode === "grouped"
                ? jobGroups.map((group) => {
                    const isExpandable = group.step_count > 1;
                    const isExpanded = Boolean(expandedGroups[group.group_key]);
                    const latestKind = kindLabel(group.latest_kind);
                    const singleStep =
                      group.step_count === 1 ? group.steps[0] : null;
                    const subtitleParts: string[] = [];
                    if (
                      group.collection_name &&
                      group.collection_name !== group.title
                    ) {
                      subtitleParts.push(`Kho: ${group.collection_name}`);
                    }
                    if (singleStep) {
                      if (singleStep.detail_summary) {
                        subtitleParts.push(singleStep.detail_summary);
                      } else if (
                        singleStep.kind === "turn" &&
                        singleStep.turn_no
                      ) {
                        subtitleParts.push(`Lượt #${singleStep.turn_no}`);
                      }
                      if (isSupersededIndexJob(singleStep)) {
                        subtitleParts.push(
                          "Đã thay thế bởi lượt lập chỉ mục mới hơn",
                        );
                      } else if (singleStep.error_code) {
                        subtitleParts.push(
                          describeErrorCode(singleStep.error_code),
                        );
                      }
                    } else {
                      subtitleParts.push(
                        group.raw_job_count > group.step_count
                          ? `${group.step_count} đợt (${group.raw_job_count} lượt gốc)`
                          : `${group.step_count} đợt xử lý`,
                      );
                      if (group.active_count > 0) {
                        subtitleParts.push(`${group.active_count} đang chạy`);
                      }
                      if (group.failed_count > 0) {
                        subtitleParts.push(`${group.failed_count} lỗi`);
                      }
                    }
                    const hasGroupError = singleStep
                      ? Boolean(
                          singleStep.error_code &&
                            !isSupersededIndexJob(singleStep),
                        )
                      : group.failed_count > 0;

                    return (
                      <Fragment key={group.group_key}>
                        <TableRow
                          className="cursor-pointer hover:bg-muted/50 transition-colors"
                          onClick={() => {
                            if (isExpandable) {
                              toggleGroupExpanded(group.group_key);
                            } else if (singleStep) {
                              void handleOpenJobDetail(singleStep);
                            }
                          }}
                        >
                          <TableCell className="py-2.5 max-w-[380px]">
                            <div className="flex items-start gap-2 min-w-0">
                              {isExpandable ? (
                                <span
                                  className="mt-0.5 inline-flex size-5 shrink-0 items-center justify-center rounded text-muted-foreground"
                                  aria-hidden="true"
                                >
                                  {isExpanded ? (
                                    <ChevronDown className="size-4" />
                                  ) : (
                                    <ChevronRight className="size-4" />
                                  )}
                                </span>
                              ) : null}
                              <div className="min-w-0 flex-1 space-y-0.5">
                                {group.source_id ? (
                                  <Link
                                    to="/knowledge/$sourceId"
                                    params={{ sourceId: group.source_id }}
                                    onClick={(e) => e.stopPropagation()}
                                    className="font-medium text-foreground hover:text-primary transition-colors block truncate"
                                    title={group.title}
                                  >
                                    {group.title}
                                  </Link>
                                ) : (
                                  <span
                                    className="font-medium text-foreground block truncate"
                                    title={group.title}
                                  >
                                    {group.title}
                                  </span>
                                )}
                                {subtitleParts.length > 0 && (
                                  <p
                                    className={`text-xs truncate ${
                                      hasGroupError
                                        ? "text-destructive"
                                        : "text-muted-foreground"
                                    }`}
                                    title={subtitleParts.join(" · ")}
                                  >
                                    {subtitleParts.join(" · ")}
                                  </p>
                                )}
                              </div>
                            </div>
                          </TableCell>
                          <TableCell>
                            <div className="flex items-center gap-1.5 whitespace-nowrap">
                              <Badge
                                variant="outline"
                                className={`text-xs font-normal whitespace-nowrap ${latestKind.badgeColor}`}
                              >
                                {latestKind.label}
                              </Badge>
                              {isExpandable ? (
                                <span className="text-xs text-muted-foreground tabular-nums">
                                  +{group.step_count - 1}
                                </span>
                              ) : singleStep?.passes &&
                                singleStep.passes.length > 1 ? (
                                <span className="text-xs text-muted-foreground tabular-nums">
                                  {singleStep.passes.length} vòng
                                </span>
                              ) : null}
                            </div>
                          </TableCell>
                          <TableCell>
                            {statusBadge(group.status, group.latest_error_code)}
                          </TableCell>
                          <TableCell className="text-muted-foreground text-xs tabular-nums">
                            {singleStep ? (
                              <JobProgressDisplay job={singleStep} />
                            ) : (
                              `${group.step_count} bước`
                            )}
                          </TableCell>
                          <TableCell className="text-muted-foreground text-xs tabular-nums">
                            {formatDate(group.latest_at)}
                          </TableCell>
                          <TableCell className="text-right text-muted-foreground text-xs tabular-nums">
                            {singleStep
                              ? formatDuration(
                                  singleStep.started_at ||
                                    singleStep.created_at,
                                  singleStep.finished_at,
                                  singleStep.status,
                                )
                              : "—"}
                          </TableCell>
                          <TableCell className="text-right text-muted-foreground pr-3">
                            {!isExpandable && (
                              <ChevronRight className="size-3.5 inline-block opacity-60" />
                            )}
                          </TableCell>
                        </TableRow>

                        {isExpandable &&
                          isExpanded &&
                          group.steps.map((step) => {
                            const stepKind = kindLabel(step.kind);
                            const stepSuperseded = isSupersededIndexJob(step);
                            const stepErrorText =
                              step.error_code && !stepSuperseded
                                ? describeErrorCode(step.error_code)
                                : null;
                            const labelText = stepDisplayLabel(step);
                            return (
                              <TableRow
                                key={`${group.group_key}:${step.kind}-${step.id}`}
                                className="cursor-pointer bg-muted/25 hover:bg-muted/50 transition-colors"
                                onClick={() => void handleOpenJobDetail(step)}
                              >
                                <TableCell className="py-2 pl-7 max-w-[380px]">
                                  <div className="min-w-0 border-l-2 border-border/70 pl-3 space-y-0.5">
                                    <span
                                      className="text-xs font-medium text-foreground block truncate"
                                      title={labelText}
                                    >
                                      {labelText}
                                    </span>
                                    {stepErrorText && (
                                      <p
                                        className="text-xs text-destructive truncate"
                                        title={stepErrorText}
                                      >
                                        {stepErrorText}
                                      </p>
                                    )}
                                  </div>
                                </TableCell>
                                <TableCell>
                                  <div className="flex items-center gap-1.5 whitespace-nowrap">
                                    <Badge
                                      variant="outline"
                                      className={`text-xs font-normal whitespace-nowrap ${stepKind.badgeColor}`}
                                    >
                                      {stepKind.label}
                                    </Badge>
                                    {step.passes && step.passes.length > 1 && (
                                      <span className="text-xs text-muted-foreground tabular-nums">
                                        {step.passes.length} vòng
                                      </span>
                                    )}
                                  </div>
                                </TableCell>
                                <TableCell>
                                  {statusBadge(step.status, step.error_code)}
                                </TableCell>
                                <TableCell className="text-muted-foreground text-xs tabular-nums">
                                  <JobProgressDisplay job={step} />
                                </TableCell>
                                <TableCell className="text-muted-foreground text-xs tabular-nums">
                                  {formatDate(
                                    step.started_at || step.created_at,
                                  )}
                                </TableCell>
                                <TableCell className="text-right text-muted-foreground text-xs tabular-nums">
                                  {formatDuration(
                                    step.started_at || step.created_at,
                                    step.finished_at,
                                    step.status,
                                  )}
                                </TableCell>
                                <TableCell className="text-right text-muted-foreground pr-3">
                                  <ChevronRight className="size-3.5 inline-block opacity-60" />
                                </TableCell>
                              </TableRow>
                            );
                          })}
                      </Fragment>
                    );
                  })
                : jobs.map((job) => {
                    const kind = kindLabel(job.kind);
                    const displayTitle =
                      job.target_name || fallbackTargetLabel(job);
                    const subtitleParts: string[] = [];
                    if (
                      job.collection_name &&
                      job.collection_name !== displayTitle
                    ) {
                      subtitleParts.push(`Kho: ${job.collection_name}`);
                    }
                    if (job.detail_summary) {
                      subtitleParts.push(job.detail_summary);
                    } else if (job.kind === "turn" && job.turn_no) {
                      subtitleParts.push(`Lượt #${job.turn_no}`);
                    }
                    const superseded = isSupersededIndexJob(job);
                    if (superseded) {
                      subtitleParts.push(
                        "Đã thay thế bởi lượt lập chỉ mục mới hơn",
                      );
                    } else if (job.error_code) {
                      subtitleParts.push(describeErrorCode(job.error_code));
                    }
                    return (
                      <TableRow
                        key={`${job.kind}-${job.id}`}
                        className="cursor-pointer hover:bg-muted/50 transition-colors"
                        onClick={() => void handleOpenJobDetail(job)}
                      >
                        <TableCell className="py-2.5 max-w-[380px]">
                          <div className="min-w-0 space-y-0.5">
                            {job.source_id ? (
                              <Link
                                to="/knowledge/$sourceId"
                                params={{ sourceId: job.source_id }}
                                onClick={(e) => e.stopPropagation()}
                                className="font-medium text-foreground hover:text-primary transition-colors block truncate"
                                title={displayTitle}
                              >
                                {displayTitle}
                              </Link>
                            ) : (
                              <span
                                className="font-medium text-foreground block truncate"
                                title={displayTitle}
                              >
                                {displayTitle}
                              </span>
                            )}
                            {subtitleParts.length > 0 && (
                              <p
                                className={`text-xs truncate ${
                                  job.error_code && !superseded
                                    ? "text-destructive"
                                    : "text-muted-foreground"
                                }`}
                                title={subtitleParts.join(" · ")}
                              >
                                {subtitleParts.join(" · ")}
                              </p>
                            )}
                          </div>
                        </TableCell>
                        <TableCell>
                          <Badge
                            variant="outline"
                            className={`text-xs font-normal whitespace-nowrap ${kind.badgeColor}`}
                          >
                            {kind.label}
                          </Badge>
                        </TableCell>
                        <TableCell>
                          {statusBadge(job.status, job.error_code)}
                        </TableCell>
                        <TableCell className="text-muted-foreground text-xs tabular-nums">
                          <JobProgressDisplay job={job} />
                        </TableCell>
                        <TableCell className="text-muted-foreground text-xs tabular-nums">
                          {formatDate(job.started_at || job.created_at)}
                        </TableCell>
                        <TableCell className="text-right text-muted-foreground text-xs tabular-nums">
                          {formatDuration(
                            job.started_at || job.created_at,
                            job.finished_at,
                            job.status,
                          )}
                        </TableCell>
                        <TableCell className="text-right text-muted-foreground pr-3">
                          <ChevronRight className="size-3.5 inline-block opacity-60" />
                        </TableCell>
                      </TableRow>
                    );
                  })}
            </TableBody>
          </Table>
        )}
      </div>

      {/* Unified Pagination Footer */}
      <DataPagination
        page={page}
        pageSize={pageSize}
        total={totalJobs}
        itemLabel={viewMode === "grouped" ? "đối tượng" : "tác vụ"}
        onPageChange={setPage}
        onPageSizeChange={(nextSize) => {
          setPageSize(nextSize);
          setPage(1);
        }}
      />

      {/* Job Detail Side Sheet */}
      <Sheet
        open={Boolean(selectedJob)}
        onOpenChange={(open) => {
          if (!open) {
            setSelectedJob(null);
            setSelectedJobPasses([]);
          }
        }}
      >
        <SheetContent
          side="right"
          className="w-full sm:max-w-2xl lg:max-w-3xl p-0 flex flex-col"
        >
          {selectedJob &&
            (() => {
              const progressText = formatProgress(selectedJob);
              const durationText = formatDuration(
                selectedJob.started_at || selectedJob.created_at,
                selectedJob.finished_at,
                selectedJob.status,
              );
              const diag = selectedJob.diagnostics;
              const modelName = diag?.model_name || diag?.model || null;
              const providerLabel = diag?.provider_name
                ? modelName &&
                  !diag.provider_name
                    .toLowerCase()
                    .includes(modelName.toLowerCase())
                  ? `${diag.provider_name} (${modelName})`
                  : diag.provider_name
                : modelName;
              const hasFailureDetails = Boolean(
                diag?.error_detail ||
                  (diag?.failed_pages && diag.failed_pages.length > 0) ||
                  (diag?.failed_segments && diag.failed_segments.length > 0) ||
                  (diag?.failed_batches && diag.failed_batches.length > 0),
              );
              const metaBits: Array<{ label: string; value: string }> = [];
              if (progressText !== "—") {
                metaBits.push({ label: "Tiến độ", value: progressText });
              }
              if (durationText !== "—") {
                metaBits.push({ label: "Thời lượng", value: durationText });
              }
              metaBits.push({
                label: "Tạo",
                value: formatDate(selectedJob.created_at),
              });
              if (selectedJob.finished_at) {
                metaBits.push({
                  label: "Xong",
                  value: formatDate(selectedJob.finished_at),
                });
              }
              if (selectedJob.attempts && selectedJob.attempts > 1) {
                metaBits.push({
                  label: "Thử",
                  value: `${selectedJob.attempts} lần`,
                });
              }
              if (selectedJob.usage_tokens) {
                metaBits.push({
                  label: "Token",
                  value: selectedJob.usage_tokens.toLocaleString("vi-VN"),
                });
              }
              if (providerLabel) {
                metaBits.push({ label: "AI", value: providerLabel });
              } else if (diag?.engine) {
                metaBits.push({ label: "OCR", value: diag.engine });
              }
              if (typeof diag?.batches_total === "number") {
                metaBits.push({ label: "Lô", value: `${diag.batches_total}` });
              }

              return (
                <>
                  <SheetHeader className="space-y-2 px-5 py-3.5 pr-12 border-b border-border/60 shrink-0">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge
                          variant="outline"
                          className={`text-xs font-normal ${kindLabel(selectedJob.kind).badgeColor}`}
                        >
                          {kindLabel(selectedJob.kind).label}
                        </Badge>
                        {statusBadge(
                          selectedJob.status,
                          selectedJob.error_code,
                        )}
                        {isLoadingJobDetail && (
                          <Loader2 className="size-3.5 animate-spin text-muted-foreground" />
                        )}
                      </div>
                      <div className="flex items-center gap-1.5">
                        {selectedJob.source_id && (
                          <Button
                            variant="outline"
                            size="sm"
                            className="h-7 gap-1 px-2.5 text-xs"
                            asChild
                          >
                            <Link
                              to="/knowledge/$sourceId"
                              params={{ sourceId: selectedJob.source_id }}
                            >
                              <ExternalLink className="size-3.5" />
                              <span>Mở tài liệu</span>
                            </Link>
                          </Button>
                        )}
                        {selectedJob.recovery_allowed && (
                          <Button
                            type="button"
                            size="sm"
                            className="h-7 gap-1 px-2.5 text-xs"
                            onClick={() => void handleRecoverSelectedJob()}
                            disabled={isRecoveringJob}
                          >
                            {isRecoveringJob ? (
                              <Loader2 className="size-3.5 animate-spin" />
                            ) : (
                              <RotateCcw className="size-3.5" />
                            )}
                            <span>
                              {isRecoveringJob ? "Đang chạy..." : "Chạy lại"}
                            </span>
                          </Button>
                        )}
                      </div>
                    </div>
                    <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                      <SheetTitle className="text-base leading-snug">
                        {selectedJob.target_name ||
                          fallbackTargetLabel(selectedJob)}
                      </SheetTitle>
                      {selectedJob.collection_name && (
                        <SheetDescription className="text-xs">
                          <span className="hidden sm:inline">· </span>Kho:{" "}
                          {selectedJob.collection_name}
                        </SheetDescription>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pt-0.5 text-xs text-muted-foreground">
                      {metaBits.map((bit) => (
                        <span key={bit.label} className="inline-flex gap-1">
                          <span>{bit.label}:</span>
                          <span className="font-medium text-foreground tabular-nums">
                            {bit.value}
                          </span>
                        </span>
                      ))}
                    </div>
                  </SheetHeader>

                  <div className="flex flex-1 min-h-0 flex-col gap-3.5 overflow-y-auto px-5 py-4 text-xs">
                    {/* Error / Superseded explanation block */}
                    {selectedJob.error_code &&
                      (isSupersededIndexJob(selectedJob) ? (
                        <div className="shrink-0 rounded-lg border border-border/60 bg-muted/40 px-3.5 py-2.5 space-y-1">
                          <div className="flex items-center gap-1.5 font-semibold text-foreground">
                            <Info className="size-3.5 shrink-0 text-primary" />
                            <span>
                              Đã thay thế bởi lượt lập chỉ mục mới hơn
                            </span>
                          </div>
                          <p className="text-muted-foreground leading-relaxed">
                            {describeErrorCode(selectedJob.error_code)}
                          </p>
                        </div>
                      ) : (
                        <div className="shrink-0 rounded-lg border border-destructive/30 bg-destructive/10 px-3.5 py-2.5 space-y-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="flex items-center gap-1.5 font-semibold text-destructive">
                              <AlertCircle className="size-3.5 shrink-0" />
                              <span>Tác vụ gặp sự cố</span>
                            </span>
                            <span className="inline-flex items-center gap-1 font-mono text-[11px] text-destructive/80">
                              {selectedJob.error_code}
                              <CopyButton
                                value={selectedJob.error_code}
                                className="size-5"
                              />
                            </span>
                          </div>
                          <p className="text-destructive/90 leading-relaxed">
                            {describeErrorCode(selectedJob.error_code)}
                          </p>
                        </div>
                      ))}

                    {/* Question & Answer content for AI chat turns */}
                    {selectedJob.kind === "turn" &&
                      (selectedJob.question || selectedJob.answer_text) && (
                        <div className="shrink-0 space-y-2.5">
                          {selectedJob.question && (
                            <div className="rounded-lg border border-border/60 bg-muted/30 p-3 space-y-1">
                              <div className="flex items-center justify-between gap-2">
                                <span className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                                  Câu hỏi
                                </span>
                                {selectedJob.turn_no && (
                                  <span className="text-xs text-muted-foreground">
                                    Lượt #{selectedJob.turn_no}
                                  </span>
                                )}
                              </div>
                              <p className="text-xs text-foreground whitespace-pre-wrap leading-relaxed">
                                {selectedJob.question}
                              </p>
                            </div>
                          )}
                          {selectedJob.answer_text && (
                            <div className="rounded-lg border border-primary/20 bg-primary/5 p-3 space-y-1.5">
                              <div className="flex items-center justify-between gap-2">
                                <span className="text-xs font-semibold uppercase tracking-wide text-primary">
                                  Câu trả lời của trợ lý
                                </span>
                                <div className="flex items-center gap-2 text-xs text-muted-foreground">
                                  {selectedJob.answer_status ===
                                    "insufficient_evidence" && (
                                    <Badge
                                      variant="outline"
                                      className="text-xs bg-amber-500/10 text-amber-600 border-amber-500/20"
                                    >
                                      Chưa đủ căn cứ
                                    </Badge>
                                  )}
                                  {typeof selectedJob.sources_count ===
                                    "number" &&
                                    selectedJob.sources_count > 0 && (
                                      <span>
                                        {selectedJob.sources_count} nguồn dẫn
                                        chứng
                                      </span>
                                    )}
                                </div>
                              </div>
                              <div className="text-xs text-foreground whitespace-pre-wrap leading-relaxed max-h-56 overflow-y-auto pr-1">
                                {selectedJob.answer_text}
                              </div>
                            </div>
                          )}
                        </div>
                      )}

                    {/* Privacy fallback note only when turn content is restricted */}
                    {selectedJob.kind === "turn" &&
                      !isLoadingJobDetail &&
                      !selectedJob.question &&
                      !selectedJob.answer_text && (
                        <div className="shrink-0 rounded-md border border-border/60 bg-muted/30 p-2.5 flex items-start gap-2 text-muted-foreground">
                          <Info className="size-3.5 shrink-0 mt-0.5 text-primary" />
                          <p className="leading-relaxed">
                            Chỉ quản trị viên đơn vị hoặc chủ sở hữu cuộc hội
                            thoại mới được xem nội dung chi tiết.
                          </p>
                        </div>
                      )}

                    {/* Multi-pass switcher for merged spelling jobs */}
                    {selectedJobPasses.length > 1 && (
                      <div className="flex flex-wrap items-center gap-2 shrink-0">
                        <span className="text-xs text-muted-foreground">
                          Vòng soát:
                        </span>
                        <div className="inline-flex flex-wrap items-center rounded-lg border border-border/70 bg-muted/35 p-0.5 text-xs">
                          {selectedJobPasses.map((pass) => {
                            const isCurrent = pass.id === selectedJob.id;
                            const dotClass =
                              pass.status === "running"
                                ? "bg-blue-500 animate-pulse"
                                : pass.status === "failed" ||
                                    pass.status === "uncertain"
                                  ? "bg-destructive"
                                  : "bg-emerald-500";
                            const passLabel = pass.pass_number
                              ? `Vòng ${pass.pass_number}`
                              : "Vòng soát";
                            const suggBadge =
                              typeof pass.suggestions_count === "number" &&
                              pass.status === "completed"
                                ? pass.suggestions_count > 0
                                  ? ` (${pass.suggestions_count} gợi ý)`
                                  : " (0 lỗi)"
                                : "";
                            return (
                              <button
                                key={pass.id}
                                type="button"
                                onClick={() =>
                                  void handleOpenJobDetail(
                                    pass,
                                    selectedJobPasses,
                                  )
                                }
                                className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition-colors ${
                                  isCurrent
                                    ? "bg-background font-medium text-foreground shadow-xs"
                                    : "text-muted-foreground hover:text-foreground"
                                }`}
                              >
                                <span
                                  className={`size-1.5 rounded-full ${dotClass}`}
                                />
                                <span>
                                  {passLabel}
                                  {suggBadge}
                                </span>
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    )}

                    {/* Artifact & Log Tab Bar for OCR / Compiler jobs */}
                    {canInspectJobArtifacts(selectedJob) && (
                      <div className="flex items-center shrink-0">
                        <div className="inline-flex items-center rounded-lg border border-border/70 bg-muted/35 p-0.5 text-xs">
                          <button
                            type="button"
                            onClick={() => setDrawerTab("logs")}
                            className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition-colors ${
                              drawerTab === "logs"
                                ? "bg-background font-medium text-foreground shadow-xs"
                                : "text-muted-foreground hover:text-foreground"
                            }`}
                          >
                            <Activity className="size-3.5" />
                            <span>Nhật ký</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => setDrawerTab("markdown")}
                            className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition-colors ${
                              drawerTab === "markdown"
                                ? "bg-background font-medium text-foreground shadow-xs"
                                : "text-muted-foreground hover:text-foreground"
                            }`}
                          >
                            <FileText className="size-3.5" />
                            <span>Markdown</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => setDrawerTab("json")}
                            className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition-colors ${
                              drawerTab === "json"
                                ? "bg-background font-medium text-foreground shadow-xs"
                                : "text-muted-foreground hover:text-foreground"
                            }`}
                          >
                            <FileJson className="size-3.5" />
                            <span>JSON</span>
                          </button>
                        </div>
                      </div>
                    )}

                    {/* Primary Panel: Live Log / Lazy-loaded Markdown / Lazy-loaded JSON */}
                    {effectiveWorkspaceId &&
                      (drawerTab === "logs" ||
                      !canInspectJobArtifacts(selectedJob) ? (
                        <JobLiveLogPanel
                          key={`${selectedJob.kind}:${selectedJob.id}`}
                          workspaceId={effectiveWorkspaceId}
                          kind={selectedJob.kind}
                          jobId={selectedJob.id}
                          onStatusUpdate={(update) => {
                            setSelectedJob((prev) =>
                              prev && prev.id === selectedJob.id
                                ? {
                                    ...prev,
                                    status: update.status,
                                    progress_done:
                                      update.progress_done ??
                                      prev.progress_done,
                                    progress_total:
                                      update.progress_total ??
                                      prev.progress_total,
                                    error_code:
                                      update.error_code !== undefined
                                        ? update.error_code
                                        : prev.error_code,
                                  }
                                : prev,
                            );
                            if (update.done) {
                              void refetchJobs();
                              void refetchSummary();
                            }
                          }}
                        />
                      ) : (
                        <JobArtifactViewer
                          key={`${selectedJob.kind}:${selectedJob.id}:${drawerTab}`}
                          workspaceId={effectiveWorkspaceId}
                          job={selectedJob}
                          format={drawerTab}
                        />
                      ))}

                    {/* Detailed failure breakdowns (only shown when failures exist) */}
                    {hasFailureDetails && diag && (
                      <div className="shrink-0 rounded-md border border-destructive/25 bg-destructive/5 p-3 space-y-1.5">
                        {diag.error_detail && (
                          <div>
                            <span className="text-muted-foreground block mb-0.5">
                              Chi tiết lỗi ghi nhận:
                            </span>
                            <p className="font-mono text-destructive break-words whitespace-pre-wrap">
                              {diag.error_detail}
                            </p>
                          </div>
                        )}
                        {diag.failed_pages && diag.failed_pages.length > 0 && (
                          <div>
                            <span className="text-muted-foreground block mb-0.5">
                              Trang lỗi ({diag.failed_pages.length}):
                            </span>
                            <p className="font-mono text-destructive break-words">
                              {diag.failed_pages
                                .map(
                                  (p) =>
                                    `Trang ${p.page}: ${p.error_code || p.status}`,
                                )
                                .join(" · ")}
                            </p>
                          </div>
                        )}
                        {diag.failed_segments &&
                          diag.failed_segments.length > 0 && (
                            <div>
                              <span className="text-muted-foreground block mb-0.5">
                                Phân đoạn lỗi ({diag.failed_segments.length}):
                              </span>
                              <p className="font-mono text-destructive break-words">
                                {diag.failed_segments
                                  .map(
                                    (s) =>
                                      `Đoạn #${s.segment_index}: ${s.error_code || s.status}`,
                                  )
                                  .join(" · ")}
                              </p>
                            </div>
                          )}
                        {diag.failed_batches &&
                          diag.failed_batches.length > 0 && (
                            <div>
                              <span className="text-muted-foreground block mb-0.5">
                                Lô soát lỗi ({diag.failed_batches.length}):
                              </span>
                              <p className="font-mono text-destructive break-words">
                                {diag.failed_batches
                                  .map(
                                    (b) =>
                                      `${b.id}: ${b.error_code || b.status}${b.units ? ` (${b.units} đoạn)` : ""}`,
                                  )
                                  .join(" · ")}
                              </p>
                            </div>
                          )}
                      </div>
                    )}
                  </div>

                  {/* Quiet single-line footer with reference ID */}
                  <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 border-t border-border/60 px-5 py-2 text-[11px] text-muted-foreground font-mono">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span className="truncate">ID: {selectedJob.id}</span>
                      <CopyButton value={selectedJob.id} className="size-5" />
                    </div>
                    {selectedJob.compilation_run_id &&
                      selectedJob.compilation_run_id !== selectedJob.id && (
                        <div className="flex items-center gap-1.5 min-w-0">
                          <span className="truncate">
                            Biên dịch: {selectedJob.compilation_run_id}
                          </span>
                          <CopyButton
                            value={selectedJob.compilation_run_id}
                            className="size-5"
                          />
                        </div>
                      )}
                  </div>
                </>
              );
            })()}
        </SheetContent>
      </Sheet>

      <ConfirmDialog
        open={clearLogsConfirmOpen}
        onOpenChange={(open) => {
          if (!open && !isClearingLogs) setClearLogsConfirmOpen(false);
        }}
        title="Xóa nhật ký tác vụ đã kết thúc"
        description="Toàn bộ lịch sử tác vụ đã kết thúc sẽ được ẩn khỏi trang này và nhật ký trực tiếp cũ sẽ được dọn sạch. Các tác vụ đang chạy, tài liệu kho tri thức, chỉ mục và lịch sử hội thoại không bị ảnh hưởng."
        confirmLabel="Xóa nhật ký"
        confirmVariant="destructive"
        isLoading={isClearingLogs}
        onConfirm={() => void handleConfirmClearLogs()}
      />
    </div>
  );
}
