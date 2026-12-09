import { useQueryClient } from "@tanstack/react-query";
import { Loader2, Upload } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import {
  knowledgeKeys,
  useUploadSourceMutation,
} from "@/api/knowledge/queries";
import type { FolderResponse, SourceResponse } from "@/api/knowledge/types";
import { useCreatePreparationIntentMutation } from "@/api/preparation/queries";
import { Field, FieldLabel } from "@/components/admin/field";
import {
  FileUpload,
  type FileUploadItemStatus,
} from "@/components/admin/file-upload";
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
import { useBackgroundTasksStore } from "@/lib/background-tasks-store";
import {
  executeUploadPoolBatch,
  pruneUploadIdempotencyKeys,
} from "@/lib/knowledge-upload-helpers";

const ALLOWED_EXTENSIONS = [".pdf", ".docx", ".xlsx", ".pptx", ".md", ".txt"];
const MAX_FILE_SIZE = 60 * 1024 * 1024; // 60 MB
const EMPTY_FILES: File[] = [];
export const UPLOAD_CONCURRENCY = 4;

function deriveTitleFromFile(file: File): string {
  return file.name.replace(/\.[^/.]+$/, "").replace(/_/g, " ");
}

function validateIncomingFiles(incoming: File[]): {
  validFiles: File[];
  rejectedNames: string[];
} {
  const validFiles: File[] = [];
  const rejectedNames: string[] = [];

  for (const file of incoming) {
    const ext = `.${file.name.split(".").pop()?.toLowerCase() ?? ""}`;
    if (!ALLOWED_EXTENSIONS.includes(ext) || file.size > MAX_FILE_SIZE) {
      rejectedNames.push(file.name);
      continue;
    }
    const isDuplicate = validFiles.some(
      (f) =>
        f.name === file.name &&
        f.size === file.size &&
        f.lastModified === file.lastModified,
    );
    if (!isDuplicate) {
      validFiles.push(file);
    }
  }

  return { validFiles, rejectedNames };
}

export function SourceUploadDialog({
  open,
  onOpenChange,
  workspaceId,
  collectionId,
  folders: _folders = [],
  defaultFolderId,
  initialFiles = EMPTY_FILES,
  onSuccess,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workspaceId: string;
  collectionId: string;
  folders?: FolderResponse[];
  defaultFolderId?: string | null;
  initialFiles?: File[];
  onSuccess?: (sources: SourceResponse[]) => void;
}) {
  const queryClient = useQueryClient();
  const uploadMutation = useUploadSourceMutation(workspaceId, collectionId);
  const prepareMutation = useCreatePreparationIntentMutation(
    workspaceId,
    collectionId,
  );
  const registerPreparationTask = useBackgroundTasksStore(
    (s) => s.registerPreparationTask,
  );

  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [fileStatuses, setFileStatuses] = useState<
    Map<File, FileUploadItemStatus>
  >(() => new Map());
  const [title, setTitle] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [isUploading, setIsUploading] = useState(false);
  const [uploadStep, setUploadStep] = useState<string>("");
  const [uploadProgress, setUploadProgress] = useState<number | undefined>(
    undefined,
  );
  const lastAutoTitleRef = useRef("");
  const idempotencyKeysRef = useRef<Map<File, string>>(new Map());
  const abortControllerRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      abortControllerRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    if (!open) {
      abortControllerRef.current?.abort();
      abortControllerRef.current = null;
      idempotencyKeysRef.current.clear();
      return;
    }
    const { validFiles, rejectedNames } = validateIncomingFiles(initialFiles);
    pruneUploadIdempotencyKeys(idempotencyKeysRef.current, validFiles);
    setSelectedFiles(validFiles);
    setFileStatuses(new Map());
    const initialTitle =
      validFiles.length === 1 ? deriveTitleFromFile(validFiles[0]) : "";
    lastAutoTitleRef.current = initialTitle;
    setTitle(initialTitle);
    setError(
      rejectedNames.length > 0
        ? `Một số tệp không đúng định dạng hoặc vượt quá 60 MB đã được bỏ qua: ${rejectedNames.join(", ")}`
        : null,
    );
    setIsUploading(false);
    setUploadStep("");
    setUploadProgress(undefined);
  }, [open, initialFiles]);

  const handleDialogOpenChange = (nextOpen: boolean) => {
    if (!nextOpen) {
      abortControllerRef.current?.abort();
      abortControllerRef.current = null;
    }
    onOpenChange(nextOpen);
  };

  const handleFilesChange = (nextFiles: File[]) => {
    setError(null);
    pruneUploadIdempotencyKeys(idempotencyKeysRef.current, nextFiles);
    setSelectedFiles(nextFiles);
    setFileStatuses((prev) => {
      const next = new Map<File, FileUploadItemStatus>();
      for (const file of nextFiles) {
        const existing = prev.get(file);
        if (existing) next.set(file, existing);
      }
      return next;
    });

    if (nextFiles.length === 1) {
      const derived = deriveTitleFromFile(nextFiles[0]);
      if (!title.trim() || title === lastAutoTitleRef.current) {
        lastAutoTitleRef.current = derived;
        setTitle(derived);
      }
      return;
    }

    if (title === lastAutoTitleRef.current) {
      lastAutoTitleRef.current = "";
      setTitle("");
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isUploading) return;
    if (selectedFiles.length === 0) {
      setError("Vui lòng chọn ít nhất một tệp văn bản");
      return;
    }

    const controller = new AbortController();
    abortControllerRef.current = controller;

    setError(null);
    setIsUploading(true);
    setUploadProgress(0);

    const filesToUpload = [...selectedFiles];
    const total = filesToUpload.length;
    const effectiveFolderId =
      defaultFolderId && defaultFolderId !== "root" ? defaultFolderId : null;
    const nextStatuses = new Map<File, FileUploadItemStatus>(
      filesToUpload.map((file) => [file, { status: "queued" }]),
    );
    setFileStatuses(new Map(nextStatuses));

    const refreshBatchProgress = (
      activeCount: number,
      completedCount: number,
      latestLabel?: string,
    ) => {
      setUploadProgress(Math.round((completedCount / total) * 100));
      if (total === 1 && latestLabel) {
        setUploadStep(latestLabel);
      } else {
        setUploadStep(
          `Đang tải (${activeCount} song song · xong ${completedCount}/${total})`,
        );
      }
    };

    try {
      refreshBatchProgress(0, 0, `Đang tải ${filesToUpload[0]?.name ?? ""}...`);

      const { succeededSources, failedEntries, aborted } =
        await executeUploadPoolBatch<SourceResponse>({
          files: filesToUpload,
          concurrency: UPLOAD_CONCURRENCY,
          idempotencyKeys: idempotencyKeysRef.current,
          signal: controller.signal,
          uploadFile: async ({ file, idempotencyKey, signal }) => {
            const formData = new FormData();
            formData.append("file", file);
            const resolvedTitle =
              total === 1 ? title.trim() : deriveTitleFromFile(file);
            if (resolvedTitle) {
              formData.append("title", resolvedTitle);
            }
            if (effectiveFolderId) {
              formData.append("folder_id", effectiveFolderId);
            }
            formData.append("auto_extract", "true");
            formData.append("auto_prepare", "true");

            const res = await uploadMutation.mutateAsync({
              formData,
              idempotencyKey,
              signal,
              skipInvalidate: true,
            });

            if (!signal?.aborted) {
              if (res.preparation?.id) {
                registerPreparationTask({
                  id: res.preparation.id,
                  workspaceId,
                  collectionId,
                  sourceId: res.source.id,
                  sourceTitle: res.source.title,
                  fileName: res.source.file_name,
                });
              } else {
                const prepIdempotencyKey = `prep_${res.source.id}_${res.revision.id}`;
                try {
                  const prepRes = await prepareMutation.mutateAsync({
                    sourceId: res.source.id,
                    input: {
                      mode: "auto",
                      revision_id: res.revision.id,
                    },
                    idempotencyKey: prepIdempotencyKey,
                    signal,
                  });

                  registerPreparationTask({
                    id: prepRes.intent.id,
                    workspaceId,
                    collectionId,
                    sourceId: res.source.id,
                    sourceTitle: res.source.title,
                    fileName: res.source.file_name,
                  });
                } catch (prepErr) {
                  if (!signal?.aborted) {
                    // If preparation trigger fails, the upload itself was still successful.
                    console.warn("Preparation trigger warning:", prepErr);
                  }
                }
              }
            }

            return res.source;
          },
          onProgress: (event) => {
            if (controller.signal.aborted) return;
            nextStatuses.set(
              event.file,
              event.status === "error"
                ? { status: "error", message: event.message }
                : { status: event.status },
            );
            setFileStatuses(new Map(nextStatuses));
            refreshBatchProgress(
              event.activeCount,
              event.completedCount,
              event.status === "uploading"
                ? `Đang tải ${event.file.name}...`
                : undefined,
            );
          },
          onBatchComplete: async () => {
            await Promise.all([
              queryClient.invalidateQueries({
                queryKey: [
                  ...knowledgeKeys.all,
                  "sources",
                  workspaceId,
                  collectionId,
                ],
              }),
              queryClient.invalidateQueries({
                queryKey: knowledgeKeys.collection(workspaceId, collectionId),
              }),
              queryClient.invalidateQueries({
                queryKey: knowledgeKeys.folders(workspaceId, collectionId),
              }),
            ]);
          },
        });

      if (succeededSources.length > 0) {
        onSuccess?.(succeededSources);
      }

      if (aborted) {
        return;
      }

      setUploadProgress(100);

      if (failedEntries.length === 0) {
        idempotencyKeysRef.current.clear();
        const successTitle =
          succeededSources.length === 1
            ? `Đã tải lên "${succeededSources[0].title}"!`
            : `Đã tải lên ${succeededSources.length} tài liệu!`;
        toast.success(successTitle, {
          description: "Hệ thống đang chuẩn bị nội dung và bóc tách ngầm.",
        });
        onOpenChange(false);
        return;
      }

      const remainingFiles = failedEntries.map((entry) => entry.file);
      pruneUploadIdempotencyKeys(idempotencyKeysRef.current, remainingFiles);
      const remainingStatuses = new Map<File, FileUploadItemStatus>();
      for (const entry of failedEntries) {
        remainingStatuses.set(entry.file, {
          status: "error",
          message: entry.reason,
        });
      }
      setSelectedFiles(remainingFiles);
      setFileStatuses(remainingStatuses);
      const nextAutoTitle =
        remainingFiles.length === 1
          ? deriveTitleFromFile(remainingFiles[0])
          : "";
      lastAutoTitleRef.current = nextAutoTitle;
      setTitle(nextAutoTitle);

      const errorSummary =
        failedEntries.length === 1 && total === 1
          ? failedEntries[0].reason
          : failedEntries
              .slice(0, 3)
              .map((entry) => `${entry.file.name}: ${entry.reason}`)
              .join(" · ") +
            (failedEntries.length > 3
              ? ` (và ${failedEntries.length - 3} tệp khác)`
              : "");
      setError(errorSummary);

      if (succeededSources.length > 0) {
        toast.warning(
          `Đã tải lên ${succeededSources.length}/${total} tệp; ${failedEntries.length} tệp bị lỗi.`,
        );
      } else {
        toast.error(errorSummary);
      }
    } finally {
      if (abortControllerRef.current === controller) {
        abortControllerRef.current = null;
      }
      setIsUploading(false);
      setUploadStep("");
      setUploadProgress(undefined);
    }
  };

  return (
    <Dialog open={open} onOpenChange={handleDialogOpenChange}>
      <DialogContent className="sm:max-w-lg w-full overflow-hidden">
        <form onSubmit={handleSubmit} className="space-y-4 w-full min-w-0">
          <DialogHeader className="w-full min-w-0">
            <DialogTitle className="flex items-center gap-2 text-base">
              <Upload className="size-4 text-primary shrink-0" />
              <span>Tải tài liệu vào kho</span>
            </DialogTitle>
            <DialogDescription className="text-xs break-words">
              Hỗ trợ chọn hoặc kéo thả nhiều tệp PDF, Word, Excel, PowerPoint,
              Markdown hoặc TXT cùng lúc.
            </DialogDescription>
          </DialogHeader>

          {error && (
            <div className="p-2.5 rounded-md bg-destructive/10 border border-destructive/20 text-xs text-destructive break-words">
              {error}
            </div>
          )}

          <div className="space-y-3 w-full min-w-0">
            <FileUpload
              accept={ALLOWED_EXTENSIONS.join(",")}
              acceptLabel="PDF, DOCX, XLSX, PPTX, MD, TXT"
              multiple
              maxSize={MAX_FILE_SIZE}
              disabled={isUploading}
              value={selectedFiles}
              onFilesChange={handleFilesChange}
              fileStatuses={fileStatuses}
              progress={isUploading ? uploadProgress : undefined}
              progressLabel={uploadStep}
              compact
            />

            {selectedFiles.length <= 1 ? (
              <Field className="w-full min-w-0">
                <FieldLabel>Tiêu đề tài liệu</FieldLabel>
                <Input
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="Tên hiển thị nhận diện tài liệu..."
                  className="h-8 text-xs w-full"
                  disabled={isUploading}
                />
              </Field>
            ) : (
              <p className="text-xs text-muted-foreground">
                Tiêu đề của từng tài liệu sẽ tự động lấy theo tên tệp.
              </p>
            )}
          </div>

          <DialogFooter className="gap-2 sm:gap-2.5 w-full pt-1">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => handleDialogOpenChange(false)}
              className="h-8 text-xs"
            >
              Hủy
            </Button>
            <Button
              type="submit"
              size="sm"
              disabled={selectedFiles.length === 0 || isUploading}
              className="h-8 text-xs gap-1.5"
            >
              {isUploading ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Upload className="size-3.5" />
              )}
              <span>
                {isUploading
                  ? "Đang tải lên..."
                  : selectedFiles.length > 1
                    ? `Tải lên (${selectedFiles.length})`
                    : "Tải lên"}
              </span>
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
