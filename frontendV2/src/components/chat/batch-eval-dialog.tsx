import {
  AlertCircle,
  CheckCircle2,
  Download,
  FileSpreadsheet,
  Loader2,
  RotateCcw,
  Square,
  Upload,
  XCircle,
} from "lucide-react";
import { useRef, useState } from "react";
import { toast } from "sonner";
import { ApiProblemError } from "@/api/client";
import {
  type BatchEvalJobResponse,
  type BatchEvalPreviewResponse,
  cancelBatchEvalJob,
  downloadBatchEvalTemplate,
  downloadBatchEvalZip,
  previewBatchEvalFile,
  startBatchEvalJob,
} from "@/api/conversations";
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
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

interface BatchEvalDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workspaceId: string | null;
  assistantId: string | null;
  assistantName: string;
  modelLabel: string;
  selectedModel?: string | null;
  selectedProviderId?: string | null;
  job: BatchEvalJobResponse | null;
  onJobChange: (job: BatchEvalJobResponse | null) => void;
}

function errorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiProblemError) return err.message || fallback;
  if (err instanceof Error && err.message) return err.message;
  return fallback;
}

export function BatchEvalDialog({
  open,
  onOpenChange,
  workspaceId,
  assistantId,
  assistantName,
  modelLabel,
  selectedModel,
  selectedProviderId,
  job,
  onJobChange,
}: BatchEvalDialogProps) {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<BatchEvalPreviewResponse | null>(null);
  const [isParsing, setIsParsing] = useState(false);
  const [parseError, setParseError] = useState<string | null>(null);
  const [includeDocs, setIncludeDocs] = useState(true);
  const [questionsPerFile, setQuestionsPerFile] = useState("25");
  const [isStarting, setIsStarting] = useState(false);
  const [isCancelling, setIsCancelling] = useState(false);
  const [isDownloading, setIsDownloading] = useState(false);
  const [isDownloadingTemplate, setIsDownloadingTemplate] = useState(false);

  const handleFileSelected = async (file: File | null) => {
    setSelectedFile(file);
    setPreview(null);
    setParseError(null);
    if (!file || !workspaceId) return;
    setIsParsing(true);
    try {
      const res = await previewBatchEvalFile(workspaceId, file);
      setPreview(res);
    } catch (err) {
      setParseError(errorMessage(err, "Không đọc được tệp câu hỏi tải lên."));
    } finally {
      setIsParsing(false);
    }
  };

  const handleDownloadTemplate = async () => {
    if (!workspaceId || isDownloadingTemplate) return;
    setIsDownloadingTemplate(true);
    try {
      await downloadBatchEvalTemplate(workspaceId);
      toast.success("Đã tải tệp Excel mẫu.");
    } catch (err) {
      toast.error(errorMessage(err, "Không thể tải tệp mẫu lúc này."));
    } finally {
      setIsDownloadingTemplate(false);
    }
  };

  const handleStart = async () => {
    if (!workspaceId || !assistantId || !selectedFile || isStarting) return;
    setIsStarting(true);
    try {
      const started = await startBatchEvalJob(workspaceId, {
        file: selectedFile,
        assistantId,
        model: selectedModel,
        providerId: selectedProviderId,
        includeDocs,
        questionsPerFile: Number(questionsPerFile),
      });
      onJobChange(started);
      toast.success(
        `Đã bắt đầu kiểm thử ${started.total} câu hỏi ở chế độ nền.`,
      );
    } catch (err) {
      toast.error(errorMessage(err, "Không thể bắt đầu kiểm thử hàng loạt."));
    } finally {
      setIsStarting(false);
    }
  };

  const handleCancel = async () => {
    if (!workspaceId || !job || isCancelling) return;
    setIsCancelling(true);
    try {
      const updated = await cancelBatchEvalJob(workspaceId, job.job_id);
      onJobChange(updated);
      toast.info("Đang dừng sau câu hiện tại và đóng gói kết quả đã chạy...");
    } catch (err) {
      toast.error(errorMessage(err, "Không thể gửi yêu cầu dừng lúc này."));
    } finally {
      setIsCancelling(false);
    }
  };

  const handleDownloadZip = async () => {
    if (!workspaceId || !job || isDownloading) return;
    setIsDownloading(true);
    try {
      await downloadBatchEvalZip(workspaceId, job.job_id, job.zip_filename);
      toast.success("Đã tải gói ZIP kết quả đối chiếu.");
    } catch (err) {
      toast.error(errorMessage(err, "Không thể tải gói kết quả lúc này."));
    } finally {
      setIsDownloading(false);
    }
  };

  const handleReset = () => {
    onJobChange(null);
    setSelectedFile(null);
    setPreview(null);
    setParseError(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
  };

  const isRunning = job?.status === "running";

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <FileSpreadsheet className="size-5 text-primary" />
            <span>Kiểm thử hàng loạt từ Excel</span>
          </DialogTitle>
          <DialogDescription>
            Chạy bộ câu hỏi qua trợ lý <strong>{assistantName}</strong> (
            {modelLabel}) và đóng gói tệp ZIP gồm tài liệu Markdown gốc cùng kết
            quả hỏi/đáp để đối chiếu bằng ChatGPT hoặc Gemini.
          </DialogDescription>
        </DialogHeader>

        {!job ? (
          <div className="space-y-4 py-1">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-muted-foreground">
                Hỗ trợ tệp <code>.xlsx</code> hoặc <code>.zip</code> chứa nhiều
                tệp <code>.xlsx</code> (tối đa 500 câu/lượt).
              </span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-8 gap-1.5 text-xs shrink-0"
                onClick={() => void handleDownloadTemplate()}
                disabled={!workspaceId || isDownloadingTemplate}
              >
                {isDownloadingTemplate ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <Download className="size-3.5" />
                )}
                <span>Tải file mẫu</span>
              </Button>
            </div>

            <input
              ref={fileInputRef}
              type="file"
              accept=".xlsx,.zip"
              className="hidden"
              onChange={(e) =>
                void handleFileSelected(e.target.files?.[0] ?? null)
              }
            />

            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              className="w-full rounded-lg border border-dashed border-border hover:border-primary/60 hover:bg-muted/30 transition-colors p-5 text-center space-y-1.5"
            >
              <Upload className="size-6 mx-auto text-muted-foreground" />
              <div className="text-sm font-medium text-foreground">
                {selectedFile
                  ? selectedFile.name
                  : "Chọn tệp Excel (.xlsx) hoặc gói nén (.zip)"}
              </div>
              <p className="text-xs text-muted-foreground">
                Chỉ cần 2 cột <strong>STT</strong> và <strong>Câu hỏi</strong>{" "}
                (tự nhận diện thêm cột Nhóm / Đáp án tham chiếu nếu có).
              </p>
            </button>

            {isParsing && (
              <div className="flex items-center gap-2 text-xs text-muted-foreground">
                <Loader2 className="size-3.5 animate-spin text-primary" />
                <span>Đang phân tích tệp câu hỏi...</span>
              </div>
            )}

            {parseError && (
              <div className="flex items-start gap-2 rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">
                <AlertCircle className="size-4 shrink-0 mt-0.5" />
                <span>{parseError}</span>
              </div>
            )}

            {preview && (
              <div className="space-y-2.5">
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <Badge variant="secondary" className="text-xs tabular-nums">
                    {preview.total_questions.toLocaleString("vi-VN")} câu hỏi
                  </Badge>
                  {preview.files_count > 1 && (
                    <Badge variant="outline" className="text-xs tabular-nums">
                      {preview.files_count} tệp Excel
                    </Badge>
                  )}
                  {preview.has_reference_answers && (
                    <Badge variant="outline" className="text-xs">
                      Có cột đáp án tham chiếu
                    </Badge>
                  )}
                  {preview.detected_columns.question && (
                    <span className="text-muted-foreground">
                      Cột câu hỏi:{" "}
                      <strong>{preview.detected_columns.question}</strong>
                    </span>
                  )}
                </div>

                <div className="rounded-lg border border-border overflow-hidden">
                  <div className="max-h-44 overflow-y-auto divide-y divide-border/60 text-xs">
                    {preview.preview.map((item) => (
                      <div key={item.index} className="px-3 py-2 space-y-0.5">
                        <div className="flex items-center gap-2 text-muted-foreground">
                          <span className="font-mono">{item.code}</span>
                          {item.group && <span>· {item.group}</span>}
                        </div>
                        <p className="text-foreground line-clamp-2">
                          {item.question}
                        </p>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            )}

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1 border-t border-border/60">
              <div className="flex items-start gap-2.5 pt-1">
                <Checkbox
                  id="batch-eval-include-docs"
                  checked={includeDocs}
                  onCheckedChange={(checked) =>
                    setIncludeDocs(checked === true)
                  }
                />
                <div className="space-y-0.5 leading-tight">
                  <Label
                    htmlFor="batch-eval-include-docs"
                    className="text-sm font-medium cursor-pointer"
                  >
                    Đính kèm tài liệu nguồn (.md)
                  </Label>
                  <p className="text-xs text-muted-foreground">
                    Gom toàn bộ tài liệu đang xuất bản của trợ lý vào thư mục{" "}
                    <code>docs/</code>.
                  </p>
                </div>
              </div>

              <div className="space-y-1">
                <Label
                  htmlFor="batch-eval-qpf"
                  className="text-xs text-muted-foreground"
                >
                  Số câu mỗi tệp hỏi/đáp (.md)
                </Label>
                <Select
                  value={questionsPerFile}
                  onValueChange={setQuestionsPerFile}
                >
                  <SelectTrigger id="batch-eval-qpf" className="h-9 text-sm">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="25">
                      25 câu / tệp (Khuyên dùng)
                    </SelectItem>
                    <SelectItem value="50">50 câu / tệp</SelectItem>
                    <SelectItem value="100">100 câu / tệp</SelectItem>
                    <SelectItem value="0">Gộp tất cả vào 1 tệp</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
          </div>
        ) : (
          <div className="space-y-4 py-2">
            <div className="space-y-2">
              <div className="flex items-center justify-between gap-2 text-sm">
                <div className="flex items-center gap-2 min-w-0 font-medium text-foreground">
                  {isRunning ? (
                    <Loader2 className="size-4 shrink-0 animate-spin text-primary" />
                  ) : job.status === "failed" ? (
                    <XCircle className="size-4 shrink-0 text-destructive" />
                  ) : (
                    <CheckCircle2 className="size-4 shrink-0 text-emerald-600" />
                  )}
                  <span className="truncate">{job.message}</span>
                </div>
                <span className="text-sm font-semibold tabular-nums shrink-0 text-foreground">
                  {job.percent}%
                </span>
              </div>

              <div className="h-2 w-full rounded-full bg-muted overflow-hidden">
                <div
                  className="h-full rounded-full bg-primary transition-[width] duration-300"
                  style={{
                    width: `${Math.max(job.percent, isRunning ? 3 : 0)}%`,
                  }}
                />
              </div>

              <div className="flex items-center justify-between text-xs text-muted-foreground tabular-nums">
                <span>
                  Tiến độ: {job.completed.toLocaleString("vi-VN")} /{" "}
                  {job.total.toLocaleString("vi-VN")} câu
                </span>
                <span>Tệp: {job.source_filename}</span>
              </div>
            </div>

            {isRunning && job.current_question && (
              <div className="rounded-md bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                <span className="font-medium text-foreground">Đang hỏi: </span>
                <span className="line-clamp-2">{job.current_question}</span>
              </div>
            )}

            <div className="grid grid-cols-3 gap-2.5 text-center">
              <div className="rounded-lg border border-border/70 px-3 py-2">
                <div className="text-lg font-semibold tabular-nums text-emerald-600">
                  {job.answered + job.direct_reply}
                </div>
                <div className="text-xs text-muted-foreground">Đã trả lời</div>
              </div>
              <div className="rounded-lg border border-border/70 px-3 py-2">
                <div className="text-lg font-semibold tabular-nums text-amber-600">
                  {job.insufficient}
                </div>
                <div className="text-xs text-muted-foreground">
                  Thiếu căn cứ
                </div>
              </div>
              <div className="rounded-lg border border-border/70 px-3 py-2">
                <div className="text-lg font-semibold tabular-nums text-destructive">
                  {job.errors}
                </div>
                <div className="text-xs text-muted-foreground">Lỗi</div>
              </div>
            </div>

            {isRunning ? (
              <p className="text-xs text-muted-foreground">
                Bạn có thể đóng hộp thoại này — quá trình kiểm thử vẫn tiếp tục
                chạy nền và hiển thị <strong>%</strong> trên thanh công cụ.
              </p>
            ) : job.download_ready ? (
              <div className="rounded-md border border-emerald-500/30 bg-emerald-500/5 px-3 py-2.5 text-xs text-foreground space-y-1">
                <div className="font-medium">
                  Gói đối chiếu đã sẵn sàng: <code>{job.zip_filename}</code>
                </div>
                <div className="text-muted-foreground">
                  Gồm {job.docs_count} tài liệu nguồn (<code>docs/</code>),{" "}
                  {job.qa_files_count} tệp hỏi/đáp (<code>qa/</code>), prompt
                  chấm mẫu cho ChatGPT/Gemini và bảng{" "}
                  <code>ket_qua_tong_hop.csv</code>.
                </div>
              </div>
            ) : job.error ? (
              <div className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">
                {job.error}
              </div>
            ) : null}
          </div>
        )}

        <DialogFooter className="gap-2">
          {!job ? (
            <>
              <Button
                type="button"
                variant="outline"
                onClick={() => onOpenChange(false)}
              >
                Đóng
              </Button>
              <Button
                type="button"
                disabled={!preview || !assistantId || isStarting}
                onClick={() => void handleStart()}
                className="gap-1.5"
              >
                {isStarting ? (
                  <Loader2 className="size-4 animate-spin" />
                ) : (
                  <FileSpreadsheet className="size-4" />
                )}
                <span>
                  {preview
                    ? `Bắt đầu kiểm thử (${preview.total_questions} câu)`
                    : "Bắt đầu kiểm thử"}
                </span>
              </Button>
            </>
          ) : isRunning ? (
            <>
              <Button
                type="button"
                variant="outline"
                onClick={() => void handleCancel()}
                disabled={isCancelling}
                className="gap-1.5 text-destructive hover:text-destructive"
              >
                {isCancelling ? (
                  <Loader2 className="size-4 animate-spin" />
                ) : (
                  <Square className="size-3.5" />
                )}
                <span>Dừng & đóng gói</span>
              </Button>
              <Button
                type="button"
                variant="outline"
                onClick={() => onOpenChange(false)}
              >
                Chạy nền
              </Button>
            </>
          ) : (
            <>
              <Button
                type="button"
                variant="outline"
                onClick={handleReset}
                className="gap-1.5"
              >
                <RotateCcw className="size-4" />
                <span>Chạy bộ khác</span>
              </Button>
              {job.download_ready && (
                <Button
                  type="button"
                  onClick={() => void handleDownloadZip()}
                  disabled={isDownloading}
                  className="gap-1.5"
                >
                  {isDownloading ? (
                    <Loader2 className="size-4 animate-spin" />
                  ) : (
                    <Download className="size-4" />
                  )}
                  <span>Tải gói ZIP đối chiếu</span>
                </Button>
              )}
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
