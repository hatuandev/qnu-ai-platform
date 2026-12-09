import { Link } from "@tanstack/react-router";
import {
  BadgeCheck,
  CheckCheck,
  Eye,
  Filter,
  Loader2,
  MoreHorizontal,
  ReplaceAll,
  RotateCcw,
  Search,
  Square,
  Trash2,
  X,
} from "lucide-react";
import type { SpellingFilterTab } from "@/components/knowledge/spelling-review-helpers";
import type { SpellingFilter } from "@/components/knowledge/spelling-review-types";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

export function SpellingReviewHeaderActions({
  sourceId,
  resolvedCollectionId,
  showOriginalFile,
  onToggleOriginalFile,
  latestCheckScope,
  latestCheckStatus,
  isRecheckPending,
  isRerunPending,
  isCancelPending,
  isFailed,
  isReviewed,
  canComplete,
  isSaving,
  onOpenRecheckDialog,
  onCancelCheck,
  onOpenCompleteDialog,
}: {
  sourceId: string;
  resolvedCollectionId: string | undefined;
  showOriginalFile: boolean;
  onToggleOriginalFile: () => void;
  latestCheckScope: string | undefined;
  latestCheckStatus: string | undefined;
  isRecheckPending: boolean;
  isRerunPending: boolean;
  isCancelPending: boolean;
  isFailed: boolean;
  isReviewed: boolean;
  canComplete: boolean;
  isSaving: boolean;
  onOpenRecheckDialog: (retry: boolean, force?: boolean) => void;
  onCancelCheck: () => void;
  onOpenCompleteDialog: () => void;
}) {
  return (
    <>
      <Button
        type="button"
        variant={showOriginalFile ? "secondary" : "outline"}
        size="sm"
        onClick={onToggleOriginalFile}
        className="h-8 gap-1.5 text-xs"
      >
        <Eye className="size-3.5" />
        <span>{showOriginalFile ? "Đóng đối chiếu" : "Đối chiếu tệp gốc"}</span>
      </Button>

      {latestCheckScope === "selected" && latestCheckStatus !== "running" && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => onOpenRecheckDialog(false)}
          disabled={isRecheckPending || isRerunPending}
          className="h-8 gap-1.5 text-xs"
        >
          Soát toàn bộ
        </Button>
      )}

      {latestCheckStatus === "running" && (
        <>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={onCancelCheck}
            disabled={isCancelPending || isRerunPending}
            className="h-8 gap-1.5 text-xs"
          >
            <Square className="size-3.5" />
            <span>Dừng soát</span>
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => onOpenRecheckDialog(false, true)}
            disabled={isCancelPending || isRerunPending}
            className="h-8 gap-1.5 text-xs"
          >
            <RotateCcw className="size-3.5" />
            <span>Dừng &amp; chạy lại</span>
          </Button>
        </>
      )}

      {latestCheckStatus &&
        latestCheckScope !== "selected" &&
        latestCheckStatus !== "running" && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() =>
              onOpenRecheckDialog(isFailed, latestCheckStatus === "completed")
            }
            disabled={isRecheckPending || isRerunPending}
            className="h-8 gap-1.5 text-xs"
          >
            <RotateCcw className="size-3.5" />
            <span>Rà soát lại</span>
          </Button>
        )}

      {isReviewed ? (
        <Button asChild variant="outline" size="sm" className="h-8 text-xs">
          <Link
            to="/knowledge/$sourceId"
            params={{ sourceId }}
            search={{ collectionId: resolvedCollectionId }}
          >
            Về trang tài liệu
          </Link>
        </Button>
      ) : (
        <Button
          type="button"
          variant={canComplete ? "default" : "outline"}
          size="sm"
          onClick={onOpenCompleteDialog}
          disabled={!canComplete || isSaving}
          className="h-8 gap-1.5 text-xs shadow-2xs"
          title={
            canComplete
              ? "Hoàn tất duyệt chính tả (S)"
              : "Cần soát xong và xử lý hết gợi ý trước khi duyệt"
          }
          aria-keyshortcuts="S"
        >
          {isSaving ? (
            <Loader2 className="size-3.5 animate-spin" />
          ) : (
            <BadgeCheck className="size-3.5" />
          )}
          <span>
            {latestCheckScope === "selected"
              ? "Duyệt phần đã soát"
              : "Hoàn tất duyệt"}
          </span>
        </Button>
      )}
    </>
  );
}

export function SpellingReviewFilterBar({
  filter,
  filterTabs,
  searchQuery,
  withheldOnlyUnresolved,
  withheldCount,
  isReviewed,
  hasUnits,
  isSaving,
  isBulkIgnorePending,
  extraReplaceEditsCount,
  openForeignCjkCount,
  pendingApprovableCount,
  remaining,
  onSelectFilter,
  onSearchChange,
  onToggleWithheldOnlyUnresolved,
  onOpenFindReplace,
  onDeleteAllForeignCjk,
  onOpenApplyAllDialog,
  onOpenIgnoreAllDialog,
}: {
  filter: SpellingFilter;
  filterTabs: ReadonlyArray<SpellingFilterTab>;
  searchQuery: string;
  withheldOnlyUnresolved: boolean;
  withheldCount: number;
  isReviewed: boolean;
  hasUnits: boolean;
  isSaving: boolean;
  isBulkIgnorePending: boolean;
  extraReplaceEditsCount: number;
  openForeignCjkCount: number;
  pendingApprovableCount: number;
  remaining: number;
  onSelectFilter: (next: Exclude<SpellingFilter, "all">) => void;
  onSearchChange: (next: string) => void;
  onToggleWithheldOnlyUnresolved: () => void;
  onOpenFindReplace: () => void;
  onDeleteAllForeignCjk: () => void;
  onOpenApplyAllDialog: () => void;
  onOpenIgnoreAllDialog: () => void;
}) {
  return (
    <div className="flex flex-col items-stretch justify-between gap-3 border-b border-border/60 pb-3 sm:flex-row sm:items-center">
      <div
        role="tablist"
        aria-label="Lọc trạng thái gợi ý"
        className="flex flex-wrap items-center gap-1.5"
      >
        {filterTabs.map((tab) => {
          const active = filter === tab.id;
          return (
            <Button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              title={tab.title}
              variant={active ? "secondary" : "ghost"}
              size="sm"
              onClick={() => onSelectFilter(tab.id)}
              className={cn(
                "h-8 gap-1.5 rounded-lg px-3 text-xs",
                active
                  ? "bg-primary/12 font-semibold text-primary hover:bg-primary/15"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              <span>{tab.label}</span>
              <span
                className={cn(
                  "rounded-full px-1.5 py-0.2 text-xs tabular-nums",
                  active
                    ? "bg-primary/15 text-primary"
                    : "bg-muted text-muted-foreground",
                )}
              >
                {tab.count}
              </span>
            </Button>
          );
        })}
      </div>

      <div className="flex items-center gap-2">
        <div className="relative min-w-0 flex-1 sm:w-64">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            type="text"
            value={searchQuery}
            onChange={(event) => onSearchChange(event.target.value)}
            placeholder="Tìm từ, lý do hoặc trang..."
            aria-label="Tìm gợi ý chính tả"
            className="h-8 bg-card pl-8 pr-7 text-xs"
          />
          {searchQuery && (
            <button
              type="button"
              onClick={() => onSearchChange("")}
              aria-label="Xóa từ khóa tìm kiếm"
              className="absolute top-1/2 right-2 -translate-y-1/2 cursor-pointer rounded-sm p-0.5 text-muted-foreground hover:text-foreground"
            >
              <X className="size-3.5" />
            </button>
          )}
        </div>

        {filter === "withheld" && !isReviewed && (
          <Button
            type="button"
            variant={withheldOnlyUnresolved ? "secondary" : "outline"}
            size="sm"
            onClick={onToggleWithheldOnlyUnresolved}
            className={cn(
              "h-8 shrink-0 gap-1.5 text-xs whitespace-nowrap",
              withheldOnlyUnresolved
                ? "bg-primary/12 font-medium text-primary hover:bg-primary/15"
                : "bg-card",
            )}
            title="Mặc định đã đưa các mục Cần đối chiếu lên trên cùng; bấm để chỉ hiện các mục chưa xử lý"
          >
            <Filter className="size-3.5" />
            <span>
              {withheldOnlyUnresolved
                ? `Chỉ hiện cần đối chiếu (${withheldCount})`
                : `Cần đối chiếu lên đầu (${withheldCount})`}
            </span>
          </Button>
        )}

        {!isReviewed && hasUnits && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={onOpenFindReplace}
            disabled={isSaving}
            className="h-8 shrink-0 gap-1.5 bg-card text-xs whitespace-nowrap"
            title="Tìm và thay thế hàng loạt chuỗi OCR sai trên toàn tài liệu"
          >
            <ReplaceAll className="size-3.5 text-primary" />
            <span>
              Tìm &amp; thay thế
              {extraReplaceEditsCount > 0 ? ` (${extraReplaceEditsCount})` : ""}
            </span>
          </Button>
        )}

        {filter === "withheld" && openForeignCjkCount > 0 && !isReviewed && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={onDeleteAllForeignCjk}
            disabled={isSaving}
            className="h-8 shrink-0 gap-1.5 border-destructive/30 bg-card text-xs whitespace-nowrap text-destructive hover:bg-destructive/10 hover:text-destructive"
            title="Đánh dấu xóa toàn bộ ký tự chữ Hán/CJK ngoại lai chưa xử lý"
          >
            <Trash2 className="size-3.5" />
            <span>Xóa chữ Hán rác ({openForeignCjkCount})</span>
          </Button>
        )}

        {filter === "pending" && pendingApprovableCount > 0 && !isReviewed && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={onOpenApplyAllDialog}
            disabled={isSaving}
            className="h-8 shrink-0 gap-1.5 bg-card text-xs whitespace-nowrap"
            title="Áp dụng nhanh toàn bộ đề xuất đang chờ duyệt (không gồm mục Cần dò)"
          >
            <CheckCheck className="size-3.5 text-primary" />
            <span>Áp dụng nhanh ({pendingApprovableCount})</span>
          </Button>
        )}

        {remaining > 0 && !isReviewed && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="size-8 shrink-0 bg-card p-0"
                aria-label="Thao tác hàng loạt"
                title="Thao tác khác"
              >
                <MoreHorizontal className="size-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {pendingApprovableCount > 0 && (
                <DropdownMenuItem
                  onClick={onOpenApplyAllDialog}
                  disabled={isSaving}
                >
                  <CheckCheck className="size-4 text-primary" />
                  <span>
                    Áp dụng tất cả chờ duyệt ({pendingApprovableCount})
                  </span>
                </DropdownMenuItem>
              )}
              {openForeignCjkCount > 0 && (
                <DropdownMenuItem
                  onClick={onDeleteAllForeignCjk}
                  disabled={isSaving}
                >
                  <Trash2 className="size-4 text-destructive" />
                  <span>Xóa tất cả chữ Hán rác ({openForeignCjkCount})</span>
                </DropdownMenuItem>
              )}
              <DropdownMenuItem
                onClick={onOpenIgnoreAllDialog}
                disabled={isBulkIgnorePending}
              >
                <X className="size-4 text-muted-foreground" />
                <span>Bỏ qua tất cả còn lại ({remaining})</span>
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
    </div>
  );
}
