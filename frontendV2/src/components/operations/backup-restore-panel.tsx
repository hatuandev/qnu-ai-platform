import {
  AlertCircle,
  AlertTriangle,
  Archive,
  CheckCircle2,
  Clock,
  Database,
  Download,
  FileArchive,
  Loader2,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Upload,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { ApiProblemError } from "@/api/client";
import { useWorkspaceBackupsQuery } from "@/api/operations/queries";
import {
  createWorkspaceBackup,
  downloadSystemBackupExportJob,
  downloadWorkspaceBackup,
  getSystemBackupExportJob,
  getSystemBackupRestoreJob,
  getWorkspaceBackup,
  startSystemBackupExportJob,
  startSystemBackupRestoreJob,
} from "@/api/operations/requests";
import type {
  SystemBackupExportJobStatus,
  SystemBackupRestoreJobStatus,
  SystemBackupRestoreReport,
  SystemBackupTarget,
} from "@/api/operations/types";
import { useWorkspacesQuery } from "@/api/workspaces/queries";
import { CopyButton } from "@/components/admin/copy-button";
import { EmptyState } from "@/components/admin/empty-state";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useUiStore } from "@/lib/ui-store";
import { cn } from "@/lib/utils";

function formatBytes(bytes?: number | null): string {
  if (!bytes || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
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

function formatApiError(err: unknown, fallback: string): string {
  if (err instanceof ApiProblemError) return err.message || fallback;
  if (err instanceof Error && err.message) return err.message;
  return fallback;
}

function backupStatusBadge(status: string) {
  switch (status) {
    case "completed":
      return (
        <Badge
          variant="outline"
          className="bg-emerald-500/10 text-emerald-600 border-emerald-500/20 text-xs gap-1"
        >
          <CheckCircle2 className="size-2.5" />
          <span>Hoàn thành</span>
        </Badge>
      );
    case "running":
      return (
        <Badge
          variant="outline"
          className="bg-blue-500/10 text-blue-600 border-blue-500/20 text-xs gap-1"
        >
          <RefreshCw className="size-2.5 animate-spin" />
          <span>Đang chạy</span>
        </Badge>
      );
    case "queued":
      return (
        <Badge
          variant="outline"
          className="bg-amber-500/10 text-amber-600 border-amber-500/20 text-xs gap-1"
        >
          <Clock className="size-2.5" />
          <span>Chờ xử lý</span>
        </Badge>
      );
    case "failed":
      return (
        <Badge
          variant="outline"
          className="bg-red-500/10 text-red-600 border-red-500/20 text-xs gap-1"
        >
          <AlertCircle className="size-2.5" />
          <span>Thất bại</span>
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

export function BackupRestorePanel() {
  const storeWorkspaceId = useUiStore((s) => s.activeWorkspaceId);
  const { data: workspacesData, isLoading: isLoadingWorkspaces } =
    useWorkspacesQuery();
  const effectiveWorkspaceId = useMemo(() => {
    if (storeWorkspaceId) return storeWorkspaceId;
    return workspacesData?.items?.[0]?.id ?? null;
  }, [storeWorkspaceId, workspacesData]);

  const {
    data: backupsData,
    isLoading: isLoadingBackups,
    refetch: refetchBackups,
    isRefetching: isRefetchingBackups,
  } = useWorkspaceBackupsQuery(effectiveWorkspaceId, { limit: 50 });
  const backups = backupsData?.items ?? [];

  // System backup & restore states
  const [backupTarget, setBackupTarget] = useState<SystemBackupTarget>("all");
  const [isExportingSystem, setIsExportingSystem] = useState(false);
  const [lastExportSummary, setLastExportSummary] = useState<{
    fileName: string;
    size: number;
  } | null>(null);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [isDraggingFile, setIsDraggingFile] = useState(false);
  const [restoreFile, setRestoreFile] = useState<File | null>(null);
  const [restoreTarget, setRestoreTarget] = useState<SystemBackupTarget>("all");
  const [isVerifyingRestore, setIsVerifyingRestore] = useState(false);
  const [restorePreview, setRestorePreview] =
    useState<SystemBackupRestoreReport | null>(null);
  const [restoreError, setRestoreError] = useState<string | null>(null);
  const [confirmRestoreOpen, setConfirmRestoreOpen] = useState(false);
  const [isRestoring, setIsRestoring] = useState(false);
  const [restoreResult, setRestoreResult] =
    useState<SystemBackupRestoreReport | null>(null);

  // Workspace evidence backup states
  const [isCreatingEvidenceBackup, setIsCreatingEvidenceBackup] =
    useState(false);
  const [evidenceBackupStatusText, setEvidenceBackupStatusText] = useState<
    string | null
  >(null);
  const [downloadingBackupId, setDownloadingBackupId] = useState<string | null>(
    null,
  );

  const [exportJob, setExportJob] =
    useState<SystemBackupExportJobStatus | null>(null);
  const [isDownloadingExport, setIsDownloadingExport] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const handleDownloadCompletedExport = async (
    jobId: string,
    fallbackName?: string | null,
  ) => {
    if (isDownloadingExport) return;
    setIsDownloadingExport(true);
    try {
      const result = await downloadSystemBackupExportJob(jobId, fallbackName);
      if (!mountedRef.current) return;
      const fileName =
        result.fileName || fallbackName || "qnu-system-backup.tar.gz";
      setLastExportSummary({ fileName, size: result.size });
      toast.success(`Đã sao lưu và tải về ${fileName}`);
    } catch (err) {
      if (!mountedRef.current) return;
      toast.error(
        formatApiError(err, "Không thể tải tệp sao lưu. Vui lòng thử tải lại."),
      );
    } finally {
      if (mountedRef.current) {
        setIsDownloadingExport(false);
      }
    }
  };

  const handleSystemBackupAndDownload = async () => {
    if (isExportingSystem) return;
    setIsExportingSystem(true);
    setExportError(null);
    setLastExportSummary(null);
    try {
      let current = await startSystemBackupExportJob(backupTarget);
      if (!mountedRef.current) return;
      setExportJob(current);

      while (current.status === "running" && mountedRef.current) {
        await new Promise((resolve) => window.setTimeout(resolve, 900));
        if (!mountedRef.current) return;
        current = await getSystemBackupExportJob(current.job_id);
        if (!mountedRef.current) return;
        setExportJob(current);
      }

      if (!mountedRef.current) return;
      if (current.status === "failed") {
        const msg =
          current.error ||
          current.message ||
          "Không thể tạo bản sao lưu hệ thống. Vui lòng thử lại.";
        setExportError(msg);
        toast.error(msg);
        return;
      }

      if (current.status === "completed") {
        await handleDownloadCompletedExport(current.job_id, current.filename);
      }
    } catch (err) {
      if (!mountedRef.current) return;
      const msg = formatApiError(
        err,
        "Không thể tạo bản sao lưu hệ thống. Vui lòng thử lại.",
      );
      setExportError(msg);
      toast.error(msg);
    } finally {
      if (mountedRef.current) {
        setIsExportingSystem(false);
      }
    }
  };

  const [restoreJob, setRestoreJob] =
    useState<SystemBackupRestoreJobStatus | null>(null);
  const [restorePhaseLabel, setRestorePhaseLabel] = useState<string | null>(
    null,
  );

  const runRestoreJobWithProgress = async (
    file: File,
    opts: { target: SystemBackupTarget; confirm: boolean },
  ): Promise<SystemBackupRestoreReport> => {
    setRestoreJob(null);
    setRestorePhaseLabel(
      `Đang tải tệp lên máy chủ (${formatBytes(file.size)})...`,
    );
    let current = await startSystemBackupRestoreJob(file, opts);
    if (!mountedRef.current) {
      throw new Error("Đã hủy theo dõi khôi phục.");
    }
    setRestorePhaseLabel(null);
    setRestoreJob(current);

    while (current.status === "running" && mountedRef.current) {
      await new Promise((resolve) => window.setTimeout(resolve, 900));
      if (!mountedRef.current) {
        throw new Error("Đã hủy theo dõi khôi phục.");
      }
      current = await getSystemBackupRestoreJob(current.job_id);
      if (!mountedRef.current) {
        throw new Error("Đã hủy theo dõi khôi phục.");
      }
      setRestoreJob(current);
    }

    if (current.status === "failed") {
      throw new Error(
        current.error || current.message || "Khôi phục dữ liệu thất bại.",
      );
    }
    if (!current.report) {
      throw new Error("Máy chủ không trả về báo cáo khôi phục.");
    }
    return current.report;
  };

  const handleSelectRestoreFile = async (file: File | null) => {
    if (!file) return;
    setRestoreFile(file);
    setRestorePreview(null);
    setRestoreResult(null);
    setRestoreError(null);
    setIsVerifyingRestore(true);
    try {
      const preview = await runRestoreJobWithProgress(file, {
        target: restoreTarget,
        confirm: false,
      });
      if (!mountedRef.current) return;
      setRestorePreview(preview);
      toast.success("Tệp sao lưu hợp lệ và đã xác minh toàn vẹn.");
    } catch (err) {
      if (!mountedRef.current) return;
      const msg = formatApiError(err, "Tệp sao lưu không hợp lệ hoặc bị hỏng.");
      setRestoreError(msg);
      toast.error(msg);
    } finally {
      if (mountedRef.current) {
        setIsVerifyingRestore(false);
        setRestorePhaseLabel(null);
      }
    }
  };

  const handleConfirmRestore = async () => {
    if (!restoreFile || isRestoring) return;
    setConfirmRestoreOpen(false);
    setIsRestoring(true);
    setRestoreError(null);
    setRestoreResult(null);
    try {
      const report = await runRestoreJobWithProgress(restoreFile, {
        target: restoreTarget,
        confirm: true,
      });
      if (!mountedRef.current) return;
      setRestoreResult(report);
      toast.success("Khôi phục dữ liệu hệ thống thành công.");
      void refetchBackups();
    } catch (err) {
      if (!mountedRef.current) return;
      const msg = formatApiError(
        err,
        "Khôi phục dữ liệu thất bại. Vui lòng kiểm tra log máy chủ.",
      );
      setRestoreError(msg);
      toast.error(msg);
    } finally {
      if (mountedRef.current) {
        setIsRestoring(false);
        setRestorePhaseLabel(null);
      }
    }
  };

  const handleDownloadEvidenceBackup = async (backupId: string) => {
    if (!effectiveWorkspaceId || downloadingBackupId) return;
    setDownloadingBackupId(backupId);
    try {
      const res = await downloadWorkspaceBackup(effectiveWorkspaceId, backupId);
      toast.success(`Đã tải về ${res.fileName || `${backupId}.zip`}`);
    } catch (err) {
      toast.error(formatApiError(err, "Không thể tải tệp sao lưu bằng chứng."));
    } finally {
      setDownloadingBackupId(null);
    }
  };

  const handleCreateAndDownloadEvidenceBackup = async () => {
    if (!effectiveWorkspaceId || isCreatingEvidenceBackup) return;
    setIsCreatingEvidenceBackup(true);
    setEvidenceBackupStatusText("Đang khởi tạo tác vụ sao lưu...");
    try {
      const created = await createWorkspaceBackup(effectiveWorkspaceId, {
        retention_days: 30,
      });
      void refetchBackups();

      const deadline = Date.now() + 90_000;
      let current = created;
      while (
        current.status !== "completed" &&
        current.status !== "failed" &&
        current.status !== "uncertain" &&
        Date.now() < deadline
      ) {
        setEvidenceBackupStatusText(
          current.status === "running"
            ? "Đang đóng gói tài liệu & bằng chứng..."
            : "Đang chờ worker xử lý...",
        );
        await new Promise((resolve) => setTimeout(resolve, 1500));
        current = await getWorkspaceBackup(effectiveWorkspaceId, created.id);
      }

      void refetchBackups();
      if (current.status === "completed") {
        setEvidenceBackupStatusText("Đang tải tệp nén về máy...");
        const res = await downloadWorkspaceBackup(
          effectiveWorkspaceId,
          current.id,
        );
        toast.success(
          `Đã tạo và tải về gói bằng chứng ${res.fileName || `${current.id}.zip`}`,
        );
      } else if (
        current.status === "failed" ||
        current.status === "uncertain"
      ) {
        toast.error(
          "Tác vụ sao lưu bằng chứng thất bại. Vui lòng kiểm tra trạng thái worker.",
        );
      } else {
        toast.info(
          "Bản sao lưu đang tiếp tục chạy nền. Bạn có thể bấm Tải về trong bảng khi hoàn tất.",
        );
      }
    } catch (err) {
      toast.error(
        formatApiError(err, "Không thể tạo bản sao lưu bằng chứng đơn vị."),
      );
    } finally {
      setIsCreatingEvidenceBackup(false);
      setEvidenceBackupStatusText(null);
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-base font-semibold text-foreground">
          Sao lưu & Khôi phục dữ liệu
        </h2>
        <p className="text-xs text-muted-foreground mt-0.5">
          Tạo bản sao lưu hệ thống, lưu trữ gói bằng chứng đơn vị hoặc khôi phục
          từ tệp đã kiểm chứng.
        </p>
      </div>

      {/* 1. System Backup — Full-width single-row control bar */}
      <Card className="border-border/70 bg-card shadow-2xs">
        <CardContent className="p-5 space-y-4">
          <div className="flex items-start gap-3">
            <div className="rounded-lg bg-primary/10 p-2 text-primary shrink-0 mt-0.5">
              <Database className="size-4" />
            </div>
            <div className="min-w-0 space-y-0.5">
              <h3 className="text-sm font-semibold text-foreground">
                Sao lưu hệ thống
              </h3>
              <p className="text-xs text-muted-foreground">
                Đóng gói toàn bộ cơ sở dữ liệu PostgreSQL, chỉ mục vector Qdrant
                và kho tệp S3/MinIO kèm mã kiểm chứng SHA-256.
              </p>
            </div>
          </div>

          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pt-1 border-t border-border/50">
            <fieldset
              aria-label="Phạm vi sao lưu hệ thống"
              className="inline-flex flex-wrap items-center rounded-lg border border-border/60 bg-muted/50 p-1 w-fit"
            >
              {(
                [
                  { value: "all", label: "Toàn bộ" },
                  { value: "postgres", label: "PostgreSQL" },
                  { value: "qdrant", label: "Qdrant" },
                  { value: "storage", label: "Tệp lưu trữ" },
                ] as const
              ).map((opt) => {
                const active = backupTarget === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    aria-pressed={active}
                    onClick={() => setBackupTarget(opt.value)}
                    disabled={isExportingSystem}
                    className={cn(
                      "rounded-md px-3 py-1.5 text-xs transition-colors cursor-pointer disabled:opacity-50",
                      active
                        ? "bg-background text-foreground font-medium shadow-2xs"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </fieldset>

            <Button
              type="button"
              size="sm"
              className="h-9 gap-2 text-xs px-4 shrink-0"
              onClick={handleSystemBackupAndDownload}
              disabled={isExportingSystem}
            >
              {isExportingSystem ? (
                <>
                  <Loader2 className="size-3.5 animate-spin" />
                  <span>
                    {isDownloadingExport
                      ? "Đang tải tệp xuống..."
                      : `Đang sao lưu (${exportJob?.percent ?? 0}%)...`}
                  </span>
                </>
              ) : (
                <>
                  <Download className="size-3.5" />
                  <span>Sao lưu & Tải ngay</span>
                </>
              )}
            </Button>
          </div>

          {exportJob &&
            (isExportingSystem || exportJob.status === "running") && (
              <div className="space-y-1.5 rounded-lg border border-border/60 bg-muted/30 px-3.5 py-2.5">
                <div className="flex items-center justify-between gap-3 text-xs">
                  <span className="text-foreground font-medium truncate">
                    {isDownloadingExport
                      ? "Đóng gói xong · Đang tải tệp về máy..."
                      : exportJob.message}
                  </span>
                  <span className="font-semibold tabular-nums text-primary shrink-0">
                    {exportJob.percent}%
                  </span>
                </div>
                <div className="h-2 w-full rounded-full bg-muted overflow-hidden">
                  <div
                    className="h-full rounded-full bg-primary transition-all duration-300"
                    style={{
                      width: `${Math.max(2, Math.min(100, exportJob.percent))}%`,
                    }}
                  />
                </div>
              </div>
            )}

          {exportError && !isExportingSystem && (
            <div className="rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive flex items-center gap-2">
              <AlertCircle className="size-4 shrink-0" />
              <span className="min-w-0 break-words">{exportError}</span>
            </div>
          )}

          {lastExportSummary && !isExportingSystem && (
            <div className="rounded-lg border border-emerald-500/25 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-400 flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 min-w-0">
                <CheckCircle2 className="size-4 shrink-0" />
                <span className="truncate">
                  Đã tải xuống{" "}
                  <strong className="font-medium">
                    {lastExportSummary.fileName}
                  </strong>{" "}
                  ({formatBytes(lastExportSummary.size)})
                </span>
              </div>
              {exportJob?.status === "completed" && (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="h-7 px-2 text-xs shrink-0"
                  disabled={isDownloadingExport}
                  onClick={() =>
                    void handleDownloadCompletedExport(
                      exportJob.job_id,
                      exportJob.filename,
                    )
                  }
                >
                  <Download className="size-3.5 mr-1" />
                  Tải lại
                </Button>
              )}
            </div>
          )}
        </CardContent>
      </Card>

      {/* 2. Workspace Evidence Backups — Flat header + table */}
      <section className="space-y-3">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div className="min-w-0 space-y-0.5">
            <h3 className="text-sm font-semibold text-foreground flex items-center gap-2">
              <Archive className="size-4 text-primary shrink-0" />
              <span>Gói bằng chứng đơn vị</span>
            </h3>
            <p className="text-xs text-muted-foreground">
              Lưu trữ tài liệu gốc, bản OCR và lịch sử rà soát của đơn vị hiện
              tại.
            </p>
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-8 text-muted-foreground hover:text-foreground"
              title="Làm mới danh sách"
              aria-label="Làm mới danh sách"
              onClick={() => void refetchBackups()}
              disabled={isRefetchingBackups}
            >
              <RefreshCw
                className={cn(
                  "size-3.5",
                  isRefetchingBackups && "animate-spin",
                )}
              />
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-8 gap-1.5 text-xs shrink-0"
              onClick={handleCreateAndDownloadEvidenceBackup}
              disabled={!effectiveWorkspaceId || isCreatingEvidenceBackup}
            >
              {isCreatingEvidenceBackup ? (
                <>
                  <Loader2 className="size-3.5 animate-spin" />
                  <span>
                    {evidenceBackupStatusText || "Đang tạo gói bằng chứng..."}
                  </span>
                </>
              ) : (
                <>
                  <Download className="size-3.5" />
                  <span>Tạo gói bằng chứng</span>
                </>
              )}
            </Button>
          </div>
        </div>

        <div className="rounded-xl border border-border/70 bg-card overflow-hidden shadow-2xs">
          {isLoadingBackups || isLoadingWorkspaces ? (
            <div className="py-10 text-center text-xs text-muted-foreground">
              <RefreshCw className="size-4 animate-spin mx-auto mb-2 text-primary" />
              <span>Đang tải danh sách gói bằng chứng...</span>
            </div>
          ) : backups.length === 0 ? (
            <EmptyState
              icon={Archive}
              title="Chưa có gói bằng chứng nào"
              description="Bấm Tạo gói bằng chứng để đóng gói và tải xuống bản lưu trữ cho đơn vị."
              className="py-8"
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="h-10 text-xs">
                  <TableHead className="w-[180px]">Thời gian tạo</TableHead>
                  <TableHead className="w-[120px]">Trạng thái</TableHead>
                  <TableHead className="w-[110px]">Dung lượng</TableHead>
                  <TableHead>Mã kiểm chứng SHA-256</TableHead>
                  <TableHead className="w-[80px] text-right">Tải về</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {backups.map((bak) => (
                  <TableRow key={bak.id} className="h-11 text-xs">
                    <TableCell className="text-foreground text-xs">
                      {formatDate(bak.created_at)}
                    </TableCell>
                    <TableCell>{backupStatusBadge(bak.status)}</TableCell>
                    <TableCell className="text-muted-foreground text-xs font-mono">
                      {formatBytes(bak.size_bytes)}
                    </TableCell>
                    <TableCell className="text-muted-foreground font-mono text-xs">
                      {bak.sha256 ? (
                        <div className="flex items-center gap-1">
                          <span
                            className="truncate max-w-[180px]"
                            title={bak.sha256}
                          >
                            {bak.sha256}
                          </span>
                          <CopyButton value={bak.sha256} className="size-6" />
                        </div>
                      ) : (
                        "—"
                      )}
                    </TableCell>
                    <TableCell className="text-right">
                      {bak.status === "completed" && effectiveWorkspaceId ? (
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="size-7 p-0"
                          title="Tải tệp nén an toàn"
                          disabled={downloadingBackupId === bak.id}
                          onClick={() =>
                            void handleDownloadEvidenceBackup(bak.id)
                          }
                        >
                          {downloadingBackupId === bak.id ? (
                            <Loader2 className="size-3.5 animate-spin text-primary" />
                          ) : (
                            <Download className="size-3.5 text-muted-foreground hover:text-foreground" />
                          )}
                        </Button>
                      ) : (
                        <span className="text-muted-foreground text-xs">—</span>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </div>
      </section>

      {/* 3. Restore Zone — Clearly separated high-impact action */}
      <Card className="border-amber-500/35 bg-card shadow-2xs">
        <CardContent className="p-5 space-y-4">
          <div className="flex items-start justify-between gap-3">
            <div className="flex items-start gap-3 min-w-0">
              <div className="rounded-lg bg-amber-500/10 p-2 text-amber-600 dark:text-amber-400 shrink-0 mt-0.5">
                <RotateCcw className="size-4" />
              </div>
              <div className="min-w-0 space-y-0.5">
                <h3 className="text-sm font-semibold text-foreground">
                  Khôi phục từ tệp sao lưu
                </h3>
                <p className="text-xs text-muted-foreground">
                  Tải tệp sao lưu lên để kiểm tra toàn vẹn SHA-256 trước khi ghi
                  đè dữ liệu hệ thống hiện tại.
                </p>
              </div>
            </div>
            <Badge
              variant="outline"
              className="border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-400 text-xs gap-1 shrink-0"
            >
              <AlertTriangle className="size-3" />
              <span>Ghi đè dữ liệu</span>
            </Badge>
          </div>

          <input
            ref={fileInputRef}
            type="file"
            accept=".tar.gz,.tgz,.gz,.dump"
            className="hidden"
            onChange={(e) => {
              const selected = e.target.files?.[0] ?? null;
              void handleSelectRestoreFile(selected);
              e.target.value = "";
            }}
          />

          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            onDragOver={(e) => {
              e.preventDefault();
              setIsDraggingFile(true);
            }}
            onDragLeave={() => setIsDraggingFile(false)}
            onDrop={(e) => {
              e.preventDefault();
              setIsDraggingFile(false);
              const dropped = e.dataTransfer.files?.[0] ?? null;
              void handleSelectRestoreFile(dropped);
            }}
            disabled={isVerifyingRestore || isRestoring}
            className={cn(
              "w-full rounded-xl border border-dashed px-4 py-4 text-left transition-colors flex items-center gap-3.5 cursor-pointer disabled:opacity-60",
              isDraggingFile
                ? "border-primary bg-primary/5"
                : "border-border hover:border-primary/50 hover:bg-muted/40",
            )}
          >
            <div className="rounded-lg bg-muted p-2.5 text-primary shrink-0">
              {isVerifyingRestore ? (
                <Loader2 className="size-4 animate-spin" />
              ) : restoreFile ? (
                <FileArchive className="size-4" />
              ) : (
                <Upload className="size-4" />
              )}
            </div>
            <div className="min-w-0 flex-1 space-y-0.5">
              <p className="text-xs font-medium text-foreground truncate">
                {isVerifyingRestore
                  ? "Đang kiểm tra tính toàn vẹn tệp sao lưu..."
                  : restoreFile
                    ? `${restoreFile.name} (${formatBytes(restoreFile.size)})`
                    : "Chọn tệp sao lưu hoặc kéo thả vào đây"}
              </p>
              <p className="text-xs text-muted-foreground">
                Hỗ trợ gói hệ thống (.tar.gz) hoặc bản xuất PostgreSQL (.dump)
              </p>
            </div>
          </button>

          {(isVerifyingRestore || isRestoring) && (
            <div className="space-y-1.5 rounded-lg border border-amber-500/30 bg-amber-500/5 px-3.5 py-2.5">
              <div className="flex items-center justify-between gap-3 text-xs">
                <span className="text-foreground font-medium truncate flex items-center gap-1.5">
                  <Loader2 className="size-3.5 animate-spin text-amber-600 dark:text-amber-400 shrink-0" />
                  <span className="truncate">
                    {restorePhaseLabel ||
                      restoreJob?.message ||
                      (isRestoring
                        ? "Đang khôi phục dữ liệu hệ thống..."
                        : "Đang kiểm tra tính toàn vẹn tệp sao lưu...")}
                  </span>
                </span>
                <span className="font-semibold tabular-nums text-amber-700 dark:text-amber-400 shrink-0">
                  {restorePhaseLabel
                    ? "Đang tải lên"
                    : `${restoreJob?.percent ?? 0}%`}
                </span>
              </div>
              <div className="h-2 w-full rounded-full bg-muted overflow-hidden">
                <div
                  className={cn(
                    "h-full rounded-full bg-amber-500 transition-all duration-300",
                    restorePhaseLabel && "animate-pulse",
                  )}
                  style={{
                    width: restorePhaseLabel
                      ? "18%"
                      : `${Math.max(2, Math.min(100, restoreJob?.percent ?? 0))}%`,
                  }}
                />
              </div>
            </div>
          )}

          {restoreError && (
            <div className="rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-2.5 text-xs text-destructive flex items-start gap-2">
              <AlertCircle className="size-4 shrink-0 mt-0.5" />
              <span>{restoreError}</span>
            </div>
          )}

          {restorePreview && (
            <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-4 space-y-3 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-medium text-emerald-700 dark:text-emerald-400 flex items-center gap-1.5">
                  <ShieldCheck className="size-4" />
                  <span>Đã xác minh toàn vẹn tệp sao lưu</span>
                </span>
                <Badge variant="outline" className="text-xs">
                  {restorePreview.format === "pg_dump_custom"
                    ? "PostgreSQL Dump"
                    : restorePreview.format === "postgres_native_tar_gz"
                      ? "PostgreSQL Archive"
                      : "Gói Hệ thống"}
                </Badge>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-5 gap-3 rounded-lg bg-background/70 border border-border/50 px-3 py-2.5">
                <div className="space-y-0.5">
                  <p className="text-xs text-muted-foreground">Bảng dữ liệu</p>
                  <p className="text-xs font-semibold text-foreground">
                    {restorePreview.postgres_tables ?? "—"}
                  </p>
                </div>
                <div className="space-y-0.5">
                  <p className="text-xs text-muted-foreground">Tổng số dòng</p>
                  <p className="text-xs font-semibold text-foreground">
                    {restorePreview.postgres_rows?.toLocaleString("vi-VN") ??
                      "—"}
                  </p>
                </div>
                <div className="space-y-0.5">
                  <p className="text-xs text-muted-foreground">
                    Tập vector Qdrant
                  </p>
                  <p className="text-xs font-semibold text-foreground">
                    {restorePreview.qdrant_collections.length}
                  </p>
                </div>
                <div className="space-y-0.5">
                  <p className="text-xs text-muted-foreground">Tệp lưu trữ</p>
                  <p className="text-xs font-semibold text-foreground">
                    {restorePreview.storage_objects
                      ? `${restorePreview.storage_objects.toLocaleString("vi-VN")} (${formatBytes(restorePreview.storage_bytes)})`
                      : "0"}
                  </p>
                </div>
                <div className="space-y-0.5 min-w-0">
                  <p className="text-xs text-muted-foreground">SHA-256</p>
                  <p
                    className="text-xs font-mono font-semibold text-foreground truncate"
                    title={restorePreview.sha256}
                  >
                    {restorePreview.sha256.slice(0, 12)}…
                  </p>
                </div>
              </div>

              <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pt-1">
                <fieldset
                  aria-label="Phạm vi khôi phục"
                  className="inline-flex flex-wrap items-center rounded-lg border border-border/60 bg-background p-1 w-fit"
                >
                  {(
                    [
                      { value: "all", label: "Toàn bộ" },
                      { value: "postgres", label: "PostgreSQL" },
                      { value: "qdrant", label: "Qdrant" },
                      { value: "storage", label: "Tệp lưu trữ" },
                    ] as const
                  ).map((opt) => {
                    const active = restoreTarget === opt.value;
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        aria-pressed={active}
                        onClick={() => setRestoreTarget(opt.value)}
                        disabled={isRestoring}
                        className={cn(
                          "rounded-md px-3 py-1 text-xs transition-colors cursor-pointer disabled:opacity-50",
                          active
                            ? "bg-muted text-foreground font-medium shadow-2xs"
                            : "text-muted-foreground hover:text-foreground",
                        )}
                      >
                        {opt.label}
                      </button>
                    );
                  })}
                </fieldset>

                <Button
                  type="button"
                  variant="destructive"
                  size="sm"
                  className="h-8 gap-1.5 text-xs shrink-0"
                  onClick={() => setConfirmRestoreOpen(true)}
                  disabled={isRestoring}
                >
                  <RotateCcw className="size-3.5" />
                  <span>Khôi phục dữ liệu</span>
                </Button>
              </div>
            </div>
          )}

          {restoreResult && (
            <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2.5 text-xs text-emerald-700 dark:text-emerald-400 flex items-start gap-2">
              <CheckCircle2 className="size-4 shrink-0 mt-0.5" />
              <div className="space-y-0.5">
                <p className="font-medium">Khôi phục hoàn tất</p>
                <p className="text-xs opacity-90">
                  {[
                    restoreResult.targets?.postgres
                      ? `PostgreSQL: ${restoreResult.targets.postgres.table_count ?? "đầy đủ"} bảng`
                      : null,
                    restoreResult.targets?.qdrant
                      ? `Qdrant: ${restoreResult.targets.qdrant.length} tập vector`
                      : null,
                    restoreResult.targets?.storage
                      ? `Tệp lưu trữ: ${(restoreResult.targets.storage.object_count ?? 0).toLocaleString("vi-VN")} tệp`
                      : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Confirmation Dialog for Destructive Restore */}
      <Dialog open={confirmRestoreOpen} onOpenChange={setConfirmRestoreOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Xác nhận khôi phục dữ liệu hệ thống</DialogTitle>
            <DialogDescription>
              Thao tác này sẽ ghi đè dữ liệu hiện tại bằng nội dung từ tệp{" "}
              <strong className="text-foreground">{restoreFile?.name}</strong>{" "}
              (phạm vi:{" "}
              <strong className="text-foreground">
                {restoreTarget === "all"
                  ? "Toàn bộ (PostgreSQL, Qdrant & Tệp lưu trữ)"
                  : restoreTarget === "postgres"
                    ? "Chỉ PostgreSQL"
                    : restoreTarget === "qdrant"
                      ? "Chỉ Qdrant"
                      : "Chỉ Tệp lưu trữ (S3/MinIO)"}
              </strong>
              ). Hãy chắc chắn bạn đã sao lưu bản hiện tại trước khi tiếp tục.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              onClick={() => setConfirmRestoreOpen(false)}
              disabled={isRestoring}
            >
              Hủy
            </Button>
            <Button
              type="button"
              variant="destructive"
              onClick={() => void handleConfirmRestore()}
              disabled={isRestoring}
              className="gap-1.5"
            >
              {isRestoring ? (
                <>
                  <Loader2 className="size-3.5 animate-spin" />
                  <span>Đang khôi phục...</span>
                </>
              ) : (
                <>
                  <RotateCcw className="size-3.5" />
                  <span>Xác nhận khôi phục</span>
                </>
              )}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
