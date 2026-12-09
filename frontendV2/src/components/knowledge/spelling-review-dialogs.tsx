import {
  BadgeCheck,
  CheckCheck,
  Loader2,
  ShieldAlert,
  Sparkles,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";

export interface RecheckDialogMode {
  retry: boolean;
  force?: boolean;
}

interface SpellingReviewDialogsProps {
  pendingApprovableCount: number;
  withheldCount: number;
  appliedCount: number;
  ignoredCount: number;
  remaining: number;
  unitCount: number;
  isCheckRunning: boolean;
  isReviewed: boolean;
  isSaving: boolean;
  isBulkIgnorePending: boolean;
  isRerunPending: boolean;
  isAckPending: boolean;
  isApplyAllOpen: boolean;
  onApplyAllOpenChange: (open: boolean) => void;
  onConfirmApplyAll: () => void;
  isIgnoreAllOpen: boolean;
  onIgnoreAllOpenChange: (open: boolean) => void;
  onConfirmIgnoreAll: () => void;
  isCompleteOpen: boolean;
  onCompleteOpenChange: (open: boolean) => void;
  onConfirmComplete: () => void;
  recheckMode: RecheckDialogMode | null;
  onCloseRecheck: () => void;
  onConfirmRecheck: () => void;
  isAckOpen: boolean;
  onAckOpenChange: (open: boolean) => void;
  ackReason: string;
  onAckReasonChange: (value: string) => void;
  onConfirmAck: () => void;
}

export function SpellingReviewDialogs({
  pendingApprovableCount,
  withheldCount,
  appliedCount,
  ignoredCount,
  remaining,
  unitCount,
  isCheckRunning,
  isReviewed,
  isSaving,
  isBulkIgnorePending,
  isRerunPending,
  isAckPending,
  isApplyAllOpen,
  onApplyAllOpenChange,
  onConfirmApplyAll,
  isIgnoreAllOpen,
  onIgnoreAllOpenChange,
  onConfirmIgnoreAll,
  isCompleteOpen,
  onCompleteOpenChange,
  onConfirmComplete,
  recheckMode,
  onCloseRecheck,
  onConfirmRecheck,
  isAckOpen,
  onAckOpenChange,
  ackReason,
  onAckReasonChange,
  onConfirmAck,
}: SpellingReviewDialogsProps) {
  return (
    <>
      <Dialog open={isApplyAllOpen} onOpenChange={onApplyAllOpenChange}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Áp dụng nhanh đề xuất chờ duyệt</DialogTitle>
            <DialogDescription>
              Bạn sắp áp dụng toàn bộ {pendingApprovableCount} đề xuất ở tab Chờ
              duyệt.
              {withheldCount > 0
                ? ` ${withheldCount} mục ở tab Cần dò vẫn được giữ nguyên để bạn kiểm tra riêng.`
                : ""}
            </DialogDescription>
          </DialogHeader>
          <p className="rounded-lg border border-border/60 bg-muted/30 p-3 text-xs text-muted-foreground">
            Các thay đổi được ghi nhận tạm trên màn hình (vẫn có thể Hoàn tác
            từng mục) và chỉ lưu chính thức khi bạn bấm Hoàn tất duyệt.
          </p>
          <DialogFooter className="gap-2">
            <Button
              variant="outline"
              onClick={() => onApplyAllOpenChange(false)}
              disabled={isSaving}
            >
              Hủy
            </Button>
            <Button onClick={onConfirmApplyAll} disabled={isSaving}>
              <CheckCheck className="size-3.5" />
              Xác nhận áp dụng ({pendingApprovableCount})
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={isIgnoreAllOpen} onOpenChange={onIgnoreAllOpenChange}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Bỏ qua tất cả gợi ý còn lại</DialogTitle>
            <DialogDescription>
              Bạn sắp đánh dấu bỏ qua toàn bộ {remaining} vị trí chưa xử lý ở
              lượt soát này. Văn bản gốc tại các vị trí này sẽ được giữ nguyên.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter className="gap-2">
            <Button
              variant="outline"
              onClick={() => onIgnoreAllOpenChange(false)}
              disabled={isBulkIgnorePending}
            >
              Hủy
            </Button>
            <Button
              variant="secondary"
              onClick={onConfirmIgnoreAll}
              disabled={isBulkIgnorePending}
            >
              {isBulkIgnorePending && (
                <Loader2 className="size-3.5 animate-spin" />
              )}
              Xác nhận bỏ qua ({remaining})
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={isCompleteOpen} onOpenChange={onCompleteOpenChange}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Hoàn tất duyệt chính tả</DialogTitle>
            <DialogDescription>
              {appliedCount > 0
                ? `${appliedCount} vị trí đã áp dụng sẽ được ghi vào văn bản. `
                : "Nội dung văn bản được giữ nguyên. "}
              {ignoredCount > 0
                ? `${ignoredCount} vị trí đã bỏ qua không thay đổi văn bản. `
                : ""}
              Lượt soát này sẽ được đánh dấu đã duyệt.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-1.5 rounded-lg border border-border/60 bg-muted/30 p-3 text-xs text-muted-foreground">
            <p>Toàn bộ gợi ý của lượt soát đã được xử lý.</p>
            {appliedCount > 0 && (
              <p>
                Sau khi duyệt, hệ thống chuẩn bị nội dung từ văn bản đã sửa để
                dùng cho trả lời.
              </p>
            )}
          </div>
          <DialogFooter className="gap-2">
            <Button
              variant="ghost"
              onClick={() => onCompleteOpenChange(false)}
              disabled={isSaving}
            >
              Tiếp tục xem
            </Button>
            <Button onClick={onConfirmComplete} disabled={isSaving}>
              {isSaving ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <BadgeCheck className="size-3.5" />
              )}
              Hoàn tất duyệt
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={recheckMode !== null}
        onOpenChange={(open) => {
          if (!open) onCloseRecheck();
        }}
      >
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>
              {isCheckRunning
                ? "Dừng và rà soát lại bằng AI"
                : recheckMode?.force
                  ? "Rà soát lại bằng AI"
                  : recheckMode?.retry
                    ? "Soát lại chính tả"
                    : "Soát chính tả"}
            </DialogTitle>
            <DialogDescription>
              {isCheckRunning
                ? `Hệ thống sẽ dừng lượt soát đang chạy và khởi động lượt rà soát mới trên toàn bộ ${unitCount} đoạn văn.`
                : recheckMode?.force
                  ? `Hệ thống sẽ dùng cấu hình AI hiện tại để rà soát mới lại toàn bộ ${unitCount} đoạn văn của bản này.`
                  : recheckMode?.retry
                    ? "Hệ thống sẽ soát các đoạn còn thiếu. Nếu cấu hình soát đã đổi, hệ thống sẽ kiểm tra lại toàn bộ."
                    : `Hệ thống sẽ soát toàn bộ ${unitCount} đoạn văn.`}
            </DialogDescription>
          </DialogHeader>
          {(recheckMode?.force || recheckMode?.retry) && (
            <p className="text-xs text-muted-foreground">
              {recheckMode.force
                ? isReviewed
                  ? "Bản đã duyệt trước đó vẫn được giữ trong lịch sử; kết quả soát mới sẽ kiểm tra trên nội dung hiện tại."
                  : "Lưu ý: Các quyết định tạm thời chưa lưu trên màn hình sẽ được làm mới khi có kết quả soát mới."
                : "Lần soát lỗi trước được giữ lại trong lịch sử; kết quả mới sẽ hiển thị khi hoàn tất."}
            </p>
          )}
          <DialogFooter>
            <Button
              variant="outline"
              onClick={onCloseRecheck}
              disabled={isRerunPending}
            >
              Hủy
            </Button>
            <Button onClick={onConfirmRecheck} disabled={isRerunPending}>
              {isRerunPending ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Sparkles className="size-3.5" />
              )}
              Bắt đầu soát
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={isAckOpen} onOpenChange={onAckOpenChange}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Xác nhận cảnh báo ảnh OCR</DialogTitle>
            <DialogDescription>
              Xác nhận cho phép xuất bản tài liệu dù còn ảnh chưa đọc được. Hành
              động này được ghi nhật ký cùng lý do.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-1.5">
            <label
              htmlFor="ocr-warning-ack-reason"
              className="text-xs font-medium text-foreground"
            >
              Lý do xác nhận
            </label>
            <Textarea
              id="ocr-warning-ack-reason"
              value={ackReason}
              onChange={(event) => onAckReasonChange(event.target.value)}
              placeholder="Ví dụ: Ảnh lỗi chỉ là logo hoặc trang trí, không chứa nội dung cần trả lời."
              rows={3}
              maxLength={500}
              className="text-xs"
            />
            <p className="text-xs text-muted-foreground">Tối thiểu 5 ký tự.</p>
          </div>
          <DialogFooter>
            <Button
              variant="outline"
              disabled={isAckPending}
              onClick={() => onAckOpenChange(false)}
            >
              Hủy
            </Button>
            <Button
              disabled={isAckPending || ackReason.trim().length < 5}
              onClick={onConfirmAck}
            >
              {isAckPending ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <ShieldAlert className="size-3.5" />
              )}
              Xác nhận
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
