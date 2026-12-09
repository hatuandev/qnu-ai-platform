import {
  AlertTriangle,
  BadgeCheck,
  Check,
  CheckCircle2,
  ChevronDown,
  CopyCheck,
  Eye,
  FileText,
  Loader2,
  Pencil,
  RotateCcw,
  Sparkles,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef } from "react";
import type {
  DetectionResponse,
  Suggestion,
  TextUnit,
} from "@/api/ocr/requests";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  isForeignCjkSuggestion,
  type SuggestionDecision,
  splitTextAtSuggestion,
} from "@/lib/spelling-replacement-helpers";
import { visualVerificationProgress } from "@/lib/spelling-review";
import { cn } from "@/lib/utils";
import type {
  SpellingFilter,
  SpellingFilterCounts,
} from "./spelling-review-types";

type SpellingReviewStreamProps = {
  hasLoadError: boolean;
  hasReviewError: boolean;
  isChecksUnsupported: boolean;
  isFetchingErrorState: boolean;
  onRetryLoad: () => void;
  isLoadingReview: boolean;
  latestCheck: DetectionResponse | null;
  units: TextUnit[];
  suggestions: Suggestion[];
  totalInTab: number;
  searchQuery: string;
  onClearSearch: () => void;
  selectedIndex: number;
  onSelectIndex: (index: number) => void;
  decisions: Map<string, SuggestionDecision>;
  filter: SpellingFilter;
  matchingPendingCount: number;
  matchingIgnorableCount?: number;
  matchingEditableCount?: number;
  onOpenOriginalFile?: (page?: number | null) => void;
  isEditingManually: boolean;
  manualEditText: string;
  onManualEditTextChange: (value: string) => void;
  onStartManualEdit: () => void;
  onCancelManualEdit: () => void;
  onSubmitManualEdit: () => void;
  onSubmitManualEditMatching?: (overrideReplacement?: string) => void;
  onDeleteManualEdit?: () => void;
  onApply: () => void;
  onApplyMatching: () => void;
  onIgnore: () => void;
  onIgnoreMatching?: () => void;
  onUndo: () => void;
  isSaving: boolean;
  isReviewed: boolean;
  isDispositionPending: boolean;
  isRecheckPending: boolean;
  isRerunPending: boolean;
  isCancelPending?: boolean;
  onCancelCheck?: () => void;
  isFailed: boolean;
  remaining: number;
  counts: SpellingFilterCounts;
  canComplete: boolean;
  onOpenRecheckDialog: (retry: boolean, force?: boolean) => void;
  onOpenCompleteDialog: () => void;
};

type IndexedSuggestion = {
  suggestion: Suggestion;
  index: number;
  key: string;
};

type PageGroup = {
  page: number | null;
  items: IndexedSuggestion[];
};

function formatLocationLabel(unit: TextUnit | null): string {
  if (!unit) return "Văn bản";
  if (unit.row != null && unit.column != null) {
    return `Ô bảng (H${unit.row}, C${unit.column})`;
  }
  return "Đoạn văn";
}

function formatReviewReason(reason?: string | null): string {
  if (!reason || reason === "source_image_required") {
    return "Vị trí này cần mở “Đối chiếu tệp gốc” để kiểm tra ảnh gốc trước khi giữ nguyên hoặc tự sửa tay.";
  }
  if (reason === "context_unverified") {
    return "Ngữ cảnh đoạn văn chưa đủ xác tín đề xuất tự động; vui lòng đối chiếu tệp gốc rồi chọn Bỏ qua hoặc Sửa tay.";
  }
  if (reason === "manual_check_required") {
    return "AI không tạo được gợi ý đúng định dạng cho đoạn này sau nhiều lần thử lại; vui lòng mở “Đối chiếu tệp gốc” để kiểm tra rồi chọn Bỏ qua hoặc Sửa tay.";
  }
  return reason;
}

function ProseDiff({
  activeText,
  unitText,
  suggestion,
  decision,
  isWithheldTab,
  isReviewed,
  effectiveReplacement,
}: {
  activeText: ReturnType<typeof splitTextAtSuggestion> | null;
  unitText: string | null;
  suggestion: Suggestion;
  decision: SuggestionDecision | undefined;
  isWithheldTab: boolean;
  isReviewed: boolean;
  effectiveReplacement: string;
}) {
  const showPendingWithheld =
    isWithheldTab &&
    !isReviewed &&
    decision?.status !== "applied" &&
    decision?.status !== "custom" &&
    decision?.status !== "ignored";
  const showApprovedWithheld =
    isReviewed &&
    (isWithheldTab || Boolean(suggestion.review_reason)) &&
    decision?.status === "applied";

  if (showApprovedWithheld) {
    return (
      <span>
        {unitText ??
          [
            suggestion.context_before,
            suggestion.replacement,
            suggestion.context_after,
          ]
            .filter(Boolean)
            .join(" ")}
      </span>
    );
  }

  if (!activeText) {
    return (
      <>
        {suggestion.context_before ? (
          <span>{suggestion.context_before} </span>
        ) : null}
        {showPendingWithheld ? (
          <mark className="mx-0.5 rounded-sm bg-warning/20 px-1.5 py-0.5 font-semibold text-foreground ring-1 ring-warning/40">
            {suggestion.original}
          </mark>
        ) : decision?.status === "ignored" ? (
          <span className="mx-0.5 rounded-sm bg-muted px-1.5 py-0.5 font-medium text-foreground">
            {suggestion.original}
          </span>
        ) : (
          <>
            <del className="rounded-sm bg-destructive/12 px-1 py-0.5 font-medium text-destructive line-through">
              {suggestion.original}
            </del>
            {effectiveReplacement ? (
              <>
                {" "}
                <ins className="rounded-sm bg-primary/12 px-1.5 py-0.5 font-semibold text-primary no-underline ring-1 ring-primary/25">
                  {effectiveReplacement}
                </ins>
              </>
            ) : (
              <>
                {" "}
                <span className="rounded-sm bg-destructive/10 px-1.5 py-0.5 text-xs font-medium text-destructive">
                  xóa
                </span>
              </>
            )}
          </>
        )}
        {suggestion.context_after ? ` ${suggestion.context_after}` : ""}
      </>
    );
  }

  return (
    <>
      <span>{activeText.before}</span>
      {showPendingWithheld ? (
        <mark className="mx-0.5 rounded-sm bg-warning/20 px-1.5 py-0.5 font-semibold text-foreground ring-1 ring-warning/40">
          {activeText.original}
        </mark>
      ) : decision?.status === "ignored" ? (
        <span className="mx-0.5 rounded-sm bg-muted px-1.5 py-0.5 font-medium text-foreground">
          {activeText.original}
        </span>
      ) : (
        <span className="mx-0.5 inline-flex flex-wrap items-baseline gap-1 align-baseline">
          <del className="rounded-sm bg-destructive/12 px-1 py-0.5 font-medium text-destructive line-through decoration-destructive/75">
            {activeText.original}
          </del>
          {effectiveReplacement ? (
            <ins className="rounded-sm bg-primary/12 px-1.5 py-0.5 font-semibold text-primary no-underline ring-1 ring-primary/25">
              {effectiveReplacement}
            </ins>
          ) : (
            <span className="rounded-sm bg-destructive/10 px-1.5 py-0.5 text-xs font-medium text-destructive">
              xóa
            </span>
          )}
        </span>
      )}
      <span>{activeText.after}</span>
    </>
  );
}

export function SpellingReviewStream({
  hasLoadError,
  hasReviewError,
  isChecksUnsupported,
  isFetchingErrorState,
  onRetryLoad,
  isLoadingReview,
  latestCheck,
  units,
  suggestions,
  totalInTab,
  searchQuery,
  onClearSearch,
  selectedIndex,
  onSelectIndex,
  decisions,
  filter,
  matchingPendingCount,
  matchingIgnorableCount = 0,
  matchingEditableCount = 0,
  onOpenOriginalFile,
  isEditingManually,
  manualEditText,
  onManualEditTextChange,
  onStartManualEdit,
  onCancelManualEdit,
  onSubmitManualEdit,
  onSubmitManualEditMatching,
  onDeleteManualEdit,
  onApply,
  onApplyMatching,
  onIgnore,
  onIgnoreMatching,
  onUndo,
  isSaving,
  isReviewed,
  isDispositionPending,
  isRecheckPending,
  isRerunPending,
  isCancelPending = false,
  onCancelCheck,
  isFailed,
  remaining,
  counts,
  canComplete,
  onOpenRecheckDialog,
  onOpenCompleteDialog,
}: SpellingReviewStreamProps) {
  const itemRefs = useRef<Map<number, HTMLDivElement>>(new Map());

  const unitLookup = useMemo(() => {
    const byId = new Map<string, { unit: TextUnit; order: number }>();
    units.forEach((unit, order) => {
      byId.set(unit.evidence_id, { unit, order });
    });
    return byId;
  }, [units]);

  const pageGroups = useMemo<PageGroup[]>(() => {
    const groups: PageGroup[] = [];
    const byPage = new Map<number | null, PageGroup>();

    suggestions.forEach((suggestion, index) => {
      const entry = unitLookup.get(suggestion.evidence_id);
      const page = entry ? entry.unit.page : null;
      let group = byPage.get(page);
      if (!group) {
        group = { page, items: [] };
        byPage.set(page, group);
        groups.push(group);
      }
      group.items.push({
        suggestion,
        index,
        key: `${suggestion.evidence_id}:${suggestion.start}:${suggestion.end}`,
      });
    });

    return groups;
  }, [suggestions, unitLookup]);

  useEffect(() => {
    const el = itemRefs.current.get(selectedIndex);
    if (el) {
      el.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  }, [selectedIndex]);

  if (hasLoadError) {
    return (
      <div className="flex flex-col items-center justify-center gap-3 rounded-xl border border-border/70 bg-card px-6 py-16 text-center shadow-2xs">
        <div role="alert" className="space-y-1">
          <p className="text-sm font-semibold text-destructive">
            {hasReviewError
              ? "Không tải được văn bản để rà soát"
              : "Không tải được kết quả soát chính tả"}
          </p>
          {isChecksUnsupported && (
            <p className="text-xs text-muted-foreground">
              Máy chủ đang chạy chưa hỗ trợ đọc danh sách gợi ý. Hãy cập nhật
              dịch vụ rồi thử lại.
            </p>
          )}
        </div>
        <Button
          variant="outline"
          size="sm"
          disabled={isFetchingErrorState}
          onClick={onRetryLoad}
        >
          Thử tải lại
        </Button>
      </div>
    );
  }

  if (isLoadingReview) {
    return (
      <div
        role="status"
        className="flex flex-col items-center justify-center gap-2 rounded-xl border border-border/70 bg-card px-6 py-20 text-xs text-muted-foreground shadow-2xs"
      >
        <Loader2 className="size-5 animate-spin text-primary" />
        Đang tải kết quả soát chính tả…
      </div>
    );
  }

  if (suggestions.length === 0) {
    if (!latestCheck) {
      return (
        <div className="rounded-xl border border-border/70 bg-card px-6 py-16 shadow-2xs">
          <div className="mx-auto w-full max-w-md space-y-4 text-center text-xs text-muted-foreground">
            <Sparkles className="mx-auto size-10 text-muted-foreground/35" />
            <div className="space-y-1">
              <p className="text-sm font-semibold text-foreground">
                Chưa có kết quả soát chính tả
              </p>
              <p>
                Hệ thống sẽ soát toàn bộ {units.length} đoạn văn của văn bản
                này. Kết quả xuất hiện khi worker hoàn tất; trang tự cập nhật.
              </p>
            </div>
            <div className="flex flex-wrap items-center justify-center gap-2">
              <Button
                size="sm"
                className="h-8 gap-1.5 text-xs"
                disabled={isRecheckPending || isRerunPending}
                onClick={() => onOpenRecheckDialog(false)}
              >
                {isRecheckPending ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <Sparkles className="size-3.5" />
                )}
                <span>Soát chính tả</span>
              </Button>
            </div>
          </div>
        </div>
      );
    }

    if (searchQuery.trim() && totalInTab > 0) {
      return (
        <div className="rounded-xl border border-border/70 bg-card px-6 py-16 text-center shadow-2xs">
          <div className="mx-auto max-w-sm space-y-3 text-xs text-muted-foreground">
            <p className="text-sm font-semibold text-foreground">
              Không có vị trí khớp từ khóa tìm kiếm
            </p>
            <p>Thử xóa bộ lọc hoặc tìm theo từ gốc, lý do hoặc số trang.</p>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={onClearSearch}
            >
              Xóa từ khóa tìm kiếm
            </Button>
          </div>
        </div>
      );
    }

    return (
      <div className="rounded-xl border border-border/70 bg-card px-6 py-16 shadow-2xs">
        <div className="mx-auto w-full max-w-md space-y-4 text-center text-xs text-muted-foreground">
          {isFailed ? (
            <AlertTriangle className="mx-auto size-10 text-destructive/55" />
          ) : latestCheck.status === "running" ? (
            <Loader2 className="mx-auto size-10 animate-spin text-primary/65" />
          ) : isReviewed ? (
            <BadgeCheck className="mx-auto size-10 text-success/65" />
          ) : (
            <CheckCircle2 className="mx-auto size-10 text-muted-foreground/35" />
          )}
          <div className="space-y-1">
            {(() => {
              const visionProgress = visualVerificationProgress(
                latestCheck.visual_verification,
              );
              const isVisionRunning =
                latestCheck.status === "running" && visionProgress.isRunning;
              return (
                <>
                  <p className="text-sm font-semibold text-foreground">
                    {latestCheck.status === "failed"
                      ? "Lần soát gặp lỗi"
                      : latestCheck.status === "uncertain"
                        ? "Lần soát bị gián đoạn"
                        : latestCheck.status === "cancelled"
                          ? "Đã dừng soát chính tả"
                          : isVisionRunning
                            ? visionProgress.isDeciding
                              ? "Đang chốt kết quả đối chiếu ảnh"
                              : "Đang đối chiếu ảnh gốc"
                            : latestCheck.status === "running"
                              ? "Đang soát văn bản"
                              : isReviewed
                                ? "Văn bản đã được duyệt chính tả"
                                : filter === "pending" && remaining === 0
                                  ? counts.total === 0
                                    ? "Không phát hiện lỗi chính tả"
                                    : "Đã xử lý hết gợi ý"
                                  : "Không có mục nào trong thẻ này."}
                  </p>
                  <p>
                    {isVisionRunning
                      ? visionProgress.isDeciding
                        ? "Đã đọc xong các vùng ảnh gốc; hệ thống đang tổng hợp kết quả cuối cùng."
                        : visionProgress.total !== null
                          ? `Đã soát xong văn bản; đang đối chiếu ${visionProgress.done}/${visionProgress.total} vùng ảnh gốc ở mục Cần dò. Bạn có thể dừng hoặc chạy lại bất cứ lúc nào.`
                          : "Đã soát xong văn bản; đang đọc lại ảnh gốc cho các mục Cần dò. Bạn có thể dừng hoặc chạy lại bất cứ lúc nào."
                      : latestCheck.status === "running"
                        ? "Kết quả sẽ xuất hiện khi model hoàn tất. Bạn có thể dừng hoặc chạy lại bất cứ lúc nào."
                        : isFailed
                          ? latestCheck.scope === "selected"
                            ? "Có thể chọn soát toàn bộ văn bản."
                            : "Có thể soát tiếp các đoạn còn thiếu hoặc rà soát lại từ đầu."
                          : isReviewed
                            ? "Mọi thay đổi tiếp theo cần một lượt soát mới."
                            : remaining > 0
                              ? `Còn ${remaining} vị trí chưa xử lý.`
                              : canComplete
                                ? "Chọn “Hoàn tất duyệt” ở góc trên để ghi nhận kết quả."
                                : "Chuyển sang thẻ khác để xem các mục đã xử lý."}
                  </p>
                </>
              );
            })()}
          </div>
          <div className="flex flex-wrap items-center justify-center gap-2">
            {latestCheck.status === "running" && (
              <>
                {onCancelCheck && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="h-8 gap-1.5 text-xs"
                    disabled={isCancelPending || isRerunPending}
                    onClick={onCancelCheck}
                  >
                    <Square className="size-3.5" />
                    <span>Dừng soát</span>
                  </Button>
                )}
                <Button
                  type="button"
                  size="sm"
                  className="h-8 gap-1.5 text-xs"
                  disabled={
                    isCancelPending || isRecheckPending || isRerunPending
                  }
                  onClick={() => onOpenRecheckDialog(false, true)}
                >
                  <RotateCcw className="size-3.5" />
                  <span>Dừng &amp; chạy lại</span>
                </Button>
              </>
            )}
            {isFailed && !isReviewed && latestCheck.scope !== "selected" && (
              <>
                <Button
                  size="sm"
                  className="h-8 gap-1.5 text-xs"
                  disabled={isRecheckPending || isRerunPending}
                  onClick={() => onOpenRecheckDialog(true)}
                >
                  {isRecheckPending ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <RotateCcw className="size-3.5" />
                  )}
                  <span>Soát tiếp</span>
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-8 gap-1.5 text-xs"
                  disabled={isRecheckPending || isRerunPending}
                  onClick={() => onOpenRecheckDialog(false, true)}
                >
                  <span>Rà soát lại từ đầu</span>
                </Button>
              </>
            )}
            {isReviewed &&
              latestCheck.scope !== "selected" &&
              latestCheck.status !== "running" && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-8 gap-1.5 text-xs"
                  disabled={isRecheckPending || isRerunPending}
                  onClick={() =>
                    onOpenRecheckDialog(
                      isFailed,
                      latestCheck.status === "completed",
                    )
                  }
                >
                  {isRecheckPending ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <RotateCcw className="size-3.5" />
                  )}
                  <span>Rà soát lại</span>
                </Button>
              )}
            {canComplete && (
              <Button
                size="sm"
                className="h-8 gap-1.5 text-xs"
                onClick={onOpenCompleteDialog}
              >
                <BadgeCheck className="size-3.5" />
                <span>Hoàn tất duyệt</span>
              </Button>
            )}
          </div>
        </div>
      </div>
    );
  }

  const isWithheldTab = filter === "withheld";

  return (
    <div className="space-y-5">
      {pageGroups.map((group) => (
        <section
          key={group.page ?? "unknown"}
          aria-label={
            group.page != null ? `Trang ${group.page}` : "Ngữ cảnh khác"
          }
          className="overflow-hidden rounded-xl border border-border/70 bg-card shadow-2xs"
        >
          {/* Page Group Header */}
          <div className="flex items-center justify-between gap-2 border-b border-border/60 bg-muted/25 px-5 py-2 text-xs">
            <div className="flex items-center gap-2 font-semibold text-foreground">
              <FileText className="size-3.5 text-primary" />
              <span>
                {group.page != null ? `Trang ${group.page}` : "Vị trí khác"}
              </span>
            </div>
            <div className="flex items-center gap-3">
              {onOpenOriginalFile && (
                <button
                  type="button"
                  onClick={() => onOpenOriginalFile(group.page)}
                  className="inline-flex cursor-pointer items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-primary hover:bg-primary/10 transition-colors"
                >
                  <Eye className="size-3.5" />
                  <span>
                    {group.page != null
                      ? `Đối chiếu trang ${group.page}`
                      : "Đối chiếu bản gốc"}
                  </span>
                </button>
              )}
              <span className="tabular-nums text-muted-foreground">
                {group.items.length} vị trí
              </span>
            </div>
          </div>

          {/* Continuous Proofreading Flow inside Page */}
          <div className="divide-y divide-border/60">
            {group.items.map(({ suggestion, index, key }) => {
              const isSelected = index === selectedIndex;
              const decision = decisions.get(key);
              const entry = unitLookup.get(suggestion.evidence_id);
              const unit = entry?.unit ?? null;
              const prevUnit =
                entry && entry.order > 0 ? units[entry.order - 1] : null;
              const nextUnit =
                entry && entry.order < units.length - 1
                  ? units[entry.order + 1]
                  : null;
              const effectiveReplacement =
                decision?.status === "custom"
                  ? decision.customReplacement
                  : suggestion.replacement;
              const activeText = unit
                ? splitTextAtSuggestion(
                    unit.text,
                    suggestion.start,
                    suggestion.end,
                    effectiveReplacement,
                  )
                : null;
              const displayReplacement =
                activeText?.replacement ?? effectiveReplacement;

              return (
                <div
                  key={key}
                  ref={(node) => {
                    if (node) itemRefs.current.set(index, node);
                    else itemRefs.current.delete(index);
                  }}
                  className={cn(
                    "transition-colors",
                    isSelected
                      ? "bg-primary/[0.03] px-5 py-5"
                      : "px-5 py-4 hover:bg-muted/25",
                  )}
                >
                  {/* Item Metadata Header */}
                  <div className="flex items-center justify-between gap-2 pb-2">
                    <button
                      type="button"
                      onClick={() => onSelectIndex(index)}
                      className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 text-left text-xs text-muted-foreground"
                    >
                      <span className="font-semibold tabular-nums text-foreground">
                        #{index + 1}
                      </span>
                      <span>·</span>
                      <span className="truncate">
                        {formatLocationLabel(unit)}
                      </span>
                    </button>

                    <div className="flex shrink-0 items-center gap-2">
                      {decision?.status === "applied" && (
                        <Badge variant="success">
                          {isWithheldTab ? "Đã xử lý" : "Đã áp dụng"}
                        </Badge>
                      )}
                      {decision?.status === "custom" && (
                        <Badge
                          variant={
                            decision.customReplacement === ""
                              ? "destructive"
                              : "default"
                          }
                        >
                          {decision.customReplacement === ""
                            ? "Đã xóa rác"
                            : "Đã sửa tay"}
                        </Badge>
                      )}
                      {decision?.status === "ignored" && (
                        <Badge variant="secondary">Đã bỏ qua</Badge>
                      )}
                      {!decision && isWithheldTab && (
                        <Badge variant="warning">Cần đối chiếu</Badge>
                      )}
                      {!isSelected && (
                        <button
                          type="button"
                          onClick={() => onSelectIndex(index)}
                          aria-label={`Xem chi tiết gợi ý #${index + 1}`}
                          className="inline-flex cursor-pointer items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-muted-foreground hover:bg-muted hover:text-foreground"
                        >
                          <span>Xử lý</span>
                          <ChevronDown className="size-3.5" />
                        </button>
                      )}
                    </div>
                  </div>

                  {/* Surrounding Prev Context (Focused only) */}
                  {isSelected && prevUnit?.text && (
                    <p className="mb-2 line-clamp-2 text-[length:var(--font-size-body)] leading-6 text-muted-foreground/75">
                      {prevUnit.text}
                    </p>
                  )}

                  {/* Inline Diff Prose */}
                  {isSelected ? (
                    <div className="text-[length:var(--font-size-body)] leading-6 text-foreground sm:leading-7">
                      <ProseDiff
                        activeText={activeText}
                        unitText={unit?.text ?? null}
                        suggestion={suggestion}
                        decision={decision}
                        isWithheldTab={isWithheldTab}
                        isReviewed={isReviewed}
                        effectiveReplacement={displayReplacement}
                      />
                    </div>
                  ) : (
                    <button
                      type="button"
                      onClick={() => onSelectIndex(index)}
                      className="block w-full cursor-pointer text-left text-[length:var(--font-size-body)] leading-6 text-foreground"
                    >
                      <ProseDiff
                        activeText={activeText}
                        unitText={unit?.text ?? null}
                        suggestion={suggestion}
                        decision={decision}
                        isWithheldTab={isWithheldTab}
                        isReviewed={isReviewed}
                        effectiveReplacement={displayReplacement}
                      />
                    </button>
                  )}

                  {/* Surrounding Next Context (Focused only) */}
                  {isSelected && nextUnit?.text && (
                    <p className="mt-2 line-clamp-2 text-[length:var(--font-size-body)] leading-6 text-muted-foreground/75">
                      {nextUnit.text}
                    </p>
                  )}

                  {/* Concise Reason Line */}
                  <p
                    className={cn(
                      "mt-2 text-xs leading-relaxed text-muted-foreground",
                      !isSelected && "line-clamp-1",
                    )}
                  >
                    <span className="font-medium text-foreground">Lý do: </span>
                    {suggestion.reason}
                  </p>

                  {isSelected && isWithheldTab && !isReviewed && !decision && (
                    <p className="mt-1.5 text-xs text-foreground/80">
                      {formatReviewReason(suggestion.review_reason)}
                    </p>
                  )}

                  {/* Focused Decision Bar */}
                  {isSelected && (
                    <div className="mt-4 border-t border-border/50 pt-3.5">
                      {isEditingManually ? (
                        <div className="space-y-2.5">
                          <label
                            htmlFor="custom-spelling-edit-input"
                            className="block text-xs font-medium text-foreground"
                          >
                            Nhập văn bản sửa tay:
                          </label>
                          <Textarea
                            id="custom-spelling-edit-input"
                            value={manualEditText}
                            onChange={(event) =>
                              onManualEditTextChange(event.target.value)
                            }
                            className="bg-background text-sm"
                            rows={2}
                            autoFocus
                          />
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-1.5">
                              {!isWithheldTab &&
                                suggestion.replacement &&
                                manualEditText !== suggestion.replacement && (
                                  <Button
                                    type="button"
                                    variant="outline"
                                    size="sm"
                                    onClick={() =>
                                      onManualEditTextChange(
                                        suggestion.replacement,
                                      )
                                    }
                                    className="h-7 bg-background px-2 text-xs"
                                  >
                                    Dùng đề xuất ({suggestion.replacement})
                                  </Button>
                                )}
                              {manualEditText !== suggestion.original && (
                                <Button
                                  type="button"
                                  variant="ghost"
                                  size="sm"
                                  onClick={() =>
                                    onManualEditTextChange(suggestion.original)
                                  }
                                  className="h-7 px-2 text-xs text-muted-foreground"
                                >
                                  Khôi phục nguyên bản
                                </Button>
                              )}
                              {onDeleteManualEdit && (
                                <Button
                                  type="button"
                                  variant="ghost"
                                  size="sm"
                                  onClick={onDeleteManualEdit}
                                  disabled={isSaving || isReviewed}
                                  className="h-7 gap-1 px-2 text-xs text-destructive hover:bg-destructive/10 hover:text-destructive"
                                >
                                  <Trash2 className="size-3.5" />
                                  <span>Xóa ký tự rác</span>
                                </Button>
                              )}
                            </div>
                            <div className="flex justify-end gap-2">
                              <Button
                                type="button"
                                variant="ghost"
                                size="sm"
                                onClick={onCancelManualEdit}
                                className="h-8 text-xs"
                              >
                                Hủy
                              </Button>
                              <Button
                                type="button"
                                variant={
                                  manualEditText.trim() === ""
                                    ? "destructive"
                                    : "default"
                                }
                                size="sm"
                                onClick={onSubmitManualEdit}
                                disabled={isSaving || isReviewed}
                                className="h-8 text-xs"
                              >
                                {manualEditText.trim() === ""
                                  ? "Xóa nội dung"
                                  : "Lưu sửa tay"}
                              </Button>
                              {!isReviewed &&
                                matchingEditableCount >= 2 &&
                                onSubmitManualEditMatching && (
                                  <Button
                                    type="button"
                                    variant="secondary"
                                    size="sm"
                                    onClick={() => onSubmitManualEditMatching()}
                                    disabled={isSaving || isReviewed}
                                    className="h-8 gap-1.5 text-xs"
                                    title={`Áp dụng nội dung sửa tay này cho cả ${matchingEditableCount} vị trí "${suggestion.original}" giống nhau`}
                                  >
                                    <CopyCheck className="size-3.5" />
                                    <span>
                                      {manualEditText.trim() === ""
                                        ? `Xóa cả ${matchingEditableCount} giống`
                                        : `Lưu cả ${matchingEditableCount} giống`}
                                    </span>
                                  </Button>
                                )}
                            </div>
                          </div>
                        </div>
                      ) : (
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          {isReviewed && (
                            <p className="flex basis-full items-center gap-1.5 pb-1 text-xs text-muted-foreground">
                              <BadgeCheck className="size-3.5 text-success" />
                              Lượt soát này đã được duyệt; không thể sửa thêm.
                            </p>
                          )}

                          <div className="flex flex-wrap items-center gap-2">
                            {!isWithheldTab && (
                              <Button
                                type="button"
                                variant={
                                  suggestion.replacement === ""
                                    ? "destructive"
                                    : "default"
                                }
                                size="sm"
                                onClick={onApply}
                                disabled={isSaving || isReviewed}
                                className="h-8 gap-1.5 text-xs shadow-2xs"
                                title={
                                  suggestion.replacement === ""
                                    ? "Xóa ký tự rác (A)"
                                    : "Áp dụng (A)"
                                }
                                aria-keyshortcuts="A"
                              >
                                {suggestion.replacement === "" ? (
                                  <Trash2 className="size-3.5" />
                                ) : (
                                  <Check className="size-3.5" />
                                )}
                                <span>
                                  {suggestion.replacement === ""
                                    ? "Xóa ký tự rác"
                                    : "Áp dụng"}
                                </span>
                              </Button>
                            )}

                            {isWithheldTab &&
                              !isReviewed &&
                              isForeignCjkSuggestion(suggestion) &&
                              onDeleteManualEdit && (
                                <Button
                                  type="button"
                                  variant="destructive"
                                  size="sm"
                                  onClick={onDeleteManualEdit}
                                  disabled={isSaving || isReviewed}
                                  className="h-8 gap-1.5 text-xs shadow-2xs"
                                  title="Đánh dấu xóa ký tự chữ Hán rác này"
                                >
                                  <Trash2 className="size-3.5" />
                                  <span>Xóa ký tự rác</span>
                                </Button>
                              )}

                            {onOpenOriginalFile && (
                              <Button
                                type="button"
                                variant={
                                  isWithheldTab ? "secondary" : "outline"
                                }
                                size="sm"
                                onClick={() =>
                                  onOpenOriginalFile(unit?.page ?? group.page)
                                }
                                className={cn(
                                  "h-8 gap-1.5 text-xs",
                                  !isWithheldTab && "bg-background",
                                )}
                              >
                                <Eye className="size-3.5" />
                                <span>
                                  {unit?.page != null
                                    ? `Đối chiếu trang ${unit.page}`
                                    : "Đối chiếu bản gốc"}
                                </span>
                              </Button>
                            )}

                            <Button
                              type="button"
                              variant="outline"
                              size="sm"
                              onClick={onIgnore}
                              disabled={
                                isSaving || isReviewed || isDispositionPending
                              }
                              className="h-8 gap-1.5 bg-background text-xs"
                              title="Bỏ qua (X)"
                              aria-keyshortcuts="X"
                            >
                              <X className="size-3.5" />
                              <span>Bỏ qua</span>
                            </Button>

                            <Button
                              type="button"
                              variant="outline"
                              size="sm"
                              disabled={isSaving || isReviewed}
                              onClick={onStartManualEdit}
                              className="h-8 gap-1.5 bg-background text-xs"
                              title="Sửa tay (E)"
                              aria-keyshortcuts="E"
                            >
                              <Pencil className="size-3.5" />
                              <span>Sửa tay</span>
                            </Button>

                            {!isReviewed &&
                              decision?.status === "custom" &&
                              matchingEditableCount >= 2 &&
                              onSubmitManualEditMatching && (
                                <Button
                                  type="button"
                                  variant="secondary"
                                  size="sm"
                                  disabled={isSaving}
                                  onClick={() =>
                                    onSubmitManualEditMatching(
                                      decision.customReplacement ?? "",
                                    )
                                  }
                                  className="h-8 gap-1.5 text-xs"
                                  title={`Áp dụng sửa tay "${decision.customReplacement ?? ""}" cho ${matchingEditableCount - 1} vị trí "${suggestion.original}" giống nhau còn lại`}
                                >
                                  <CopyCheck className="size-3.5" />
                                  <span>
                                    Áp dụng cho {matchingEditableCount - 1} vị
                                    trí giống
                                  </span>
                                </Button>
                              )}

                            {!isWithheldTab &&
                              !isReviewed &&
                              matchingPendingCount >= 2 && (
                                <Button
                                  type="button"
                                  variant="secondary"
                                  size="sm"
                                  disabled={isSaving}
                                  onClick={onApplyMatching}
                                  className="h-8 gap-1.5 text-xs"
                                  title={`Áp dụng cho cả ${matchingPendingCount} vị trí "${suggestion.original}" → "${suggestion.replacement}" còn chờ duyệt`}
                                >
                                  <CopyCheck className="size-3.5" />
                                  <span>
                                    Áp dụng cả {matchingPendingCount} vị trí
                                    giống
                                  </span>
                                </Button>
                              )}

                            {!isReviewed &&
                              matchingIgnorableCount >= 2 &&
                              onIgnoreMatching && (
                                <Button
                                  type="button"
                                  variant="outline"
                                  size="sm"
                                  disabled={isSaving || isDispositionPending}
                                  onClick={onIgnoreMatching}
                                  className="h-8 gap-1.5 bg-background text-xs"
                                  title={`Bỏ qua tất cả ${matchingIgnorableCount} vị trí giống "${suggestion.original}" → "${suggestion.replacement}"`}
                                >
                                  <X className="size-3.5" />
                                  <span>
                                    Bỏ qua cả {matchingIgnorableCount} giống
                                  </span>
                                </Button>
                              )}
                          </div>

                          {decision && (
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              onClick={onUndo}
                              disabled={
                                isSaving || isReviewed || isDispositionPending
                              }
                              className="h-8 gap-1.5 text-xs text-muted-foreground"
                              title="Hoàn tác (U)"
                              aria-keyshortcuts="U"
                            >
                              <RotateCcw className="size-3.5" />
                              <span>Hoàn tác</span>
                            </Button>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      ))}
    </div>
  );
}
