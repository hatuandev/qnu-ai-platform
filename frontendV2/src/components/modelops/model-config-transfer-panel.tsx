import { useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  FileJson,
  Info,
  KeyRound,
  Loader2,
  Lock,
  Upload,
  X,
} from "lucide-react";
import { useRef, useState } from "react";
import { toast } from "sonner";
import { ApiProblemError } from "@/api/client";
import { modelopsKeys } from "@/api/modelops/queries";
import {
  downloadModelOpsConfig,
  importModelOpsConfig,
  type ModelConfigImportReport,
} from "@/api/modelops/requests";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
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
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

function formatError(err: unknown, fallback: string): string {
  if (err instanceof ApiProblemError) return err.message || fallback;
  if (err instanceof Error && err.message) return err.message;
  return fallback;
}

export function ModelConfigTransferPanel() {
  const queryClient = useQueryClient();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [isExporting, setIsExporting] = useState(false);
  const [exportDialogOpen, setExportDialogOpen] = useState(false);
  const [exportIncludeSecrets, setExportIncludeSecrets] = useState(true);
  const [exportPassword, setExportPassword] = useState("");
  const [exportPasswordError, setExportPasswordError] = useState<string | null>(
    null,
  );
  const [selectedFileName, setSelectedFileName] = useState<string | null>(null);
  const [parsedConfig, setParsedConfig] = useState<Record<
    string,
    unknown
  > | null>(null);
  const [mode, setMode] = useState<"merge" | "skip_existing">("merge");
  const [applyDefaults, setApplyDefaults] = useState(true);
  const [isPreviewing, setIsPreviewing] = useState(false);
  const [isApplying, setIsApplying] = useState(false);
  const [preview, setPreview] = useState<ModelConfigImportReport | null>(null);
  const [appliedReport, setAppliedReport] =
    useState<ModelConfigImportReport | null>(null);

  const runPreview = async (
    configObj: Record<string, unknown>,
    nextMode: "merge" | "skip_existing",
    nextApplyDefaults: boolean,
  ) => {
    setIsPreviewing(true);
    setAppliedReport(null);
    try {
      const rep = await importModelOpsConfig({
        config: configObj,
        mode: nextMode,
        apply_defaults: nextApplyDefaults,
        dry_run: true,
      });
      setPreview(rep);
    } catch (err) {
      setPreview(null);
      toast.error(
        formatError(err, "Tệp cấu hình không đúng định dạng ModelOps."),
      );
    } finally {
      setIsPreviewing(false);
    }
  };

  const openExportDialog = () => {
    setExportPassword("");
    setExportPasswordError(null);
    setExportIncludeSecrets(true);
    setExportDialogOpen(true);
  };

  const handleConfirmExport = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (isExporting) return;
    if (exportIncludeSecrets && !exportPassword.trim()) {
      setExportPasswordError("Vui lòng nhập mật khẩu đăng nhập hiện tại.");
      return;
    }

    setIsExporting(true);
    setExportPasswordError(null);
    try {
      const { fileName } = await downloadModelOpsConfig({
        includeSecrets: exportIncludeSecrets,
        password: exportIncludeSecrets ? exportPassword : undefined,
      });
      setExportDialogOpen(false);
      setExportPassword("");
      toast.success(`Đã tải tệp cấu hình: ${fileName}`);
    } catch (err) {
      const msg = formatError(err, "Không thể xuất tệp cấu hình mô hình.");
      if (exportIncludeSecrets) {
        setExportPasswordError(msg);
      } else {
        toast.error(msg);
      }
    } finally {
      setIsExporting(false);
    }
  };

  const handleFileSelected = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      const json = JSON.parse(text) as unknown;
      if (!json || typeof json !== "object" || Array.isArray(json)) {
        throw new Error("Nội dung JSON phải là một đối tượng cấu hình hợp lệ.");
      }
      const configObj = json as Record<string, unknown>;
      setSelectedFileName(file.name);
      setParsedConfig(configObj);
      await runPreview(configObj, mode, applyDefaults);
    } catch (err) {
      setSelectedFileName(null);
      setParsedConfig(null);
      setPreview(null);
      toast.error(
        formatError(err, "Không thể đọc tệp JSON. Vui lòng kiểm tra cú pháp."),
      );
    } finally {
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
    }
  };

  const handleClearFile = () => {
    setSelectedFileName(null);
    setParsedConfig(null);
    setPreview(null);
    setAppliedReport(null);
  };

  const handleApplyImport = async () => {
    if (!parsedConfig || isApplying) return;
    setIsApplying(true);
    try {
      const result = await importModelOpsConfig({
        config: parsedConfig,
        mode,
        apply_defaults: applyDefaults,
        dry_run: false,
      });
      setAppliedReport(result);
      setPreview(null);
      await queryClient.invalidateQueries({ queryKey: modelopsKeys.all });
      toast.success("Đã nhập cấu hình mô hình thành công!");
    } catch (err) {
      toast.error(formatError(err, "Không thể áp dụng tệp cấu hình mô hình."));
    } finally {
      setIsApplying(false);
    }
  };

  const activeReport = appliedReport ?? preview;
  const totalChanges = activeReport
    ? activeReport.connections_created.length +
      activeReport.connections_updated.length +
      activeReport.models_created.length +
      activeReport.models_updated.length +
      activeReport.defaults_applied.length +
      activeReport.keys_imported
    : 0;

  return (
    <>
      <Card className="shadow-2xs">
        <CardHeader className="pb-4 border-b border-border/60">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <FileJson className="size-4 text-primary shrink-0" />
              <div>
                <CardTitle className="text-sm font-semibold">
                  Xuất / Nhập cấu hình mô hình
                </CardTitle>
                <CardDescription className="text-xs mt-0.5">
                  Sao lưu hoặc chuyển nhanh danh sách nhà cung cấp, mô hình,
                  khóa API và mặc định hệ thống qua tệp JSON.
                </CardDescription>
              </div>
            </div>

            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-8 text-xs gap-1.5 shrink-0"
              onClick={openExportDialog}
              disabled={isExporting}
            >
              <Download className="size-3.5" />
              <span>Tải file cấu hình (.json)</span>
            </Button>
          </div>
        </CardHeader>

        <CardContent className="p-4 sm:p-5 space-y-4 text-xs">
          <div className="flex items-start gap-2 text-muted-foreground leading-relaxed">
            <Info className="size-4 shrink-0 text-primary mt-0.5" />
            <p>
              Khi xuất kèm <strong className="text-foreground">khóa API</strong>
              , hệ thống yêu cầu xác nhận mật khẩu hiện tại. Khi nhập lại, các
              khóa đã có cùng tên sẽ được cập nhật an toàn mà không tạo trùng
              lặp.
            </p>
          </div>

          {/* Import controls */}
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pt-1">
            <div className="flex flex-wrap items-center gap-2.5">
              <input
                ref={fileInputRef}
                type="file"
                accept=".json,application/json"
                className="hidden"
                onChange={(e) => void handleFileSelected(e)}
              />
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-8 text-xs gap-1.5"
                onClick={() => fileInputRef.current?.click()}
                disabled={isPreviewing || isApplying}
              >
                <Upload className="size-3.5" />
                <span>Chọn tệp JSON để nhập</span>
              </Button>

              {selectedFileName && (
                <span className="inline-flex items-center gap-1.5 text-xs text-foreground bg-muted/60 border border-border/60 rounded-md px-2.5 py-1">
                  <FileJson className="size-3.5 text-primary shrink-0" />
                  <span className="max-w-[200px] truncate">
                    {selectedFileName}
                  </span>
                  <button
                    type="button"
                    aria-label="Bỏ chọn tệp"
                    onClick={handleClearFile}
                    className="text-muted-foreground hover:text-foreground"
                  >
                    <X className="size-3.5" />
                  </button>
                </span>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <Select
                value={mode}
                onValueChange={(v) => {
                  const next = v as "merge" | "skip_existing";
                  setMode(next);
                  if (parsedConfig) {
                    void runPreview(parsedConfig, next, applyDefaults);
                  }
                }}
                disabled={isPreviewing || isApplying}
              >
                <SelectTrigger className="h-8 w-[195px] text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="merge" className="text-xs">
                    Gộp & cập nhật (Khuyên dùng)
                  </SelectItem>
                  <SelectItem value="skip_existing" className="text-xs">
                    Chỉ thêm mới, giữ nguyên cũ
                  </SelectItem>
                </SelectContent>
              </Select>

              <div className="flex items-center gap-2">
                <Checkbox
                  id="apply-model-defaults"
                  checked={applyDefaults}
                  onCheckedChange={(checked) => {
                    const next = Boolean(checked);
                    setApplyDefaults(next);
                    if (parsedConfig) {
                      void runPreview(parsedConfig, mode, next);
                    }
                  }}
                  disabled={isPreviewing || isApplying}
                />
                <Label
                  htmlFor="apply-model-defaults"
                  className="text-xs font-normal cursor-pointer"
                >
                  Áp dụng mô hình mặc định
                </Label>
              </div>
            </div>
          </div>

          {/* Preview loading */}
          {isPreviewing && (
            <div className="flex items-center gap-2 text-muted-foreground py-2">
              <Loader2 className="size-3.5 animate-spin text-primary" />
              <span>Đang kiểm tra và xem trước thay đổi...</span>
            </div>
          )}

          {/* Preview / Applied summary */}
          {activeReport && !isPreviewing && (
            <div className="rounded-lg border border-border/60 bg-muted/25 p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 font-semibold text-foreground">
                  {appliedReport ? (
                    <>
                      <CheckCircle2 className="size-4 text-emerald-600 shrink-0" />
                      <span>Đã áp dụng cấu hình vào hệ thống</span>
                    </>
                  ) : (
                    <>
                      <Info className="size-4 text-primary shrink-0" />
                      <span>Xem trước thay đổi trước khi áp dụng</span>
                    </>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <Badge variant="outline" className="text-xs bg-background">
                    Nhà cung cấp: +{activeReport.connections_created.length} mới
                    / {activeReport.connections_updated.length} cập nhật
                  </Badge>
                  <Badge variant="outline" className="text-xs bg-background">
                    Mô hình: +{activeReport.models_created.length} mới /{" "}
                    {activeReport.models_updated.length} cập nhật
                  </Badge>
                  {activeReport.keys_imported > 0 && (
                    <Badge variant="outline" className="text-xs bg-background">
                      <KeyRound className="size-3 mr-1" />
                      Khóa API: {activeReport.keys_imported}
                    </Badge>
                  )}
                  {activeReport.defaults_applied.length > 0 && (
                    <Badge variant="outline" className="text-xs bg-background">
                      Mặc định: {activeReport.defaults_applied.length} mục
                    </Badge>
                  )}
                </div>
              </div>

              {activeReport.providers_needing_keys.length > 0 && (
                <div className="flex items-start gap-2 text-amber-700 dark:text-amber-400 bg-amber-500/10 border border-amber-500/20 rounded-md p-2.5">
                  <AlertTriangle className="size-4 shrink-0 mt-0.5" />
                  <p className="leading-relaxed">
                    Các kết nối chưa có khóa API cần bổ sung sau khi nhập:{" "}
                    <strong>
                      {activeReport.providers_needing_keys.join(", ")}
                    </strong>
                    .
                  </p>
                </div>
              )}

              {activeReport.warnings.length > 0 && (
                <ul className="list-disc pl-4 space-y-1 text-muted-foreground">
                  {activeReport.warnings.map((w) => (
                    <li key={w}>{w}</li>
                  ))}
                </ul>
              )}

              {!appliedReport && (
                <div className="flex items-center justify-between gap-3 pt-1">
                  <span className="text-muted-foreground">
                    {totalChanges > 0
                      ? "Nhấn áp dụng để ghi nhận cấu hình vào hệ thống."
                      : "Không có thay đổi mới nào so với cấu hình hiện tại."}
                  </span>
                  <div className="flex items-center gap-2">
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="h-8 text-xs"
                      onClick={handleClearFile}
                      disabled={isApplying}
                    >
                      Hủy
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      className="h-8 text-xs gap-1.5"
                      onClick={() => void handleApplyImport()}
                      disabled={isApplying}
                    >
                      {isApplying ? (
                        <Loader2 className="size-3.5 animate-spin" />
                      ) : (
                        <Upload className="size-3.5" />
                      )}
                      <span>
                        {isApplying ? "Đang nhập..." : "Áp dụng cấu hình"}
                      </span>
                    </Button>
                  </div>
                </div>
              )}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Confirm Password Dialog (9router-style) */}
      <Dialog
        open={exportDialogOpen}
        onOpenChange={(open) => {
          if (!isExporting) {
            setExportDialogOpen(open);
            if (!open) {
              setExportPassword("");
              setExportPasswordError(null);
            }
          }
        }}
      >
        <DialogContent className="sm:max-w-[420px]">
          <form onSubmit={(e) => void handleConfirmExport(e)}>
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2 text-base">
                <Lock className="size-4 text-primary shrink-0" />
                <span>Xác nhận mật khẩu</span>
              </DialogTitle>
              <DialogDescription className="text-xs leading-relaxed pt-1">
                {exportIncludeSecrets
                  ? "Nhập mật khẩu đăng nhập hiện tại để xuất tệp cấu hình kèm đầy đủ khóa API."
                  : "Tệp xuất sẽ chỉ gồm thông tin kết nối, mô hình và mặc định hệ thống (không gồm khóa API)."}
              </DialogDescription>
            </DialogHeader>

            <div className="py-4 space-y-3.5">
              <div className="flex items-center gap-2">
                <Checkbox
                  id="export-include-secrets"
                  checked={exportIncludeSecrets}
                  onCheckedChange={(checked) => {
                    setExportIncludeSecrets(Boolean(checked));
                    setExportPasswordError(null);
                  }}
                  disabled={isExporting}
                />
                <Label
                  htmlFor="export-include-secrets"
                  className="text-xs font-medium cursor-pointer"
                >
                  Bao gồm khóa API (để khôi phục 1 bước trên máy mới)
                </Label>
              </div>

              {exportIncludeSecrets && (
                <div className="space-y-1.5">
                  <Label
                    htmlFor="export-confirm-password"
                    className="text-xs text-muted-foreground"
                  >
                    Mật khẩu hiện tại
                  </Label>
                  <Input
                    id="export-confirm-password"
                    type="password"
                    autoFocus
                    autoComplete="current-password"
                    placeholder="Nhập mật khẩu đăng nhập..."
                    value={exportPassword}
                    onChange={(e) => {
                      setExportPassword(e.target.value);
                      if (exportPasswordError) setExportPasswordError(null);
                    }}
                    disabled={isExporting}
                    className="h-9 text-sm"
                  />
                  {exportPasswordError && (
                    <p
                      role="alert"
                      className="text-xs text-destructive font-medium"
                    >
                      {exportPasswordError}
                    </p>
                  )}
                </div>
              )}
            </div>

            <DialogFooter className="gap-2 sm:gap-2">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-8 text-xs"
                onClick={() => setExportDialogOpen(false)}
                disabled={isExporting}
              >
                Hủy
              </Button>
              <Button
                type="submit"
                size="sm"
                className="h-8 text-xs gap-1.5"
                disabled={isExporting}
              >
                {isExporting ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <Download className="size-3.5" />
                )}
                <span>
                  {isExporting ? "Đang xuất..." : "Xác nhận & Tải xuống"}
                </span>
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}
