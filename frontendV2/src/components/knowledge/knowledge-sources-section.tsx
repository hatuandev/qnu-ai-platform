import { Link } from "@tanstack/react-router";
import {
  ArrowLeft,
  FileText,
  Folder,
  FolderOpen,
  Loader2,
  MoreHorizontal,
  Pencil,
  RefreshCw,
  RotateCcw,
  Square,
  Trash2,
} from "lucide-react";
import type { DragEvent } from "react";
import type { FolderResponse, SourceResponse } from "@/api/knowledge/types";
import type { LifecycleActionReceipt } from "@/api/lifecycle/types";
import { DataPagination } from "@/components/admin/data-pagination";
import { DocumentTypeIcon } from "@/components/admin/document-file-icon";
import { EmptyState } from "@/components/admin/empty-state";
import {
  type DragPayload,
  formatDeletionStatus,
  formatFileSize,
} from "@/components/knowledge/knowledge-index-helpers";
import { SourceSpellingStatus } from "@/components/knowledge/source-spelling-status";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Progress } from "@/components/ui/progress";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { ViewMode } from "@/components/ui/view-mode-toggle";
import { resolveSourceDisplayStatus } from "@/lib/knowledge-status";
import { cn } from "@/lib/utils";

function SourceRowActionMenu({
  doc,
  compact,
  pendingSpellingSourceId,
  onOpenSource,
  onRenameSource,
  onMoveSource,
  onStopSpelling,
  onRestartSpelling,
  onDeleteSource,
}: {
  doc: SourceResponse;
  compact?: boolean;
  pendingSpellingSourceId: string | null;
  onOpenSource: (sourceId: string) => void;
  onRenameSource: (doc: SourceResponse) => void;
  onMoveSource: (doc: SourceResponse) => void;
  onStopSpelling: (doc: SourceResponse) => void;
  onRestartSpelling: (doc: SourceResponse, retryOnly: boolean) => void;
  onDeleteSource: (doc: SourceResponse) => void;
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        asChild
        onClick={compact ? (e) => e.stopPropagation() : undefined}
      >
        <Button
          variant="ghost"
          size="sm"
          className={
            compact
              ? "size-6 p-0 text-muted-foreground hover:text-foreground shrink-0"
              : "size-7 p-0 text-muted-foreground hover:text-foreground"
          }
          aria-label="Thao tác"
        >
          <MoreHorizontal className={compact ? "size-3.5" : "size-4"} />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="end"
        className={compact ? "w-44 text-xs" : "w-48 text-xs"}
      >
        <DropdownMenuItem
          onClick={() => onOpenSource(doc.id)}
          className={compact ? "gap-2" : "gap-2 font-medium"}
        >
          <FileText
            className={compact ? "size-3.5" : "size-3.5 text-primary"}
          />
          <span>
            {compact ? "Chi tiết & Biên tập" : "Chi tiết & Biên soạn"}
          </span>
        </DropdownMenuItem>
        <DropdownMenuItem onClick={() => onRenameSource(doc)} className="gap-2">
          <Pencil className="size-3.5" />
          <span>Sửa tên &amp; số hiệu</span>
        </DropdownMenuItem>
        <DropdownMenuItem onClick={() => onMoveSource(doc)} className="gap-2">
          <Folder className="size-3.5" />
          <span>Di chuyển</span>
        </DropdownMenuItem>
        {doc.processing?.id &&
          doc.processing?.revision_id &&
          doc.review?.spelling === "running" && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                disabled={pendingSpellingSourceId === doc.id}
                onClick={() => onStopSpelling(doc)}
                className="gap-2"
              >
                <Square className="size-3.5" />
                <span>Dừng soát chính tả</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                disabled={pendingSpellingSourceId === doc.id}
                onClick={() => onRestartSpelling(doc, false)}
                className="gap-2"
              >
                <RotateCcw className="size-3.5" />
                <span>Dừng &amp; soát lại</span>
              </DropdownMenuItem>
            </>
          )}
        {doc.processing?.id &&
          doc.processing?.revision_id &&
          (doc.review?.spelling === "failed" ||
            doc.review?.spelling === "partial") && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                disabled={pendingSpellingSourceId === doc.id}
                onClick={() => onRestartSpelling(doc, true)}
                className="gap-2"
              >
                <RotateCcw className="size-3.5" />
                <span>Soát tiếp chính tả</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                disabled={pendingSpellingSourceId === doc.id}
                onClick={() => onRestartSpelling(doc, false)}
                className="gap-2"
              >
                <RefreshCw className="size-3.5" />
                <span>Rà soát lại từ đầu</span>
              </DropdownMenuItem>
            </>
          )}
        <DropdownMenuSeparator />
        <DropdownMenuItem
          onClick={() => onDeleteSource(doc)}
          className="gap-2 text-destructive focus:text-destructive focus:bg-destructive/10"
        >
          <Trash2 className="size-3.5" />
          <span>{compact ? "Xóa" : "Xóa tài liệu"}</span>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export function KnowledgeFoldersSection({
  currentLevelFolders,
  selectedFolderId,
  dragPayload,
  dragOverFolderId,
  isRootDropHovered,
  folderTotalSourceCounts,
  pendingSourceDeletions,
  onSelectFolder,
  onFolderDragStart,
  onDragEnd,
  onFolderDragOver,
  onFolderDragLeave,
  onFolderDrop,
  onRootDropHoverChange,
  onDropOnRoot,
  onEditFolder,
  onMoveFolder,
  onDeleteFolder,
}: {
  currentLevelFolders: FolderResponse[];
  selectedFolderId: string | undefined;
  dragPayload: DragPayload | null;
  dragOverFolderId: string | null;
  isRootDropHovered: boolean;
  folderTotalSourceCounts: Map<string, number>;
  pendingSourceDeletions: LifecycleActionReceipt[];
  onSelectFolder: (folderId?: string) => void;
  onFolderDragStart: (e: DragEvent, folder: FolderResponse) => void;
  onDragEnd: () => void;
  onFolderDragOver: (e: DragEvent, targetFolderId: string) => void;
  onFolderDragLeave: (e: DragEvent, targetFolderId: string) => void;
  onFolderDrop: (e: DragEvent, folder: FolderResponse) => void;
  onRootDropHoverChange: (hovered: boolean) => void;
  onDropOnRoot: (e: DragEvent) => void;
  onEditFolder: (folder: FolderResponse) => void;
  onMoveFolder: (folder: FolderResponse) => void;
  onDeleteFolder: (folder: FolderResponse) => void;
}) {
  return (
    <>
      {currentLevelFolders.length > 0 && (
        <div className="space-y-2">
          <div className="flex items-center justify-between text-xs font-semibold text-foreground px-0.5">
            <div className="flex items-center gap-1.5">
              <Folder className="size-3.5 text-primary" />
              <span>Thư mục ({currentLevelFolders.length})</span>
            </div>
            {selectedFolderId && (
              <Button
                variant="ghost"
                size="sm"
                onClick={() => onSelectFolder(undefined)}
                className="h-6 px-2 text-xs text-primary gap-1"
              >
                <ArrowLeft className="size-3" />
                <span>Về thư mục gốc</span>
              </Button>
            )}
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-2.5">
            {currentLevelFolders.map((f) => {
              const isFolderHovered = dragOverFolderId === f.id;
              const isBeingDragged =
                dragPayload?.type === "folder" &&
                dragPayload.folder.id === f.id;
              const totalSources =
                folderTotalSourceCounts.get(f.id) ?? f.source_count ?? 0;
              const countTooltip =
                f.subfolder_count > 0
                  ? `${totalSources} tài liệu (gồm ${f.subfolder_count} thư mục con)`
                  : `${totalSources} tài liệu`;

              return (
                <button
                  type="button"
                  key={f.id}
                  draggable={true}
                  onDragStart={(e) => onFolderDragStart(e, f)}
                  onDragEnd={onDragEnd}
                  onDragOver={(e) => onFolderDragOver(e, f.id)}
                  onDragLeave={(e) => onFolderDragLeave(e, f.id)}
                  onDrop={(e) => onFolderDrop(e, f)}
                  onClick={() => onSelectFolder(f.id)}
                  className={cn(
                    "group relative flex items-center justify-between p-2.5 rounded-lg border bg-card transition-all cursor-pointer shadow-2xs text-left w-full select-none",
                    isFolderHovered
                      ? "border-primary bg-primary/10 ring-2 ring-primary/20 scale-[1.02]"
                      : dragPayload
                        ? "border-dashed border-primary/40 hover:border-primary/80"
                        : "border-border/70 hover:bg-muted/40 hover:border-primary/40",
                    isBeingDragged
                      ? "opacity-40 border-dashed border-primary"
                      : "",
                  )}
                >
                  <div className="flex items-center gap-2 min-w-0 flex-1">
                    <div
                      className={cn(
                        "size-6 rounded flex items-center justify-center shrink-0 transition-colors",
                        isFolderHovered
                          ? "bg-primary text-primary-foreground shadow-xs"
                          : "text-primary",
                      )}
                    >
                      {isFolderHovered ? (
                        <FolderOpen className="size-4" />
                      ) : (
                        <Folder className="size-4" />
                      )}
                    </div>
                    <span
                      title={f.name}
                      className="text-xs font-medium text-foreground truncate"
                    >
                      {f.name}
                    </span>
                  </div>

                  {isFolderHovered && (
                    <Badge
                      variant="outline"
                      className="absolute -top-2.5 right-2 bg-primary text-primary-foreground text-xs h-4 px-1.5 font-medium border-none shadow-xs animate-in zoom-in-90"
                    >
                      {dragPayload?.type === "document"
                        ? "Thả tệp vào đây"
                        : "Chuyển vào đây"}
                    </Badge>
                  )}

                  <div className="flex items-center gap-1 shrink-0 ml-1.5">
                    <span
                      title={countTooltip}
                      className={cn(
                        "rounded-full px-1.5 py-0.5 text-xs font-medium tabular-nums leading-none",
                        totalSources > 0
                          ? "bg-primary/10 text-primary"
                          : "bg-muted text-muted-foreground",
                      )}
                    >
                      {totalSources}
                    </span>

                    <DropdownMenu>
                      <DropdownMenuTrigger
                        asChild
                        onClick={(e) => e.stopPropagation()}
                      >
                        <Button
                          variant="ghost"
                          size="sm"
                          className="size-6 p-0 text-muted-foreground hover:text-foreground opacity-60 group-hover:opacity-100"
                        >
                          <MoreHorizontal className="size-3.5" />
                        </Button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end" className="w-40 text-xs">
                        <DropdownMenuItem
                          onClick={(e) => {
                            e.stopPropagation();
                            onEditFolder(f);
                          }}
                          className="gap-2"
                        >
                          <Pencil className="size-3.5" />
                          <span>Đổi tên</span>
                        </DropdownMenuItem>
                        <DropdownMenuItem
                          onClick={(e) => {
                            e.stopPropagation();
                            onMoveFolder(f);
                          }}
                          className="gap-2"
                        >
                          <span>Di chuyển</span>
                        </DropdownMenuItem>
                        <DropdownMenuSeparator />
                        <DropdownMenuItem
                          onClick={(e) => {
                            e.stopPropagation();
                            onDeleteFolder(f);
                          }}
                          className="gap-2 text-destructive focus:text-destructive focus:bg-destructive/10"
                        >
                          <Trash2 className="size-3.5" />
                          <span>Xóa thư mục</span>
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </div>
                </button>
              );
            })}
          </div>
        </div>
      )}

      {dragPayload?.type === "document" && selectedFolderId && (
        <section
          aria-label="Khu vực thả tệp về thư mục gốc"
          onDragOver={(e) => {
            e.preventDefault();
            e.stopPropagation();
            e.dataTransfer.dropEffect = "move";
            onRootDropHoverChange(true);
          }}
          onDragLeave={() => onRootDropHoverChange(false)}
          onDrop={(e) => onDropOnRoot(e)}
          className={cn(
            "w-full p-2.5 rounded-lg border-2 border-dashed flex items-center justify-center gap-2 text-xs font-medium transition-all animate-in fade-in-0 duration-150 select-none cursor-pointer",
            isRootDropHovered
              ? "border-primary bg-primary/20 text-primary ring-2 ring-primary/30 scale-[1.01]"
              : "border-primary/50 bg-primary/5 text-primary hover:bg-primary/10",
          )}
        >
          <FolderOpen className="size-4 animate-bounce" />
          <span>
            Thả vào đây để đưa tệp "{dragPayload.doc.title}" về Gốc kho tri thức
          </span>
        </section>
      )}

      {pendingSourceDeletions.length > 0 && (
        <div
          role="status"
          className="rounded-xl border border-dashed border-border/80 bg-muted/30 p-3 space-y-2"
        >
          <div className="flex items-center gap-2 text-xs font-semibold text-foreground">
            <Loader2 className="size-3.5 animate-spin text-primary shrink-0" />
            <span>
              Đang xóa vĩnh viễn {pendingSourceDeletions.length} tài liệu trong
              nền
            </span>
          </div>
          <div className="space-y-2">
            {pendingSourceDeletions.map((item) => {
              const info = formatDeletionStatus(item);
              return (
                <div
                  key={item.id}
                  className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs"
                >
                  <span className="font-medium text-foreground truncate">
                    {info.title}
                  </span>
                  <div className="flex items-center gap-2 shrink-0 sm:w-64">
                    <Progress
                      value={info.percent ?? 15}
                      className="h-1.5 flex-1"
                    />
                    <span className="text-muted-foreground whitespace-nowrap">
                      {info.step}
                      {info.percent !== null ? ` · ${info.percent}%` : ""}
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </>
  );
}

export function KnowledgeSourcesSection({
  selectedCollectionId,
  selectedFolderId,
  viewMode,
  totalSources,
  currentPage,
  pageSize,
  filteredSources,
  selected,
  pageChecked,
  selectedOnPage,
  isSourcesLoading,
  isSourcesError,
  sourcesError,
  hasActiveFilters,
  searchTerm,
  dragPayload,
  pendingSpellingSourceId,
  onSelectFolder,
  onSelectItems,
  onRefetchSources,
  onClearFilters,
  onOpenUpload,
  onOpenSource,
  onDocDragStart,
  onDragEnd,
  onRenameSource,
  onMoveSource,
  onStopSpelling,
  onRestartSpelling,
  onDeleteSource,
  onPageChange,
  onPageSizeChange,
}: {
  selectedCollectionId: string;
  selectedFolderId: string | undefined;
  viewMode: ViewMode;
  totalSources: number;
  currentPage: number;
  pageSize: number;
  filteredSources: SourceResponse[];
  selected: Map<string, SourceResponse>;
  pageChecked: boolean;
  selectedOnPage: number;
  isSourcesLoading: boolean;
  isSourcesError: boolean;
  sourcesError: Error | null;
  hasActiveFilters: boolean;
  searchTerm: string;
  dragPayload: DragPayload | null;
  pendingSpellingSourceId: string | null;
  onSelectFolder: (folderId?: string) => void;
  onSelectItems: (items: SourceResponse[], checked: boolean) => void;
  onRefetchSources: () => void;
  onClearFilters: () => void;
  onOpenUpload: () => void;
  onOpenSource: (sourceId: string) => void;
  onDocDragStart: (e: DragEvent, doc: SourceResponse) => void;
  onDragEnd: () => void;
  onRenameSource: (doc: SourceResponse) => void;
  onMoveSource: (doc: SourceResponse) => void;
  onStopSpelling: (doc: SourceResponse) => void;
  onRestartSpelling: (doc: SourceResponse, retryOnly: boolean) => void;
  onDeleteSource: (doc: SourceResponse) => void;
  onPageChange: (page: number) => void;
  onPageSizeChange: (size: number) => void;
}) {
  return (
    <div className="space-y-3 min-w-0">
      <div className="flex items-center justify-between text-xs font-semibold text-foreground px-0.5">
        <span>Tài liệu lưu trữ ({totalSources})</span>
        {selectedFolderId && (
          <Button
            variant="link"
            size="sm"
            onClick={() => onSelectFolder(undefined)}
            className="h-auto p-0 text-xs text-muted-foreground hover:text-primary"
          >
            Hiện tất cả tài liệu
          </Button>
        )}
      </div>

      {viewMode === "grid" && filteredSources.length > 0 && (
        <div className="flex items-center gap-2 border-y border-border/60 py-2 text-sm">
          <label
            htmlFor="select-source-grid-page"
            className="flex items-center gap-2 cursor-pointer"
          >
            <Checkbox
              id="select-source-grid-page"
              checked={
                pageChecked || (selectedOnPage > 0 ? "indeterminate" : false)
              }
              onCheckedChange={(checked) =>
                onSelectItems(filteredSources, checked === true)
              }
            />
            Chọn trang này
          </label>
        </div>
      )}

      {isSourcesLoading ? (
        <div className="py-16 flex flex-col items-center justify-center gap-2 text-xs text-muted-foreground">
          <Loader2 className="size-6 animate-spin text-primary" />
          <span>Đang tải danh sách tài liệu...</span>
        </div>
      ) : isSourcesError ? (
        <EmptyState
          title="Không thể tải tài liệu"
          description={sourcesError?.message || "Lỗi kết nối máy chủ"}
          action={{
            label: "Thử lại",
            onClick: onRefetchSources,
          }}
        />
      ) : filteredSources.length === 0 ? (
        <EmptyState
          title={
            hasActiveFilters
              ? "Không có tài liệu khớp bộ lọc"
              : searchTerm
                ? "Không tìm thấy tài liệu phù hợp"
                : "Chưa có tài liệu nào trong thư mục này"
          }
          description={
            hasActiveFilters
              ? "Thử đổi tiêu chí trạng thái hoặc xóa bộ lọc để xem toàn bộ tài liệu."
              : searchTerm
                ? "Thử tìm với từ khóa khác hoặc xóa bộ lọc."
                : "Tải tệp Word, PDF hoặc Excel lên để hệ thống bắt đầu bóc tách."
          }
          action={
            hasActiveFilters
              ? {
                  label: "Xóa bộ lọc",
                  onClick: onClearFilters,
                }
              : !searchTerm
                ? {
                    label: "Tải tài liệu ngay",
                    onClick: onOpenUpload,
                  }
                : undefined
          }
        />
      ) : viewMode === "table" ? (
        <div className="rounded-lg border border-border/70 overflow-hidden bg-card shadow-2xs min-w-0">
          <Table className="table-fixed min-w-[920px] sm:min-w-[920px] xl:min-w-0">
            <TableHeader>
              <TableRow className="bg-muted/40 hover:bg-muted/40">
                <TableHead className="w-10 text-center">
                  <Checkbox
                    aria-label="Chọn tất cả tài liệu hiển thị trên trang"
                    checked={
                      pageChecked ||
                      (selectedOnPage > 0 ? "indeterminate" : false)
                    }
                    onCheckedChange={(checked) =>
                      onSelectItems(filteredSources, checked === true)
                    }
                  />
                </TableHead>
                <TableHead className="w-12 text-center whitespace-nowrap">
                  Loại
                </TableHead>
                <TableHead className="min-w-[220px]">Tên tài liệu</TableHead>
                <TableHead className="w-32 whitespace-nowrap">
                  Trạng thái
                </TableHead>
                <TableHead className="w-44 whitespace-nowrap">
                  Soát chính tả
                </TableHead>
                <TableHead className="w-24 text-right whitespace-nowrap">
                  Dung lượng
                </TableHead>
                <TableHead className="w-24 text-center whitespace-nowrap">
                  Phiên bản
                </TableHead>
                <TableHead className="w-32 whitespace-nowrap">
                  Cập nhật
                </TableHead>
                <TableHead className="w-12 text-right"> </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {filteredSources.map((doc) => {
                const statusInfo = resolveSourceDisplayStatus(doc);
                const isDocBeingDragged =
                  dragPayload?.type === "document" &&
                  dragPayload.doc.id === doc.id;

                return (
                  <TableRow
                    key={doc.id}
                    draggable={true}
                    onDragStart={(e) => onDocDragStart(e, doc)}
                    onDragEnd={onDragEnd}
                    onClick={() => onOpenSource(doc.id)}
                    className={cn(
                      "group cursor-pointer hover:bg-muted/40 transition-colors select-none",
                      isDocBeingDragged
                        ? "opacity-40 bg-primary/10 border-dashed border-primary"
                        : "cursor-grab active:cursor-grabbing",
                    )}
                  >
                    <TableCell className="text-center">
                      <Checkbox
                        aria-label={`Chọn ${doc.title}`}
                        checked={selected.has(doc.id)}
                        onClick={(event) => event.stopPropagation()}
                        onCheckedChange={(checked) =>
                          onSelectItems([doc], checked === true)
                        }
                      />
                    </TableCell>
                    <TableCell
                      className="text-center"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <div className="flex justify-center">
                        <DocumentTypeIcon
                          fileName={doc.file_name}
                          className="size-4"
                        />
                      </div>
                    </TableCell>

                    <TableCell className="font-medium text-foreground min-w-0">
                      <div className="flex items-center gap-2 min-w-0">
                        <Link
                          to="/knowledge/$sourceId"
                          params={{ sourceId: doc.id }}
                          search={{ collectionId: selectedCollectionId }}
                          onClick={(e) => e.stopPropagation()}
                          className="hover:text-primary transition-colors truncate"
                          title={doc.title}
                        >
                          {doc.title}
                        </Link>
                        {doc.document_number && (
                          <span
                            title={
                              doc.document_number_source === "manual"
                                ? `Số hiệu đã xác nhận: ${doc.document_number}`
                                : `Số hiệu nhận diện tự động: ${doc.document_number}`
                            }
                            className="shrink-0 rounded-md bg-primary/10 px-1.5 py-0.5 text-xs font-medium text-primary"
                          >
                            {doc.document_number}
                          </span>
                        )}
                        {doc.effective_status &&
                          doc.effective_status !== "active" && (
                            <span
                              title={
                                doc.superseded_by_note ||
                                (doc.effective_status === "superseded"
                                  ? "Văn bản đã bị thay thế"
                                  : "Văn bản đã hết hiệu lực")
                              }
                              className="shrink-0 rounded-md bg-amber-500/15 px-1.5 py-0.5 text-xs font-medium text-amber-800 dark:text-amber-300"
                            >
                              {doc.effective_status === "superseded"
                                ? "Đã thay thế"
                                : "Hết hiệu lực"}
                            </span>
                          )}
                      </div>
                      {doc.file_name !== doc.title && (
                        <span
                          title={doc.file_name}
                          className="text-xs text-muted-foreground font-mono truncate block w-full"
                        >
                          {doc.file_name}
                        </span>
                      )}
                    </TableCell>

                    <TableCell className="whitespace-nowrap">
                      <Badge
                        variant={statusInfo.variant}
                        title={statusInfo.hint}
                      >
                        {statusInfo.label}
                      </Badge>
                    </TableCell>

                    <TableCell>
                      <SourceSpellingStatus source={doc} />
                    </TableCell>

                    <TableCell className="text-right text-xs tabular-nums text-muted-foreground whitespace-nowrap">
                      {formatFileSize(doc.size_bytes)}
                    </TableCell>

                    <TableCell className="text-center text-xs tabular-nums text-muted-foreground whitespace-nowrap">
                      v{doc.current_revision_no}
                    </TableCell>

                    <TableCell className="text-xs tabular-nums text-muted-foreground whitespace-nowrap">
                      {new Date(doc.updated_at).toLocaleDateString("vi-VN", {
                        hour: "2-digit",
                        minute: "2-digit",
                      })}
                    </TableCell>

                    <TableCell
                      className="text-right"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <SourceRowActionMenu
                        doc={doc}
                        pendingSpellingSourceId={pendingSpellingSourceId}
                        onOpenSource={onOpenSource}
                        onRenameSource={onRenameSource}
                        onMoveSource={onMoveSource}
                        onStopSpelling={onStopSpelling}
                        onRestartSpelling={onRestartSpelling}
                        onDeleteSource={onDeleteSource}
                      />
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          {filteredSources.map((doc) => {
            const statusInfo = resolveSourceDisplayStatus(doc);
            const isDocBeingDragged =
              dragPayload?.type === "document" && dragPayload.doc.id === doc.id;

            return (
              <Card
                key={doc.id}
                draggable={true}
                onDragStart={(e) => onDocDragStart(e, doc)}
                onDragEnd={onDragEnd}
                onClick={() => onOpenSource(doc.id)}
                className={cn(
                  "group border border-border/70 hover:border-primary/50 transition-all cursor-pointer shadow-2xs hover:shadow-xs flex flex-col justify-between select-none min-w-0",
                  isDocBeingDragged
                    ? "opacity-40 scale-95 border-dashed border-primary ring-2 ring-primary/20"
                    : "cursor-grab active:cursor-grabbing",
                )}
              >
                <CardContent className="p-3.5 space-y-2.5 min-w-0">
                  <div className="flex items-start justify-between gap-2 min-w-0">
                    <div className="flex items-center gap-2 min-w-0 flex-1">
                      <Checkbox
                        aria-label={`Chọn ${doc.title}`}
                        checked={selected.has(doc.id)}
                        onClick={(event) => event.stopPropagation()}
                        onCheckedChange={(checked) =>
                          onSelectItems([doc], checked === true)
                        }
                      />
                      <DocumentTypeIcon
                        fileName={doc.file_name}
                        className="size-5 shrink-0"
                      />
                      <Link
                        to="/knowledge/$sourceId"
                        params={{ sourceId: doc.id }}
                        search={{ collectionId: selectedCollectionId }}
                        onClick={(e) => e.stopPropagation()}
                        className="text-sm font-semibold text-foreground hover:text-primary transition-colors truncate block"
                        title={doc.title}
                      >
                        {doc.title}
                      </Link>
                    </div>

                    <SourceRowActionMenu
                      doc={doc}
                      compact
                      pendingSpellingSourceId={pendingSpellingSourceId}
                      onOpenSource={onOpenSource}
                      onRenameSource={onRenameSource}
                      onMoveSource={onMoveSource}
                      onStopSpelling={onStopSpelling}
                      onRestartSpelling={onRestartSpelling}
                      onDeleteSource={onDeleteSource}
                    />
                  </div>

                  <div className="flex items-center gap-2 min-w-0">
                    {doc.document_number && (
                      <span
                        title={
                          doc.document_number_source === "manual"
                            ? `Số hiệu đã xác nhận: ${doc.document_number}`
                            : `Số hiệu nhận diện tự động: ${doc.document_number}`
                        }
                        className="shrink-0 rounded-md bg-primary/10 px-1.5 py-0.5 text-xs font-medium text-primary"
                      >
                        {doc.document_number}
                      </span>
                    )}
                    {doc.effective_status &&
                      doc.effective_status !== "active" && (
                        <span
                          title={
                            doc.superseded_by_note ||
                            (doc.effective_status === "superseded"
                              ? "Văn bản đã bị thay thế"
                              : "Văn bản đã hết hiệu lực")
                          }
                          className="shrink-0 rounded-md bg-amber-500/15 px-1.5 py-0.5 text-xs font-medium text-amber-800 dark:text-amber-300"
                        >
                          {doc.effective_status === "superseded"
                            ? "Đã thay thế"
                            : "Hết hiệu lực"}
                        </span>
                      )}
                    <span className="text-xs text-muted-foreground font-mono truncate">
                      {doc.file_name}
                    </span>
                  </div>

                  <SourceSpellingStatus source={doc} />

                  <div className="flex items-center justify-between pt-2 border-t border-border/60 text-xs">
                    <Badge
                      variant={statusInfo.variant}
                      className="text-xs font-normal h-5 px-2 whitespace-nowrap"
                    >
                      {statusInfo.label}
                    </Badge>
                    <span className="text-muted-foreground text-xs tabular-nums whitespace-nowrap">
                      {formatFileSize(doc.size_bytes)}
                    </span>
                  </div>
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}

      {totalSources > 0 && (
        <DataPagination
          page={currentPage}
          pageSize={pageSize}
          total={totalSources}
          itemLabel="tài liệu"
          onPageChange={onPageChange}
          onPageSizeChange={onPageSizeChange}
        />
      )}
    </div>
  );
}
