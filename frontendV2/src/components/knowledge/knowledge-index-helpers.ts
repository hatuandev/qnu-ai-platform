import type { FolderResponse, SourceResponse } from "@/api/knowledge/types";
import type { LifecycleActionReceipt } from "@/api/lifecycle/types";

export type DragPayload =
  | { type: "document"; doc: SourceResponse }
  | { type: "folder"; folder: FolderResponse };

export function formatDeletionStatus(action: LifecycleActionReceipt) {
  const title =
    typeof action.impact?.resource_label === "string" &&
    action.impact.resource_label
      ? action.impact.resource_label
      : action.kind === "collection"
        ? "Kho tri thức"
        : "Tài liệu";
  const sourcesToDelete =
    typeof action.impact?.sources_to_delete === "number"
      ? action.impact.sources_to_delete
      : 0;
  const percent =
    typeof action.progress?.percent === "number"
      ? action.progress.percent
      : null;
  const step = action.progress?.step || "Đang xóa dữ liệu nền...";
  return {
    title,
    sourcesToDelete,
    percent,
    step,
    hasError: Boolean(action.error_code),
  };
}

export function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 KB";
  if (bytes < 1024) return `${bytes} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${kb.toFixed(1)} KB`;
  return `${(kb / 1024).toFixed(2)} MB`;
}
