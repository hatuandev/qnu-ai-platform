import { Clock, Loader2 } from "lucide-react";
import { useEffect, useState } from "react";
import type { ResetSchedule, ResiliencePolicy } from "@/api/modelops/types";
import { Button } from "@/components/ui/button";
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
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

type QuotaPolicyDialogProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  policy: ResiliencePolicy | null | undefined;
  ownerName?: string | null;
  saving: boolean;
  onSave: (next: ResiliencePolicy) => Promise<void>;
};

const SCHEDULE_OPTIONS: { value: ResetSchedule; label: string }[] = [
  { value: "none", label: "Không tự nghỉ theo ngày" },
  { value: "daily_utc_00", label: "07:00 sáng VN (00:00 UTC · Cloudflare)" },
  { value: "daily_pt_00", label: "14:00–15:00 VN (00:00 PT · Gemini)" },
  { value: "daily_vn_00", label: "00:00 giờ VN (nội bộ / trong nước)" },
];

export function QuotaPolicyDialog({
  open,
  onOpenChange,
  policy,
  ownerName,
  saving,
  onSave,
}: QuotaPolicyDialogProps) {
  const [schedule, setSchedule] = useState<ResetSchedule>("none");
  const [tokenLimit, setTokenLimit] = useState("");
  const [requestLimit, setRequestLimit] = useState("");
  const [warnPct, setWarnPct] = useState("80");
  const [max429s, setMax429s] = useState("3");

  useEffect(() => {
    if (!open || !policy) return;
    setSchedule(policy.daily_reset_schedule ?? "none");
    setTokenLimit(
      policy.daily_token_limit != null ? String(policy.daily_token_limit) : "",
    );
    setRequestLimit(
      policy.daily_request_limit != null
        ? String(policy.daily_request_limit)
        : "",
    );
    setWarnPct(String(policy.warning_threshold_percent ?? 80));
    setMax429s(String(policy.daily_exhausted_after_429s ?? 3));
  }, [open, policy]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!policy) return;
    const parsedTokens = tokenLimit.trim()
      ? Math.max(1000, Math.floor(Number(tokenLimit)))
      : null;
    const parsedReqs = requestLimit.trim()
      ? Math.max(1, Math.floor(Number(requestLimit)))
      : null;
    const parsedWarn = Math.min(
      99,
      Math.max(50, Math.floor(Number(warnPct) || 80)),
    );
    const parsed429 = Math.min(
      20,
      Math.max(1, Math.floor(Number(max429s) || 3)),
    );

    await onSave({
      ...policy,
      daily_reset_schedule: schedule,
      daily_token_limit: Number.isFinite(parsedTokens) ? parsedTokens : null,
      daily_request_limit: Number.isFinite(parsedReqs) ? parsedReqs : null,
      warning_threshold_percent: parsedWarn,
      daily_exhausted_after_429s: parsed429,
    });
  };

  const enabled = schedule !== "none";

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[460px]">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-base">
            <Clock className="size-4 text-primary" />
            Hạn mức ngày & Tự động nghỉ chờ Reset
          </DialogTitle>
          <DialogDescription className="text-xs">
            {ownerName
              ? `Áp dụng cho toàn bộ kho khóa dùng chung "${ownerName}". Khi khóa chạm hạn mức hoặc gặp 429 hết quota ngày, hệ thống tự tạm ngưng đến đúng giờ reset rồi mở lại.`
              : "Khi khóa chạm hạn mức hoặc gặp 429 hết quota ngày, hệ thống tự tạm ngưng đến đúng giờ reset rồi tự mở lại."}
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
          <div className="space-y-1.5">
            <Label htmlFor="quota-schedule" className="text-xs font-medium">
              Mốc giờ reset ngày
            </Label>
            <Select
              value={schedule}
              onValueChange={(v) => setSchedule(v as ResetSchedule)}
            >
              <SelectTrigger id="quota-schedule" className="h-9 text-sm">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {SCHEDULE_OPTIONS.map((opt) => (
                  <SelectItem key={opt.value} value={opt.value}>
                    {opt.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {enabled && (
            <>
              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <Label htmlFor="quota-tokens" className="text-xs font-medium">
                    Giới hạn Token / khóa / ngày
                  </Label>
                  <Input
                    id="quota-tokens"
                    type="number"
                    min={1000}
                    step={1000}
                    placeholder="Để trống nếu không đặt"
                    value={tokenLimit}
                    onChange={(e) => setTokenLimit(e.target.value)}
                    className="h-9 text-sm"
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="quota-reqs" className="text-xs font-medium">
                    Giới hạn Lượt / khóa / ngày
                  </Label>
                  <Input
                    id="quota-reqs"
                    type="number"
                    min={1}
                    step={10}
                    placeholder="Để trống nếu không đặt"
                    value={requestLimit}
                    onChange={(e) => setRequestLimit(e.target.value)}
                    className="h-9 text-sm"
                  />
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <Label htmlFor="quota-warn" className="text-xs font-medium">
                    Cảnh báo "Gần hết" (%)
                  </Label>
                  <Input
                    id="quota-warn"
                    type="number"
                    min={50}
                    max={99}
                    value={warnPct}
                    onChange={(e) => setWarnPct(e.target.value)}
                    className="h-9 text-sm"
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="quota-429" className="text-xs font-medium">
                    Nghỉ đến giờ reset sau N lỗi 429
                  </Label>
                  <Input
                    id="quota-429"
                    type="number"
                    min={1}
                    max={20}
                    value={max429s}
                    onChange={(e) => setMax429s(e.target.value)}
                    className="h-9 text-sm"
                  />
                </div>
              </div>
            </>
          )}

          <DialogFooter className="pt-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => onOpenChange(false)}
              disabled={saving}
            >
              Hủy
            </Button>
            <Button type="submit" size="sm" disabled={saving || !policy}>
              {saving && <Loader2 className="size-3.5 animate-spin mr-1.5" />}
              Lưu cấu hình
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
