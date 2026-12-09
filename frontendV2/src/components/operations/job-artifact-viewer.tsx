import {
  Check,
  Code2,
  Copy,
  Download,
  Eye,
  Loader2,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import {
  fetchJobArtifact,
  type JobArtifactFormat,
  type JobArtifactPayload,
  triggerBlobDownload,
} from "@/api/operations/requests";
import type { OperationJobItem } from "@/api/operations/types";
import { MarkdownContent } from "@/components/knowledge/markdown-content";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const MAX_PREVIEW_CHARS = 250_000;

interface JobArtifactViewerProps {
  workspaceId: string;
  job: OperationJobItem;
  format: JobArtifactFormat;
}

function formatByteSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function JobArtifactViewer({
  workspaceId,
  job,
  format,
}: JobArtifactViewerProps) {
  const [payload, setPayload] = useState<JobArtifactPayload | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [copied, setCopied] = useState(false);
  const [mdViewMode, setMdViewMode] = useState<"rendered" | "raw">("rendered");
  const [searchQuery, setSearchQuery] = useState("");
  const [showFullLarge, setShowFullLarge] = useState(false);

  const isPending = job.status === "queued" || job.status === "running";

  useEffect(() => {
    if (reloadNonce < 0) return;
    if (isPending) {
      setPayload(null);
      setErrorText(null);
      setIsLoading(false);
      return;
    }
    const controller = new AbortController();
    let cancelled = false;
    setIsLoading(true);
    setErrorText(null);
    setPayload(null);
    setSearchQuery("");
    setShowFullLarge(false);

    void fetchJobArtifact(workspaceId, job, format, {
      signal: controller.signal,
    })
      .then((result) => {
        if (!cancelled) {
          setPayload(result);
          setIsLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled && !controller.signal.aborted) {
          setIsLoading(false);
          setErrorText(
            err instanceof Error
              ? err.message
              : `Không tải được nội dung ${format === "markdown" ? "Markdown" : "JSON"} của tác vụ này.`,
          );
        }
      });

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [workspaceId, job, format, isPending, reloadNonce]);

  const formattedText = useMemo(() => {
    if (!payload) return "";
    if (format === "markdown") return payload.text;
    try {
      const parsed: unknown = JSON.parse(payload.text);
      return JSON.stringify(parsed, null, 2);
    } catch {
      return payload.text;
    }
  }, [payload, format]);

  const lineCount = useMemo(() => {
    if (!formattedText) return 0;
    return formattedText.split("\n").length;
  }, [formattedText]);

  const isTruncated =
    !showFullLarge &&
    searchQuery.trim() === "" &&
    formattedText.length > MAX_PREVIEW_CHARS;

  const filteredMatches = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q || !formattedText) return null;
    const lines = formattedText.split("\n");
    const hits: Array<{ lineNo: number; text: string }> = [];
    for (let i = 0; i < lines.length; i++) {
      if (lines[i].toLowerCase().includes(q)) {
        hits.push({ lineNo: i + 1, text: lines[i] });
        if (hits.length >= 300) break;
      }
    }
    return hits;
  }, [formattedText, searchQuery]);

  const displayText = isTruncated
    ? formattedText.slice(0, MAX_PREVIEW_CHARS)
    : formattedText;

  const titleLabel =
    job.kind === "ocr"
      ? format === "markdown"
        ? "Markdown bóc tách"
        : "Canonical JSON"
      : format === "markdown"
        ? "Markdown bản thảo"
        : "Draft JSON";

  const handleCopy = async () => {
    if (!formattedText) return;
    try {
      await navigator.clipboard.writeText(formattedText);
      setCopied(true);
      toast.success(`Đã sao chép ${titleLabel}.`);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      toast.error("Không sao chép được vào bộ nhớ tạm.");
    }
  };

  const handleDownload = () => {
    if (!payload) return;
    triggerBlobDownload(payload.blob, payload.filename);
    toast.success(`Đã tải xuống ${payload.filename}.`);
  };

  const showSearchInput =
    payload !== null && (format === "json" || mdViewMode === "raw");

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2 shrink-0">
        <div className="flex items-center gap-2">
          <span className="text-xs font-semibold text-foreground">
            {titleLabel}
          </span>
          {payload && (
            <Badge
              variant="outline"
              className="h-5 px-1.5 font-mono text-[11px]"
            >
              {formatByteSize(payload.sizeBytes)} ·{" "}
              {lineCount.toLocaleString("vi-VN")} dòng
            </Badge>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {format === "markdown" && payload && (
            <div className="inline-flex items-center rounded-md border border-border/70 bg-muted/30 p-0.5 text-xs">
              <button
                type="button"
                onClick={() => setMdViewMode("rendered")}
                className={cn(
                  "inline-flex items-center gap-1 rounded px-2 py-0.5 transition-colors",
                  mdViewMode === "rendered"
                    ? "bg-background font-medium text-foreground shadow-xs"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                <Eye className="size-3" />
                <span>Xem đẹp</span>
              </button>
              <button
                type="button"
                onClick={() => setMdViewMode("raw")}
                className={cn(
                  "inline-flex items-center gap-1 rounded px-2 py-0.5 transition-colors",
                  mdViewMode === "raw"
                    ? "bg-background font-medium text-foreground shadow-xs"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                <Code2 className="size-3" />
                <span>Mã nguồn</span>
              </button>
            </div>
          )}

          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 px-2 text-xs"
            onClick={() => setReloadNonce((n) => n + 1)}
            disabled={isLoading}
            title="Tải lại nội dung"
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
            disabled={!payload}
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
            onClick={handleDownload}
            disabled={!payload}
          >
            <Download className="size-3.5" />
            <span>{format === "markdown" ? ".md" : ".json"}</span>
          </Button>
        </div>
      </div>

      {showSearchInput && (
        <div className="flex items-center justify-between gap-2 shrink-0">
          <div className="relative flex-1 max-w-sm">
            <Search className="pointer-events-none absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder={
                format === "json"
                  ? "Tìm evidence_id, khóa hoặc nội dung trong JSON..."
                  : "Tìm dòng trong mã nguồn Markdown..."
              }
              className="h-7 w-full rounded-md border border-border/70 bg-background pl-7 pr-6 text-xs text-foreground placeholder:text-muted-foreground focus:border-primary/50 focus:outline-none"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery("")}
                aria-label="Xóa từ khóa tìm kiếm"
                className="absolute right-1.5 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
              >
                <X className="size-3.5" />
              </button>
            )}
          </div>
          {filteredMatches && (
            <span className="text-[11px] text-muted-foreground">
              {filteredMatches.length >= 300
                ? "300+ dòng khớp"
                : `${filteredMatches.length} dòng khớp`}
            </span>
          )}
        </div>
      )}

      <div className="min-h-[320px] flex-1 overflow-y-auto rounded-lg border border-border/70 bg-muted/25 p-3">
        {isPending ? (
          <div className="flex h-32 flex-col items-center justify-center gap-2 px-4 text-center text-xs text-muted-foreground">
            <Loader2 className="size-4 animate-spin text-primary" />
            <span>
              Tác vụ đang chạy — {titleLabel} sẽ khả dụng ngay sau khi hoàn tất
              đóng gói.
            </span>
          </div>
        ) : isLoading ? (
          <div className="flex h-32 items-center justify-center gap-2 text-xs text-muted-foreground">
            <Loader2 className="size-4 animate-spin" />
            <span>Đang tải {titleLabel}...</span>
          </div>
        ) : errorText ? (
          <div className="flex h-32 flex-col items-center justify-center gap-2 px-4 text-center text-xs text-destructive">
            <span>{errorText}</span>
          </div>
        ) : !payload ? (
          <div className="flex h-32 items-center justify-center px-4 text-center text-xs text-muted-foreground">
            Chưa có tệp {titleLabel} cho tác vụ này.
          </div>
        ) : format === "markdown" && mdViewMode === "rendered" ? (
          <MarkdownContent content={formattedText} compact />
        ) : filteredMatches ? (
          filteredMatches.length === 0 ? (
            <div className="flex h-24 items-center justify-center text-xs text-muted-foreground">
              Không có dòng nào khớp từ khóa đang tìm.
            </div>
          ) : (
            <div className="space-y-1 font-mono text-xs">
              {filteredMatches.map((hit) => (
                <div
                  key={hit.lineNo}
                  className="flex gap-2 rounded px-1.5 py-0.5 hover:bg-muted/50"
                >
                  <span className="w-12 shrink-0 select-none text-right tabular-nums text-[11px] text-muted-foreground">
                    L{hit.lineNo}
                  </span>
                  <span className="min-w-0 flex-1 whitespace-pre-wrap break-all text-foreground">
                    {hit.text}
                  </span>
                </div>
              ))}
            </div>
          )
        ) : (
          <div className="space-y-2">
            {isTruncated && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs text-amber-800 dark:text-amber-300">
                <span>
                  Tệp lớn ({formatByteSize(payload.sizeBytes)}) — đang hiển thị{" "}
                  {formatByteSize(MAX_PREVIEW_CHARS)} đầu tiên để giữ mượt trình
                  duyệt.
                </span>
                <div className="flex items-center gap-1.5">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="h-6 px-2 text-[11px]"
                    onClick={() => setShowFullLarge(true)}
                  >
                    Hiện toàn bộ
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="h-6 px-2 text-[11px]"
                    onClick={handleDownload}
                  >
                    Tải tệp gốc
                  </Button>
                </div>
              </div>
            )}
            <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-relaxed text-foreground select-text">
              {displayText}
            </pre>
          </div>
        )}
      </div>
    </div>
  );
}
