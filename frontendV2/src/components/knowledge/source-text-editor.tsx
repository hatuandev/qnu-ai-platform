import {
  ChevronLeft,
  ChevronRight,
  Eye,
  Loader2,
  RotateCcw,
  Save,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import type { ReviewDocument, TextChange, TextUnit } from "@/api/ocr/requests";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

type SourceTextEditorProps = {
  reviewDoc: ReviewDocument | undefined;
  isLoading: boolean;
  isError: boolean;
  onRetry: () => void;
  isSaving: boolean;
  onSave: (changes: TextChange[]) => Promise<void>;
  onClose: () => void;
  onJumpToPage?: (page: number) => void;
};

const MAX_SEARCH_RESULTS = 100;

function formatUnitKind(unit: TextUnit): string {
  if (unit.row != null && unit.column != null) {
    return `Ô bảng (H${unit.row}, C${unit.column})`;
  }
  switch (unit.kind) {
    case "title":
      return "Tiêu đề";
    case "section_header":
    case "section-header":
    case "heading":
      return "Đề mục";
    case "list_item":
    case "list-item":
      return "Mục liệt kê";
    case "footnote":
      return "Chú thích";
    case "caption":
      return "Chú thích bảng/ảnh";
    case "table_cell":
      return "Ô bảng";
    default:
      return "Đoạn văn";
  }
}

export function SourceTextEditor({
  reviewDoc,
  isLoading,
  isError,
  onRetry,
  isSaving,
  onSave,
  onClose,
  onJumpToPage,
}: SourceTextEditorProps) {
  // Map of evidence_id -> edited text (absent = unchanged from unit.text)
  const [draftEdits, setDraftEdits] = useState<Map<string, string>>(new Map());
  const [searchQuery, setSearchQuery] = useState("");
  const [selectedPage, setSelectedPage] = useState<number>(1);
  const [showOnlyModified, setShowOnlyModified] = useState(false);

  const units = reviewDoc?.units ?? [];

  const pages = useMemo(() => {
    const pageSet = new Set<number>();
    for (const u of units) {
      pageSet.add(u.page);
    }
    return Array.from(pageSet).sort((a, b) => a - b);
  }, [units]);

  // Reset local state whenever document version changes
  const docKey = reviewDoc
    ? `${reviewDoc.run_id}:${reviewDoc.version}:${reviewDoc.canonical_sha256}`
    : "";
  useEffect(() => {
    if (!docKey) return;
    setDraftEdits(new Map());
    setShowOnlyModified(false);
    setSelectedPage((prev) => (pages.includes(prev) ? prev : (pages[0] ?? 1)));
  }, [docKey, pages]);

  const changes = useMemo<TextChange[]>(() => {
    if (!reviewDoc) return [];
    const list: TextChange[] = [];
    for (const unit of units) {
      if (!draftEdits.has(unit.evidence_id)) continue;
      const nextText = draftEdits.get(unit.evidence_id) ?? "";
      if (nextText === unit.text) continue;
      const trimmed = nextText.trim();
      if (trimmed === "") {
        list.push({
          evidence_id: unit.evidence_id,
          before: unit.text,
          after: "",
          allow_delete: true,
        });
      } else {
        list.push({
          evidence_id: unit.evidence_id,
          before: unit.text,
          after: nextText,
        });
      }
    }
    return list;
  }, [draftEdits, reviewDoc, units]);

  const modifiedIds = useMemo(
    () => new Set(changes.map((c) => c.evidence_id)),
    [changes],
  );

  const normalizedQuery = searchQuery.trim().toLocaleLowerCase("vi-VN");

  const visibleUnits = useMemo(() => {
    if (showOnlyModified) {
      return units.filter((u) => modifiedIds.has(u.evidence_id));
    }
    if (normalizedQuery) {
      const matched: TextUnit[] = [];
      for (const u of units) {
        const current = draftEdits.get(u.evidence_id) ?? u.text;
        const pageTag = `trang ${u.page}`;
        if (
          current.toLocaleLowerCase("vi-VN").includes(normalizedQuery) ||
          u.text.toLocaleLowerCase("vi-VN").includes(normalizedQuery) ||
          pageTag.includes(normalizedQuery)
        ) {
          matched.push(u);
          if (matched.length >= MAX_SEARCH_RESULTS) break;
        }
      }
      return matched;
    }
    return units.filter((u) => u.page === selectedPage);
  }, [
    draftEdits,
    modifiedIds,
    normalizedQuery,
    selectedPage,
    showOnlyModified,
    units,
  ]);

  const pageIndex = Math.max(0, pages.indexOf(selectedPage));

  const goToPage = (page: number) => {
    setSelectedPage(page);
    setShowOnlyModified(false);
    onJumpToPage?.(page);
  };

  const handleUnitChange = (unit: TextUnit, value: string) => {
    setDraftEdits((prev) => {
      const next = new Map(prev);
      if (value === unit.text) {
        next.delete(unit.evidence_id);
      } else {
        next.set(unit.evidence_id, value);
      }
      return next;
    });
  };

  const handleDeleteUnit = (unit: TextUnit) => {
    setDraftEdits((prev) => {
      const next = new Map(prev);
      if (unit.text === "") {
        next.delete(unit.evidence_id);
      } else {
        next.set(unit.evidence_id, "");
      }
      return next;
    });
  };

  const handleRevertUnit = (unit: TextUnit) => {
    setDraftEdits((prev) => {
      const next = new Map(prev);
      next.delete(unit.evidence_id);
      return next;
    });
  };

  if (isLoading) {
    return (
      <div className="flex flex-col items-center justify-center gap-3 rounded-xl border border-border/70 bg-card py-20 text-xs text-muted-foreground">
        <Loader2 className="size-5 animate-spin text-primary" />
        <span>Đang tải văn bản gốc theo từng trang để chỉnh sửa...</span>
      </div>
    );
  }

  if (isError || !reviewDoc) {
    return (
      <div className="flex flex-col items-center justify-center gap-3 rounded-xl border border-destructive/30 bg-card p-8 text-center text-xs">
        <p className="font-medium text-destructive">
          Không tải được dữ liệu văn bản để chỉnh sửa.
        </p>
        <div className="flex items-center gap-2">
          <Button type="button" variant="outline" size="sm" onClick={onRetry}>
            Thử lại
          </Button>
          <Button type="button" variant="ghost" size="sm" onClick={onClose}>
            Đóng
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4 rounded-xl border border-border/70 bg-card p-5 shadow-2xs">
      {/* Header */}
      <div className="flex items-start justify-between gap-3 border-b border-border/60 pb-3">
        <div className="space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold text-foreground">
              Chỉnh sửa văn bản thống nhất
            </h3>
            <Badge variant="outline" className="text-xs font-normal">
              Phiên bản chữ v{reviewDoc.version}
            </Badge>
          </div>
          <p className="text-xs text-muted-foreground">
            Mọi chỉnh sửa tại đây được lưu chung với màn hình Rà soát chính tả
            và tự cập nhật sang bản nháp.
          </p>
        </div>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          onClick={onClose}
          disabled={isSaving}
          className="size-7 shrink-0 p-0"
          aria-label="Đóng chỉnh sửa"
        >
          <X className="size-4" />
        </Button>
      </div>

      {/* Navigation & Search Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="relative min-w-[200px] flex-1">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={searchQuery}
            onChange={(e) => {
              setSearchQuery(e.target.value);
              setShowOnlyModified(false);
            }}
            placeholder="Tìm nhanh đoạn cần sửa hoặc số trang..."
            className="h-8 pl-8 pr-7 text-xs"
          />
          {searchQuery && (
            <button
              type="button"
              onClick={() => setSearchQuery("")}
              aria-label="Xóa từ khóa"
              className="absolute top-1/2 right-2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
            >
              <X className="size-3.5" />
            </button>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {changes.length > 0 && (
            <Button
              type="button"
              variant={showOnlyModified ? "secondary" : "outline"}
              size="sm"
              className="h-8 text-xs"
              onClick={() => setShowOnlyModified((prev) => !prev)}
            >
              Đã sửa ({changes.length})
            </Button>
          )}

          {pages.length > 0 && !normalizedQuery && !showOnlyModified && (
            <div className="flex items-center gap-1">
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="size-8 p-0"
                disabled={pageIndex <= 0}
                onClick={() => goToPage(pages[pageIndex - 1])}
                aria-label="Trang trước"
              >
                <ChevronLeft className="size-3.5" />
              </Button>
              <select
                aria-label="Chọn trang cần chỉnh sửa"
                value={selectedPage}
                onChange={(e) => goToPage(Number(e.target.value))}
                className="h-8 rounded-md border border-border/70 bg-background px-2 text-xs tabular-nums text-foreground focus:border-primary focus:outline-hidden"
              >
                {pages.map((p) => (
                  <option key={p} value={p}>
                    Trang {p} / {pages[pages.length - 1]}
                  </option>
                ))}
              </select>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="size-8 p-0"
                disabled={pageIndex >= pages.length - 1}
                onClick={() => goToPage(pages[pageIndex + 1])}
                aria-label="Trang sau"
              >
                <ChevronRight className="size-3.5" />
              </Button>
            </div>
          )}
        </div>
      </div>

      {/* Units list */}
      <div className="space-y-3">
        {visibleUnits.length === 0 ? (
          <div className="rounded-lg border border-border/60 bg-muted/20 py-10 text-center text-xs text-muted-foreground">
            {normalizedQuery
              ? "Không tìm thấy đoạn văn nào khớp từ khóa."
              : showOnlyModified
                ? "Chưa có đoạn văn nào được thay đổi."
                : "Trang này không có khối văn bản chỉnh sửa được."}
          </div>
        ) : (
          visibleUnits.map((unit) => {
            const hasDraft = draftEdits.has(unit.evidence_id);
            const currentValue = hasDraft
              ? (draftEdits.get(unit.evidence_id) ?? "")
              : unit.text;
            const isModified = hasDraft && currentValue !== unit.text;
            const isMarkedDeleted =
              isModified && currentValue.trim() === "" && unit.text !== "";
            const isAlreadyEmpty = !isModified && unit.text.trim() === "";

            return (
              <div
                key={unit.evidence_id}
                className={cn(
                  "rounded-lg border p-3 space-y-2 transition-colors",
                  isMarkedDeleted
                    ? "border-destructive/40 bg-destructive/5"
                    : isModified
                      ? "border-primary/40 bg-primary/[0.03]"
                      : "border-border/60 bg-muted/15",
                )}
              >
                <div className="flex items-center justify-between gap-2 text-xs">
                  <div className="flex flex-wrap items-center gap-1.5 text-muted-foreground">
                    <span className="font-medium text-foreground">
                      Trang {unit.page}
                    </span>
                    <span>·</span>
                    <span>{formatUnitKind(unit)}</span>
                    {isMarkedDeleted && (
                      <Badge variant="destructive" className="text-xs">
                        Sẽ xóa đoạn rác
                      </Badge>
                    )}
                    {isModified && !isMarkedDeleted && (
                      <Badge variant="info" className="text-xs">
                        Đã sửa
                      </Badge>
                    )}
                    {isAlreadyEmpty && (
                      <Badge variant="secondary" className="text-xs">
                        Đã xóa trống
                      </Badge>
                    )}
                  </div>

                  <div className="flex shrink-0 items-center gap-1">
                    {onJumpToPage && (normalizedQuery || showOnlyModified) && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => onJumpToPage(unit.page)}
                        className="h-7 gap-1 px-2 text-xs text-muted-foreground hover:text-primary"
                        title={`Mở trang ${unit.page} bên tệp gốc`}
                      >
                        <Eye className="size-3.5" />
                        <span>Trang {unit.page}</span>
                      </Button>
                    )}
                    {isModified && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => handleRevertUnit(unit)}
                        className="h-7 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
                        title="Hoàn tác thay đổi ở đoạn này"
                      >
                        <RotateCcw className="size-3.5" />
                        <span>Hoàn tác</span>
                      </Button>
                    )}
                    {!isMarkedDeleted && unit.text.trim() !== "" && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => handleDeleteUnit(unit)}
                        className="h-7 gap-1 px-2 text-xs text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                        title="Xóa sạch đoạn rác (ví dụ dấu công văn đến)"
                      >
                        <Trash2 className="size-3.5" />
                        <span>Xóa đoạn</span>
                      </Button>
                    )}
                  </div>
                </div>

                {isMarkedDeleted ? (
                  <p className="rounded-md bg-background/70 px-3 py-2 text-xs text-muted-foreground line-through">
                    {unit.text}
                  </p>
                ) : (
                  <Textarea
                    value={currentValue}
                    onChange={(e) => handleUnitChange(unit, e.target.value)}
                    rows={Math.min(
                      8,
                      Math.max(2, Math.ceil(currentValue.length / 95)),
                    )}
                    placeholder="Nhập nội dung hoặc bấm Xóa đoạn nếu là ký tự rác..."
                    className="bg-background text-xs leading-relaxed"
                  />
                )}
              </div>
            );
          })
        )}
        {normalizedQuery && visibleUnits.length >= MAX_SEARCH_RESULTS && (
          <p className="text-center text-xs text-muted-foreground">
            Đang hiển thị {MAX_SEARCH_RESULTS} kết quả đầu tiên. Hãy nhập từ
            khóa cụ thể hơn.
          </p>
        )}
      </div>

      {/* Footer Save Bar */}
      <div className="sticky bottom-0 z-10 -mx-5 -mb-5 flex flex-wrap items-center justify-between gap-2 rounded-b-xl border-t border-border/60 bg-card/95 px-5 py-3 backdrop-blur-xs">
        <span className="text-xs text-muted-foreground">
          {changes.length > 0 ? (
            <>
              Có{" "}
              <strong className="text-foreground tabular-nums">
                {changes.length}
              </strong>{" "}
              vị trí thay đổi chưa lưu
            </>
          ) : (
            "Chưa có thay đổi nào."
          )}
        </span>

        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={onClose}
            disabled={isSaving}
            className="h-8 text-xs"
          >
            Hủy
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={isSaving || changes.length === 0}
            onClick={() => void onSave(changes)}
            className="h-8 gap-1.5 text-xs"
          >
            {isSaving ? (
              <Loader2 className="size-3.5 animate-spin" />
            ) : (
              <Save className="size-3.5" />
            )}
            <span>{isSaving ? "Đang lưu..." : "Lưu & cập nhật bản nháp"}</span>
          </Button>
        </div>
      </div>
    </div>
  );
}
