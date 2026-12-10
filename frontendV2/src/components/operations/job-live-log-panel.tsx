import {
  Bot,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  Download,
  Loader2,
  Radio,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import {
  downloadSingleJobLog,
  getJobLogsSnapshot,
  streamJobLogs,
} from "@/api/operations/requests";
import type {
  JobLogEntry,
  JobLogLevel,
  JobLogsSnapshotResponse,
} from "@/api/operations/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

interface JobLiveLogPanelProps {
  workspaceId: string;
  kind: string;
  jobId: string;
  onStatusUpdate?: (update: {
    status: string;
    progress_done?: number | null;
    progress_total?: number | null;
    error_code?: string | null;
    done?: boolean;
  }) => void;
}

const LEVEL_STYLES: Record<
  JobLogLevel,
  { badge: string; bar: string; label: string }
> = {
  info: {
    badge: "bg-sky-500/12 text-sky-700 dark:text-sky-300",
    bar: "bg-sky-500/60",
    label: "info",
  },
  success: {
    badge: "bg-emerald-500/12 text-emerald-700 dark:text-emerald-300",
    bar: "bg-emerald-500/70",
    label: "success",
  },
  warn: {
    badge: "bg-amber-500/15 text-amber-700 dark:text-amber-300",
    bar: "bg-amber-500/70",
    label: "warn",
  },
  error: {
    badge: "bg-destructive/12 text-destructive",
    bar: "bg-destructive/75",
    label: "error",
  },
};

function isLogEntry(value: unknown): value is JobLogEntry {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as JobLogEntry).id === "string" &&
    typeof (value as JobLogEntry).message === "string"
  );
}

function isSnapshot(value: unknown): value is JobLogsSnapshotResponse {
  return (
    typeof value === "object" &&
    value !== null &&
    Array.isArray((value as JobLogsSnapshotResponse).entries)
  );
}

function formatShortTime(ts: string): string {
  if (!ts) return "--:--:--";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return "--:--:--";
  return d.toLocaleTimeString("vi-VN", {
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function formatEntryForClipboard(entry: JobLogEntry): string {
  const step = entry.step ? ` [${entry.step}]` : "";
  const meta =
    entry.meta && Object.keys(entry.meta).length > 0
      ? ` | ${JSON.stringify(entry.meta)}`
      : "";
  return `[${entry.ts || "-"}] [${entry.level.toUpperCase()}]${step} ${entry.message}${meta}`;
}

const META_LABELS: Record<string, string> = {
  batch_id: "Mã lô",
  batches: "Số lô",
  channel: "Kênh",
  chunks_done: "Đoạn đã xử lý",
  chunks_total: "Tổng số đoạn",
  generation: "Phiên bản chỉ mục",
  code: "Mã lỗi",
  llm_units: "Đơn vị gửi model",
  models: "Số mô hình",
  page: "Trang",
  public_slug: "Đường dẫn công khai",
  sources_count: "Số nguồn dẫn",
  pct: "Tiến độ (%)",
  prefiltered_units: "Đơn vị lọc sơ bộ",
  total_units: "Tổng đơn vị",
  provider_id: "Nhà cung cấp",
  primary_provider_id: "Mô hình gặp lỗi",
  next_provider_id: "Mô hình dự phòng",
  model_name: "Mô hình",
  status: "Trạng thái",
  checked: "Đã soát",
  total: "Tổng đoạn",
  usage_tokens: "Token",
  total_tokens: "Tổng token",
  elapsed_s: "Thời gian",
  suggestions: "Gợi ý",
  withheld: "Cần dò",
  rejected: "Bị loại",
  rejected_reasons: "Lý do loại",
  rejected_evidence_ids: "Đoạn bị loại",
  missed: "Bỏ sót",
  missed_evidence_ids: "Đoạn bỏ sót",
  evidence_ids: "Mã đoạn",
  context_truncated: "Cắt ngữ cảnh",
  error_code: "Mã lỗi",
  pass_number: "Vòng",
  total_passes: "Tổng vòng",
  pass_name: "Chế độ vòng",
  scope: "Phạm vi",
  prompt_version: "Prompt",
  context_version: "Context",
  document_mode: "Chế độ tài liệu",
  version: "Phiên bản",
  read_count: "Ảnh đã đọc",
  selected: "Ảnh chọn lọc",
  promoted_count: "Thăng hạng",
  skipped_count: "Bỏ qua",
  reason: "Lý do",
  expanded_count: "Đồng thuận mở rộng",
  escalated_count: "Chuyển cần dò",
  page_number: "Trang",
  page_range: "Khoảng trang",
  pages_total: "Tổng trang",
  native_pages: "Trang đọc trực tiếp",
  ocr_pages: "Trang OCR",
  embedded_images: "Ảnh nhúng",
  format: "Định dạng",
  blocks: "Số khối",
  titles: "Tiêu đề",
  paragraphs: "Đoạn văn",
  has_tables: "Có bảng",
  tables_count: "Số bảng",
  table_rows: "Số hàng bảng",
  warnings: "Cảnh báo",
  rotation_deg: "Góc xoay (°)",
  crops: "Vùng ảnh cắt",
  verdict: "Kết quả Vision",
  candidates: "Ứng viên Vision",
  segment_index: "Phân đoạn",
  worker_id: "Worker",
  retrieved: "Đoạn truy xuất",
  reranked: "Rerank",
  citations: "Trích dẫn",
  answer_status: "Trạng thái trả lời",
  latency_ms: "Độ trễ (ms)",
  verification: "Kiểm định trả lời",
  attempts: "Số lần thử",
  attempt: "Lần thử",
  offset: "Vị trí lô",
  size: "Số đoạn",
  exception: "Ngoại lệ",
  degraded: "Tạm hạ ưu tiên",
  width: "Rộng (px)",
  height: "Cao (px)",
  byte_size: "Dung lượng",
  sha256: "SHA-256",
};

function getDisplayMetaEntries(
  meta: Record<string, unknown> | undefined,
): Array<[string, string]> {
  if (!meta) return [];
  const rows: Array<[string, string]> = [];
  for (const [key, raw] of Object.entries(meta)) {
    if (raw === null || raw === undefined || raw === "" || raw === false) {
      continue;
    }
    if (Array.isArray(raw) && raw.length === 0) continue;
    if (
      typeof raw === "object" &&
      !Array.isArray(raw) &&
      Object.keys(raw as Record<string, unknown>).length === 0
    ) {
      continue;
    }
    let formatted: string;
    if (typeof raw === "boolean") {
      formatted = "Có";
    } else if (typeof raw === "number") {
      if (key === "elapsed_s") {
        formatted = `${raw}s`;
      } else if (key === "usage_tokens" || key === "total_tokens") {
        formatted = `${raw.toLocaleString("vi-VN")} tok`;
      } else if (key === "byte_size") {
        formatted = `${(raw / 1024).toFixed(1)} KB`;
      } else {
        formatted = String(raw);
      }
    } else if (Array.isArray(raw)) {
      formatted = raw.map((v) => String(v)).join(", ");
    } else if (typeof raw === "object") {
      formatted = Object.entries(raw as Record<string, unknown>)
        .map(([k, v]) => `${k}: ${String(v)}`)
        .join(", ");
    } else {
      formatted = String(raw);
    }
    rows.push([META_LABELS[key] ?? key, formatted]);
  }
  return rows;
}

export function JobLiveLogPanel({
  workspaceId,
  kind,
  jobId,
  onStatusUpdate,
}: JobLiveLogPanelProps) {
  const [entries, setEntries] = useState<JobLogEntry[]>([]);
  const [isStreaming, setIsStreaming] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [source, setSource] = useState<"redis" | "fallback">("redis");
  const [errorText, setErrorText] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [downloadingFmt, setDownloadingFmt] = useState<"log" | "agent" | null>(
    null,
  );
  const [reloadNonce, setReloadNonce] = useState(0);
  const [levelFilter, setLevelFilter] = useState<"all" | "issues">("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [defaultExpanded, setDefaultExpanded] = useState(true);
  const [rowOverrides, setRowOverrides] = useState<Record<string, boolean>>({});

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const stickToBottomRef = useRef(true);
  const onStatusRef = useRef(onStatusUpdate);
  onStatusRef.current = onStatusUpdate;

  const appendUnique = useCallback((incoming: JobLogEntry) => {
    setEntries((prev) => {
      if (prev.some((item) => item.id === incoming.id)) return prev;
      const next = [...prev, incoming];
      return next.length > 300 ? next.slice(next.length - 300) : next;
    });
  }, []);

  useEffect(() => {
    if (reloadNonce < 0) return;
    const controller = new AbortController();
    let cancelled = false;
    setIsLoading(true);
    setErrorText(null);
    setEntries([]);
    setDefaultExpanded(true);
    setRowOverrides({});
    setLevelFilter("all");
    setSearchQuery("");
    stickToBottomRef.current = true;

    const run = async () => {
      try {
        setIsStreaming(true);
        await streamJobLogs(workspaceId, kind, jobId, {
          signal: controller.signal,
          onEvent: (event, data) => {
            if (cancelled) return;
            if (event === "snapshot" && isSnapshot(data)) {
              setEntries(data.entries);
              setSource(data.source);
              setIsLoading(false);
              setIsStreaming(Boolean(data.live));
              return;
            }
            if (event === "log" && isLogEntry(data)) {
              setSource("redis");
              setIsLoading(false);
              appendUnique(data);
              return;
            }
            if (
              (event === "status" || event === "done") &&
              typeof data === "object" &&
              data !== null
            ) {
              const payload = data as {
                status?: string;
                progress_done?: number | null;
                progress_total?: number | null;
                error_code?: string | null;
              };
              if (event === "done") {
                setIsStreaming(false);
                setIsLoading(false);
              }
              if (payload.status) {
                onStatusRef.current?.({
                  status: payload.status,
                  progress_done: payload.progress_done,
                  progress_total: payload.progress_total,
                  error_code: payload.error_code,
                  done: event === "done",
                });
              }
            }
          },
        });
        if (!cancelled) {
          setIsStreaming(false);
          setIsLoading(false);
        }
      } catch {
        if (cancelled || controller.signal.aborted) return;
        setIsStreaming(false);
        try {
          const snap = await getJobLogsSnapshot(workspaceId, kind, jobId, {
            signal: controller.signal,
          });
          if (!cancelled) {
            setEntries(snap.entries);
            setSource(snap.source);
            setIsLoading(false);
          }
        } catch (err) {
          if (!cancelled && !controller.signal.aborted) {
            setIsLoading(false);
            setErrorText(
              err instanceof Error
                ? err.message
                : "Không tải được nhật ký xử lý của tác vụ này.",
            );
          }
        }
      }
    };

    void run();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [workspaceId, kind, jobId, appendUnique, reloadNonce]);

  const entryCount = entries.length;
  useEffect(() => {
    const el = scrollRef.current;
    if (!el || entryCount === 0 || !stickToBottomRef.current) return;
    el.scrollTop = el.scrollHeight;
  }, [entryCount]);

  const handleScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    stickToBottomRef.current =
      el.scrollHeight - el.scrollTop - el.clientHeight < 28;
  };

  const issueCount = useMemo(
    () =>
      entries.filter((e) => e.level === "warn" || e.level === "error").length,
    [entries],
  );

  const filteredEntries = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return entries.filter((entry) => {
      if (
        levelFilter === "issues" &&
        entry.level !== "warn" &&
        entry.level !== "error"
      ) {
        return false;
      }
      if (!q) return true;
      if (entry.message.toLowerCase().includes(q)) return true;
      if (entry.step?.toLowerCase().includes(q)) return true;
      if (entry.meta && JSON.stringify(entry.meta).toLowerCase().includes(q)) {
        return true;
      }
      return false;
    });
  }, [entries, levelFilter, searchQuery]);

  const hasAnyMeta = useMemo(
    () => entries.some((e) => getDisplayMetaEntries(e.meta).length > 0),
    [entries],
  );

  const toggleExpand = (id: string) => {
    setRowOverrides((prev) => {
      const current = prev[id] ?? defaultExpanded;
      return { ...prev, [id]: !current };
    });
  };

  const toggleExpandAll = () => {
    setDefaultExpanded((prev) => !prev);
    setRowOverrides({});
  };

  const handleCopy = async () => {
    const target = filteredEntries.length > 0 ? filteredEntries : entries;
    if (target.length === 0) return;
    const text = target.map(formatEntryForClipboard).join("\n");
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      toast.success(
        target.length < entries.length
          ? `Đã sao chép ${target.length}/${entries.length} dòng log đang lọc.`
          : "Đã sao chép nhật ký xử lý.",
      );
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      toast.error("Không sao chép được vào bộ nhớ tạm.");
    }
  };

  const handleDownload = async (format: "log" | "agent") => {
    setDownloadingFmt(format);
    try {
      await downloadSingleJobLog(workspaceId, kind, jobId, format);
      toast.success(
        format === "agent"
          ? "Đã tải báo cáo log chuẩn cho AI Agent (.md)."
          : "Đã tải file log tác vụ (.log).",
      );
    } catch (err) {
      toast.error(
        err instanceof Error ? err.message : "Không tải được file log.",
      );
    } finally {
      setDownloadingFmt(null);
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2 shrink-0">
        <div className="flex items-center gap-2">
          <span className="text-xs font-semibold text-foreground">
            Nhật ký xử lý
          </span>
          <Badge variant="outline" className="h-5 px-1.5 font-mono text-[11px]">
            {entries.length} dòng
          </Badge>
          {isStreaming ? (
            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/12 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-300">
              <Radio className="size-3 animate-pulse" />
              Trực tiếp
            </span>
          ) : (
            source === "fallback" &&
            entries.length > 0 && (
              <span className="text-[11px] text-muted-foreground">
                Tóm tắt từ DB
              </span>
            )
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 px-2 text-xs"
            onClick={() => setReloadNonce((n) => n + 1)}
            disabled={isLoading}
            title="Tải lại luồng nhật ký"
          >
            <RefreshCw
              className={cn("size-3.5", isLoading && "animate-spin")}
            />
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 gap-1 px-2 text-xs"
            onClick={() => void handleCopy()}
            disabled={entries.length === 0}
            title="Sao chép toàn bộ dòng log"
          >
            {copied ? (
              <Check className="size-3.5 text-emerald-600" />
            ) : (
              <Copy className="size-3.5" />
            )}
            <span>Sao chép</span>
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 gap-1 px-2 text-xs"
            onClick={() => void handleDownload("log")}
            disabled={downloadingFmt !== null}
            title="Tải file log chi tiết (.log)"
          >
            {downloadingFmt === "log" ? (
              <Loader2 className="size-3.5 animate-spin" />
            ) : (
              <Download className="size-3.5" />
            )}
            <span>.log</span>
          </Button>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            className="h-7 gap-1 px-2.5 text-xs"
            onClick={() => void handleDownload("agent")}
            disabled={downloadingFmt !== null}
            title="Tải gói chẩn đoán có cấu trúc (.md) để gửi AI Agent đọc hiểu ngay"
          >
            {downloadingFmt === "agent" ? (
              <Loader2 className="size-3.5 animate-spin" />
            ) : (
              <Bot className="size-3.5" />
            )}
            <span>Log cho AI</span>
          </Button>
        </div>
      </div>

      {entries.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 shrink-0">
          <div className="inline-flex items-center rounded-md border border-border/70 bg-muted/30 p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setLevelFilter("all")}
              className={cn(
                "rounded px-2 py-0.5 transition-colors",
                levelFilter === "all"
                  ? "bg-background font-medium text-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              Tất cả ({entries.length})
            </button>
            <button
              type="button"
              onClick={() => setLevelFilter("issues")}
              className={cn(
                "rounded px-2 py-0.5 transition-colors",
                levelFilter === "issues"
                  ? "bg-background font-medium text-foreground shadow-xs"
                  : issueCount > 0
                    ? "text-amber-700 hover:text-amber-800 dark:text-amber-300"
                    : "text-muted-foreground hover:text-foreground",
              )}
            >
              Cảnh báo & lỗi ({issueCount})
            </button>
          </div>

          <div className="flex flex-1 items-center justify-end gap-1.5 min-w-[200px]">
            {hasAnyMeta && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-7 shrink-0 gap-1 px-2 text-xs"
                onClick={toggleExpandAll}
                title={
                  defaultExpanded
                    ? "Thu gọn toàn bộ bảng thông số"
                    : "Mở rộng toàn bộ bảng thông số"
                }
              >
                {defaultExpanded ? (
                  <ChevronDown className="size-3.5" />
                ) : (
                  <ChevronRight className="size-3.5" />
                )}
                <span>{defaultExpanded ? "Thu gọn" : "Hiện chi tiết"}</span>
              </Button>
            )}
            <div className="relative min-w-[160px] flex-1 max-w-xs">
              <Search className="pointer-events-none absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Lọc theo lô, lý do, mô hình..."
                className="h-7 w-full rounded-md border border-border/70 bg-background pl-7 pr-6 text-xs text-foreground placeholder:text-muted-foreground focus:border-primary/50 focus:outline-none"
              />
              {searchQuery && (
                <button
                  type="button"
                  onClick={() => setSearchQuery("")}
                  aria-label="Xóa từ khóa lọc"
                  className="absolute right-1.5 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                >
                  <X className="size-3.5" />
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      <div
        ref={scrollRef}
        onScroll={handleScroll}
        className="min-h-[320px] flex-1 overflow-y-auto rounded-lg border border-border/70 bg-muted/25 p-2.5 font-mono text-xs"
      >
        {isLoading && entries.length === 0 ? (
          <div className="flex h-24 items-center justify-center gap-2 text-muted-foreground">
            <Loader2 className="size-3.5 animate-spin" />
            <span>Đang kết nối luồng nhật ký...</span>
          </div>
        ) : errorText ? (
          <div className="flex h-24 items-center justify-center px-3 text-center text-destructive">
            {errorText}
          </div>
        ) : entries.length === 0 ? (
          <div className="flex h-24 items-center justify-center px-3 text-center text-muted-foreground">
            Chưa có dòng nhật ký nào cho tác vụ này.
          </div>
        ) : filteredEntries.length === 0 ? (
          <div className="flex h-24 items-center justify-center px-3 text-center text-muted-foreground">
            Không có dòng log nào khớp bộ lọc hiện tại.
          </div>
        ) : (
          <ul className="space-y-1">
            {filteredEntries.map((entry) => {
              const style = LEVEL_STYLES[entry.level] ?? LEVEL_STYLES.info;
              const metaRows = getDisplayMetaEntries(entry.meta);
              const hasMeta = metaRows.length > 0;
              const isExpanded = rowOverrides[entry.id] ?? defaultExpanded;
              const rowContent = (
                <>
                  <div className="flex shrink-0 items-center gap-2">
                    <span className="inline-flex size-3.5 shrink-0 items-center justify-center text-muted-foreground/70">
                      {hasMeta ? (
                        isExpanded ? (
                          <ChevronDown className="size-3.5" />
                        ) : (
                          <ChevronRight className="size-3.5" />
                        )
                      ) : null}
                    </span>
                    <span
                      className={cn(
                        "h-3.5 w-1 shrink-0 rounded-full",
                        style.bar,
                      )}
                    />
                    <span
                      className={cn(
                        "inline-flex w-14 shrink-0 justify-center rounded px-1 py-0.5 text-[10px] font-medium leading-none",
                        style.badge,
                      )}
                    >
                      {style.label}
                    </span>
                    <span className="shrink-0 tabular-nums text-[11px] text-muted-foreground">
                      {formatShortTime(entry.ts)}
                    </span>
                  </div>
                  <span className="min-w-0 flex-1 pl-5 sm:pl-0 break-words leading-relaxed text-foreground">
                    {entry.message}
                  </span>
                </>
              );
              return (
                <li key={entry.id} className="rounded">
                  {hasMeta ? (
                    <button
                      type="button"
                      onClick={() => toggleExpand(entry.id)}
                      aria-expanded={isExpanded}
                      className="flex w-full cursor-pointer select-text flex-col gap-1 sm:flex-row sm:items-start sm:gap-2 rounded px-1.5 py-1.5 sm:py-1 text-left hover:bg-muted/50"
                      title="Nhấn để xem / ẩn thông số chi tiết của dòng log"
                    >
                      {rowContent}
                    </button>
                  ) : (
                    <div className="flex flex-col gap-1 sm:flex-row sm:items-start sm:gap-2 rounded px-1.5 py-1.5 sm:py-1 hover:bg-muted/50">
                      {rowContent}
                    </div>
                  )}
                  {hasMeta && isExpanded && (
                    <div className="mb-1 ml-7 mt-0.5 border-l-2 border-border/70 pl-3 py-1">
                      <dl className="grid grid-cols-1 gap-x-4 gap-y-1 text-[11px] sm:grid-cols-2">
                        {metaRows.map(([label, val]) => (
                          <div key={label} className="flex gap-1.5 min-w-0">
                            <dt className="shrink-0 text-muted-foreground">
                              {label}:
                            </dt>
                            <dd className="min-w-0 break-all text-foreground">
                              {val}
                            </dd>
                          </div>
                        ))}
                      </dl>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}
