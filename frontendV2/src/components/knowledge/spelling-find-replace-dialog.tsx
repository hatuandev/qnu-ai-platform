import { AlertTriangle, ReplaceAll, RotateCcw, Search } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import type { Suggestion, TextUnit } from "@/api/ocr/requests";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  type FindReplaceBatch,
  type FindReplaceEdit,
  type FindReplaceMatch,
  findReplaceMatches,
  isNumericOnlyQuery,
} from "@/lib/spelling-find-replace";
import type { SuggestionDecision } from "@/lib/spelling-replacement-helpers";

type SpellingFindReplaceDialogProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  initialFindText?: string;
  units: TextUnit[];
  suggestions: Suggestion[];
  decisions: Map<string, SuggestionDecision>;
  extraReplaceEdits: Map<string, FindReplaceEdit>;
  replaceHistory: FindReplaceBatch[];
  isDisabled: boolean;
  onApplyBatch: (params: {
    findText: string;
    replacement: string;
    selectedMatches: FindReplaceMatch[];
  }) => void;
  onUndoLastBatch: () => void;
};

export function SpellingFindReplaceDialog({
  open,
  onOpenChange,
  initialFindText = "",
  units,
  suggestions,
  decisions,
  extraReplaceEdits,
  replaceHistory,
  isDisabled,
  onApplyBatch,
  onUndoLastBatch,
}: SpellingFindReplaceDialogProps) {
  const [findText, setFindText] = useState(initialFindText);
  const [replaceText, setReplaceText] = useState("");
  const [wholeWord, setWholeWord] = useState(true);
  const [matchCase, setMatchCase] = useState(false);
  const [deselectedIds, setDeselectedIds] = useState<Set<string>>(
    () => new Set(),
  );

  useEffect(() => {
    if (open) {
      if (initialFindText) {
        setFindText(initialFindText);
      }
      setDeselectedIds(new Set());
    }
  }, [open, initialFindText]);

  const { matches, totalFound } = useMemo(() => {
    if (!open || !findText.trim()) {
      return { matches: [], totalFound: 0 };
    }
    return findReplaceMatches({
      units,
      findText,
      wholeWord,
      matchCase,
      suggestions,
      decisions,
      existingExtraEdits: extraReplaceEdits,
    });
  }, [
    open,
    findText,
    wholeWord,
    matchCase,
    units,
    suggestions,
    decisions,
    extraReplaceEdits,
  ]);

  const selectedMatches = useMemo(
    () => matches.filter((m) => !deselectedIds.has(m.id)),
    [matches, deselectedIds],
  );

  const uniqueUnitCount = useMemo(
    () => new Set(matches.map((m) => m.evidence_id)).size,
    [matches],
  );

  const allSelected =
    matches.length > 0 && selectedMatches.length === matches.length;
  const isShortOrNumeric =
    findText.trim().length === 1 || isNumericOnlyQuery(findText);
  const canSubmit =
    !isDisabled &&
    findText.trim().length > 0 &&
    replaceText !== findText &&
    selectedMatches.length > 0;

  const toggleAll = () => {
    if (allSelected) {
      setDeselectedIds(new Set(matches.map((m) => m.id)));
    } else {
      setDeselectedIds(new Set());
    }
  };

  const toggleOne = (id: string) => {
    setDeselectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  const handleSubmit = () => {
    if (!canSubmit) return;
    onApplyBatch({
      findText,
      replacement: replaceText,
      selectedMatches,
    });
    setDeselectedIds(new Set());
  };

  const lastBatch = replaceHistory[replaceHistory.length - 1];

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex max-h-[85vh] flex-col gap-4 sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-base">
            <ReplaceAll className="size-4 text-primary" />
            <span>Tìm &amp; thay thế toàn tài liệu</span>
          </DialogTitle>
          <DialogDescription>
            Thay nhanh các lỗi OCR lặp lại trên cả đoạn văn và ô bảng (kể cả vị
            trí AI chưa gắn thẻ). Thay đổi chỉ ghi vào bản duyệt khi bạn bấm
            Hoàn tất duyệt.
          </DialogDescription>
        </DialogHeader>

        {/* Inputs */}
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor="fr-find-input" className="text-xs font-medium">
              Tìm chuỗi gốc
            </Label>
            <div className="relative">
              <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                id="fr-find-input"
                value={findText}
                onChange={(e) => {
                  setFindText(e.target.value);
                  setDeselectedIds(new Set());
                }}
                placeholder="VD: urom"
                className="h-9 pl-8 text-sm"
                autoFocus
              />
            </div>
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="fr-replace-input" className="text-xs font-medium">
              Thay bằng
            </Label>
            <Input
              id="fr-replace-input"
              value={replaceText}
              onChange={(e) => setReplaceText(e.target.value)}
              placeholder="VD: ươm (để trống để xóa)"
              className="h-9 text-sm"
              onKeyDown={(e) => {
                if (e.key === "Enter" && canSubmit) {
                  e.preventDefault();
                  handleSubmit();
                }
              }}
            />
          </div>
        </div>

        {/* Options & Undo bar */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-4">
            <div className="flex items-center gap-2">
              <Checkbox
                id="fr-whole-word"
                checked={wholeWord}
                onCheckedChange={(checked) => {
                  setWholeWord(Boolean(checked));
                  setDeselectedIds(new Set());
                }}
              />
              <Label
                htmlFor="fr-whole-word"
                className="cursor-pointer text-xs font-normal text-foreground"
              >
                Khớp nguyên từ
              </Label>
            </div>
            <div className="flex items-center gap-2">
              <Checkbox
                id="fr-match-case"
                checked={matchCase}
                onCheckedChange={(checked) => {
                  setMatchCase(Boolean(checked));
                  setDeselectedIds(new Set());
                }}
              />
              <Label
                htmlFor="fr-match-case"
                className="cursor-pointer text-xs font-normal text-foreground"
              >
                Phân biệt HOA/thường
              </Label>
            </div>
          </div>

          {lastBatch && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={onUndoLastBatch}
              disabled={isDisabled}
              className="h-7 gap-1.5 px-2 text-xs text-muted-foreground hover:text-foreground"
            >
              <RotateCcw className="size-3.5" />
              <span>
                Hoàn tác “{lastBatch.findText}” ({lastBatch.totalCount})
              </span>
            </Button>
          )}
        </div>

        {/* Safety warning for single-char or numeric queries */}
        {isShortOrNumeric && (
          <div className="flex items-start gap-2 rounded-lg bg-warning/10 px-3 py-2 text-xs text-warning-foreground">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning" />
            <span>
              Chuỗi tìm kiếm chỉ gồm số hoặc 1 ký tự — hãy kiểm tra kỹ danh sách
              xem trước bên dưới để tránh làm lệch số liệu hoặc mã ngành trong
              bảng.
            </span>
          </div>
        )}

        {/* Preview list */}
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg border border-border/70 bg-muted/20">
          <div className="flex items-center justify-between border-b border-border/60 bg-muted/40 px-3 py-2 text-xs">
            {findText.trim() ? (
              <div className="flex items-center gap-2">
                <Checkbox
                  checked={allSelected}
                  onCheckedChange={toggleAll}
                  disabled={matches.length === 0}
                  aria-label="Chọn hoặc bỏ chọn tất cả vị trí khớp"
                />
                <span className="font-medium text-foreground">
                  {totalFound > 0
                    ? `Tìm thấy ${totalFound} vị trí trên ${uniqueUnitCount} đoạn/ô bảng`
                    : "Không tìm thấy vị trí khớp nào"}
                </span>
                {totalFound > matches.length && (
                  <Badge variant="secondary" className="text-[11px]">
                    Hiển thị {matches.length} vị trí đầu
                  </Badge>
                )}
              </div>
            ) : (
              <span className="text-muted-foreground">
                Nhập chuỗi cần tìm để xem trước các vị trí thay thế.
              </span>
            )}
            {matches.length > 0 && (
              <span className="text-muted-foreground tabular-nums">
                Đã chọn {selectedMatches.length}/{matches.length}
              </span>
            )}
          </div>

          <div className="max-h-72 overflow-y-auto divide-y divide-border/50">
            {matches.map((item) => {
              const checked = !deselectedIds.has(item.id);
              const checkboxId = `fr-match-${item.id}`;
              return (
                <div
                  key={item.id}
                  className="flex items-start gap-2.5 px-3 py-2.5 text-xs transition-colors hover:bg-muted/40"
                >
                  <Checkbox
                    id={checkboxId}
                    checked={checked}
                    onCheckedChange={() => toggleOne(item.id)}
                    className="mt-0.5"
                  />
                  <label
                    htmlFor={checkboxId}
                    className="min-w-0 flex-1 cursor-pointer space-y-1"
                  >
                    <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                      <span className="font-medium text-foreground">
                        Trang {item.page}
                      </span>
                      <span>·</span>
                      <span>{item.locationLabel}</span>
                      {item.linkedSuggestionKey && (
                        <Badge
                          variant="secondary"
                          className="h-4 px-1.5 text-[10px]"
                        >
                          Khớp thẻ Cần dò
                        </Badge>
                      )}
                    </div>
                    <p className="break-words leading-5 text-foreground/90">
                      <span className="text-muted-foreground">
                        {item.beforeSnippet}
                      </span>
                      <span className="mx-0.5 rounded bg-destructive/15 px-1 py-0.5 font-medium text-destructive line-through">
                        {item.original}
                      </span>
                      {replaceText !== "" && (
                        <span className="mx-0.5 rounded bg-success/15 px-1 py-0.5 font-medium text-success">
                          {replaceText}
                        </span>
                      )}
                      <span className="text-muted-foreground">
                        {item.afterSnippet}
                      </span>
                    </p>
                  </label>
                </div>
              );
            })}
          </div>
        </div>

        <DialogFooter className="gap-2 sm:justify-between">
          <p className="text-xs text-muted-foreground">
            {extraReplaceEdits.size > 0
              ? `Đang chờ lưu: ${extraReplaceEdits.size} vị trí thay thế bổ sung.`
              : "Sẽ đồng bộ tự động với các thẻ gợi ý trùng khớp."}
          </p>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => onOpenChange(false)}
            >
              Đóng
            </Button>
            <Button
              type="button"
              size="sm"
              onClick={handleSubmit}
              disabled={!canSubmit}
              className="gap-1.5"
            >
              <ReplaceAll className="size-3.5" />
              <span>
                {replaceText === ""
                  ? `Xóa ${selectedMatches.length} vị trí`
                  : `Thay thế ${selectedMatches.length} vị trí`}
              </span>
            </Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
