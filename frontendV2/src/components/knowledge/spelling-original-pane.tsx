import { Eye, FileText, Loader2, X } from "lucide-react";
import { DocxViewer } from "@/components/knowledge/docx-viewer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from "@/components/ui/sheet";
import type { SpellingFilterCounts } from "./spelling-review-types";

type SpellingOriginalPaneProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  fileName: string | undefined;
  activePage: number | null;
  jumpNonce: number;
  blobLoading: boolean;
  isPdf: boolean;
  isDocx: boolean;
  blobUrl: string | null;
  docBlob: Blob | null;
};

export function SpellingOriginalPane({
  open,
  onOpenChange,
  fileName,
  activePage,
  jumpNonce,
  blobLoading,
  isPdf,
  isDocx,
  blobUrl,
  docBlob,
}: SpellingOriginalPaneProps) {
  const pdfSrc = blobUrl
    ? activePage != null
      ? `${blobUrl}#page=${activePage}&view=FitH`
      : `${blobUrl}#view=FitH`
    : null;

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side="right"
        showClose={false}
        aria-label="Bản gốc đối chiếu"
        className="w-[95vw] max-w-[1120px] p-0 sm:w-[82vw] lg:w-[68vw] xl:w-[62vw]"
      >
        <div className="flex h-12 shrink-0 items-center justify-between gap-3 border-b border-border/60 bg-muted/25 px-4">
          <div className="flex min-w-0 items-center gap-2">
            <FileText className="size-4 shrink-0 text-primary" />
            <SheetTitle className="truncate text-sm font-semibold text-foreground">
              {fileName || "Tệp gốc đối chiếu"}
            </SheetTitle>
            {activePage != null && (
              <Badge
                variant="secondary"
                className="shrink-0 tabular-nums text-xs"
              >
                Trang {activePage}
              </Badge>
            )}
          </div>

          <SheetDescription className="sr-only">
            Xem trước tệp gốc để đối chiếu nội dung rà soát chính tả.
          </SheetDescription>

          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => onOpenChange(false)}
            className="size-8 shrink-0 p-0 text-muted-foreground hover:text-foreground"
            aria-label="Đóng bản gốc đối chiếu"
            title="Đóng đối chiếu (Esc)"
          >
            <X className="size-4" />
          </Button>
        </div>

        <div className="flex min-h-0 flex-1 items-center justify-center overflow-hidden bg-muted/15">
          {blobLoading ? (
            <div className="flex items-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="size-4 animate-spin text-primary" />
              <span>Đang nạp tệp gốc...</span>
            </div>
          ) : isPdf && pdfSrc ? (
            <iframe
              key={`${blobUrl}:${activePage ?? "start"}:${jumpNonce}`}
              src={pdfSrc}
              title="Bản gốc PDF"
              className="h-full w-full border-0 bg-background"
            />
          ) : isDocx && docBlob ? (
            <div className="h-full w-full overflow-auto">
              <DocxViewer
                blob={docBlob}
                fileName={fileName || "document.docx"}
                blobUrl={blobUrl}
              />
            </div>
          ) : (
            <div className="px-4 text-center text-xs text-muted-foreground">
              Không thể hiển thị xem trước tệp gốc này.
            </div>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}

type SpellingSummaryRailProps = {
  counts: SpellingFilterCounts;
  remaining: number;
  selectedIndex: number;
  totalDisplayed: number;
  onOpenOriginalFile: () => void;
};

export function SpellingSummaryRail({
  counts,
  remaining,
  selectedIndex,
  totalDisplayed,
  onOpenOriginalFile,
}: SpellingSummaryRailProps) {
  const totalOpenScope = counts.total;
  const processedCount = Math.max(0, totalOpenScope - remaining);
  const progressPercent =
    totalOpenScope > 0
      ? Math.round((processedCount / totalOpenScope) * 100)
      : 100;

  return (
    <aside
      aria-label="Tóm tắt rà soát"
      className="space-y-4 rounded-xl border border-border/70 bg-card p-5 shadow-2xs lg:sticky lg:top-6"
    >
      <div className="space-y-2">
        <div className="flex items-center justify-between text-xs">
          <span className="font-semibold text-foreground">Tiến độ xử lý</span>
          <span className="tabular-nums text-muted-foreground">
            {processedCount}/{totalOpenScope} vị trí
          </span>
        </div>
        <Progress
          value={progressPercent}
          className="h-1.5"
          aria-label={`Đã xử lý ${progressPercent}%`}
        />
        {totalDisplayed > 0 && (
          <p className="text-xs text-muted-foreground tabular-nums">
            Đang chọn mục{" "}
            <strong className="text-foreground">{selectedIndex + 1}</strong> /{" "}
            {totalDisplayed} trong thẻ hiện tại.
          </p>
        )}
      </div>

      <dl className="grid grid-cols-2 gap-2 border-t border-border/60 pt-4 text-xs">
        <div className="rounded-lg bg-muted/40 px-3 py-2">
          <dt className="text-muted-foreground">Chờ duyệt</dt>
          <dd className="mt-0.5 text-sm font-semibold tabular-nums text-foreground">
            {counts.pending}
          </dd>
        </div>
        <div className="rounded-lg bg-muted/40 px-3 py-2">
          <dt className="text-muted-foreground">Đã nhận</dt>
          <dd className="mt-0.5 text-sm font-semibold tabular-nums text-primary">
            {counts.applied}
          </dd>
        </div>
        <div className="rounded-lg bg-muted/40 px-3 py-2">
          <dt className="text-muted-foreground">Bỏ qua</dt>
          <dd className="mt-0.5 text-sm font-semibold tabular-nums text-foreground">
            {counts.ignored}
          </dd>
        </div>
        <div className="rounded-lg bg-muted/40 px-3 py-2">
          <dt className="text-muted-foreground">Cần đối chiếu</dt>
          <dd className="mt-0.5 text-sm font-semibold tabular-nums text-foreground">
            {counts.withheld}
          </dd>
        </div>
      </dl>

      <div className="space-y-3 border-t border-border/60 pt-4">
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={onOpenOriginalFile}
          className="h-8 w-full gap-1.5 text-xs"
        >
          <Eye className="size-3.5" />
          <span>Mở tệp gốc đối chiếu</span>
        </Button>

        <div className="space-y-1.5 text-xs text-muted-foreground">
          <p className="font-medium text-foreground">Phím tắt thao tác nhanh</p>
          <div className="grid grid-cols-2 gap-x-2 gap-y-1.5">
            <span>
              <kbd className="rounded bg-muted px-1 py-0.5 font-mono text-xs text-foreground">
                J
              </kbd>{" "}
              /{" "}
              <kbd className="rounded bg-muted px-1 py-0.5 font-mono text-xs text-foreground">
                ↓
              </kbd>{" "}
              Mục sau
            </span>
            <span>
              <kbd className="rounded bg-muted px-1 py-0.5 font-mono text-xs text-foreground">
                K
              </kbd>{" "}
              /{" "}
              <kbd className="rounded bg-muted px-1 py-0.5 font-mono text-xs text-foreground">
                ↑
              </kbd>{" "}
              Mục trước
            </span>
            <span>
              <kbd className="rounded bg-muted px-1 py-0.5 font-mono text-xs text-foreground">
                A
              </kbd>{" "}
              Áp dụng
            </span>
            <span>
              <kbd className="rounded bg-muted px-1 py-0.5 font-mono text-xs text-foreground">
                X
              </kbd>{" "}
              Bỏ qua
            </span>
            <span>
              <kbd className="rounded bg-muted px-1 py-0.5 font-mono text-xs text-foreground">
                E
              </kbd>{" "}
              Sửa tay
            </span>
            <span>
              <kbd className="rounded bg-muted px-1 py-0.5 font-mono text-xs text-foreground">
                U
              </kbd>{" "}
              Hoàn tác
            </span>
          </div>
        </div>
      </div>
    </aside>
  );
}
