import { Link } from "@tanstack/react-router";
import {
  AlertCircle,
  ChevronRight,
  Folder,
  FolderOpen,
  FolderPlus,
  Loader2,
  MoreHorizontal,
  Pencil,
  RefreshCw,
  Trash2,
} from "lucide-react";
import type { CollectionResponse } from "@/api/knowledge/types";
import type { LifecycleActionReceipt } from "@/api/lifecycle/types";
import { ConfirmDialog } from "@/components/admin/confirm-dialog";
import { DataPagination } from "@/components/admin/data-pagination";
import { EmptyState } from "@/components/admin/empty-state";
import { PageHeader } from "@/components/admin/page-header";
import { CollectionFormDialog } from "@/components/knowledge/collection-form-dialog";
import { formatDeletionStatus } from "@/components/knowledge/knowledge-index-helpers";
import { LifecycleDeleteDialog } from "@/components/knowledge/lifecycle-delete-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Progress } from "@/components/ui/progress";

export function KnowledgeCollectionsView({
  activeWorkspaceId,
  collections,
  deletingCollections,
  isCollectionsLoading,
  isCollectionsError,
  collectionsError,
  totalCollections,
  collectionsPageNo,
  collectionsPageSize,
  createCollectionOpen,
  editingCollection,
  deletingCollection,
  republishingCollection,
  isRepublishing,
  onRefetchCollections,
  onSelectCollection,
  onChangePage,
  onChangePageSize,
  onOpenCreateCollection,
  onCloseCollectionForm,
  onEditCollection,
  onDeleteCollection,
  onCloseDeleteCollection,
  onStartRepublishCollection,
  onCloseRepublishCollection,
  onConfirmRepublish,
}: {
  activeWorkspaceId: string;
  collections: CollectionResponse[];
  deletingCollections: LifecycleActionReceipt[];
  isCollectionsLoading: boolean;
  isCollectionsError: boolean;
  collectionsError: Error | null;
  totalCollections: number;
  collectionsPageNo: number;
  collectionsPageSize: number;
  createCollectionOpen: boolean;
  editingCollection: CollectionResponse | null;
  deletingCollection: CollectionResponse | null;
  republishingCollection: { id: string; name: string } | null;
  isRepublishing: boolean;
  onRefetchCollections: () => void;
  onSelectCollection: (collectionId: string) => void;
  onChangePage: (page: number) => void;
  onChangePageSize: (size: number) => void;
  onOpenCreateCollection: () => void;
  onCloseCollectionForm: () => void;
  onEditCollection: (col: CollectionResponse) => void;
  onDeleteCollection: (col: CollectionResponse) => void;
  onCloseDeleteCollection: () => void;
  onStartRepublishCollection: (col: { id: string; name: string }) => void;
  onCloseRepublishCollection: () => void;
  onConfirmRepublish: () => void;
}) {
  return (
    <div className="w-full max-w-[1600px] mx-auto px-4 py-6 sm:px-6 sm:py-7 lg:px-8 space-y-6">
      <PageHeader
        eyebrow="Tài liệu & Dữ liệu"
        title="Kho tri thức"
        description="Quản lý các kho tài liệu văn bản phục vụ Trợ lý AI và tra cứu tri thức."
        actions={
          <Button
            onClick={onOpenCreateCollection}
            className="gap-1.5 shadow-2xs"
          >
            <FolderPlus className="size-4" />
            <span>Tạo kho mới</span>
          </Button>
        }
      />

      {isCollectionsLoading ? (
        <div className="py-16 flex flex-col items-center justify-center gap-2 text-xs text-muted-foreground">
          <Loader2 className="size-6 animate-spin text-primary" />
          <span>Đang tải danh sách kho tri thức của đơn vị...</span>
        </div>
      ) : isCollectionsError ? (
        <EmptyState
          title="Không thể tải kho tri thức"
          description={collectionsError?.message || "Lỗi kết nối máy chủ"}
          action={{
            label: "Thử lại",
            onClick: onRefetchCollections,
          }}
        />
      ) : collections.length === 0 && deletingCollections.length === 0 ? (
        <EmptyState
          title="Đơn vị chưa có kho tri thức nào"
          description="Tạo kho tri thức đầu tiên để bắt đầu lưu trữ và bóc tách tài liệu phục vụ hỏi đáp."
          action={{
            label: "Tạo kho đầu tiên",
            onClick: onOpenCreateCollection,
          }}
        />
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-4">
          {deletingCollections.map((item) => {
            const info = formatDeletionStatus(item);
            return (
              <Card
                key={item.id}
                className="border border-dashed border-border/80 bg-muted/30 flex flex-col justify-between"
              >
                <CardContent className="flex flex-1 flex-col gap-3 p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-2.5 min-w-0">
                      <div className="size-8 rounded-lg bg-muted text-muted-foreground flex items-center justify-center shrink-0">
                        <Trash2 className="size-4" />
                      </div>
                      <span
                        className="text-base font-semibold text-muted-foreground truncate"
                        title={info.title}
                      >
                        {info.title}
                      </span>
                    </div>

                    <Badge
                      variant={info.hasError ? "destructive" : "warning"}
                      className="gap-1 shrink-0"
                    >
                      {info.hasError ? (
                        <AlertCircle className="size-3" />
                      ) : (
                        <Loader2 className="size-3 animate-spin" />
                      )}
                      <span>
                        {info.hasError ? "Tạm dừng xóa" : "Đang xóa dữ liệu"}
                      </span>
                    </Badge>
                  </div>

                  <div className="space-y-1.5">
                    <Progress
                      value={info.percent ?? 15}
                      className="h-1.5"
                      aria-label={`Tiến độ xóa kho ${info.title}`}
                    />
                    <p className="text-xs text-muted-foreground truncate">
                      {info.step}
                      {info.percent !== null ? ` · ${info.percent}%` : ""}
                    </p>
                  </div>

                  <div className="mt-auto flex items-center justify-between gap-2 pt-2 border-t border-border/60 text-xs text-muted-foreground">
                    <Badge
                      variant="secondary"
                      className="text-xs h-4 px-1.5 font-mono"
                    >
                      {info.sourcesToDelete} tài liệu
                    </Badge>
                    <span>Đang dọn nền...</span>
                  </div>
                </CardContent>
              </Card>
            );
          })}
          {collections.map((col) => (
            <Card
              key={col.id}
              className="group border border-border/70 hover:border-primary/50 transition-all shadow-2xs hover:shadow-xs flex flex-col justify-between"
            >
              <CardContent className="flex flex-1 flex-col gap-3 p-4">
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <div className="size-8 rounded-lg bg-primary/10 text-primary flex items-center justify-center shrink-0">
                      <Folder className="size-4" />
                    </div>
                    <Link
                      to="/knowledge"
                      search={{ collectionId: col.id }}
                      className="text-base font-semibold text-foreground hover:text-primary transition-colors truncate"
                      title={col.name}
                    >
                      {col.name}
                    </Link>
                  </div>

                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="size-7 p-0 text-muted-foreground hover:text-foreground shrink-0"
                        aria-label="Thao tác"
                      >
                        <MoreHorizontal className="size-4" />
                      </Button>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="end" className="w-44 text-xs">
                      <DropdownMenuItem
                        onClick={() => onSelectCollection(col.id)}
                        className="gap-2"
                      >
                        <FolderOpen className="size-3.5" />
                        <span>Mở kho tri thức</span>
                      </DropdownMenuItem>
                      <DropdownMenuItem
                        onClick={() => onEditCollection(col)}
                        className="gap-2"
                      >
                        <Pencil className="size-3.5" />
                        <span>Chỉnh sửa thông tin</span>
                      </DropdownMenuItem>
                      <DropdownMenuItem
                        disabled={col.source_count === 0 || isRepublishing}
                        onClick={() =>
                          onStartRepublishCollection({
                            id: col.id,
                            name: col.name,
                          })
                        }
                        className="gap-2"
                      >
                        <RefreshCw className="size-3.5" />
                        <span>Phát hành lại kho</span>
                      </DropdownMenuItem>
                      <DropdownMenuSeparator />
                      <DropdownMenuItem
                        variant="destructive"
                        onClick={() => onDeleteCollection(col)}
                        className="gap-2"
                      >
                        <Trash2 className="size-3.5" />
                        <span>Xóa kho</span>
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                </div>

                <p className="type-supporting text-muted-foreground line-clamp-2 min-h-[2.4rem]">
                  {col.description ||
                    "Kho lưu trữ văn bản và dữ liệu trích xuất."}
                </p>

                <div className="mt-auto flex items-center justify-between gap-2 pt-2 border-t border-border/60 text-muted-foreground">
                  <Badge
                    variant="secondary"
                    className="text-xs h-5 px-2 tabular-nums"
                  >
                    {col.source_count} tài liệu
                  </Badge>
                  <Link
                    to="/knowledge"
                    search={{ collectionId: col.id }}
                    className="text-sm font-medium text-primary hover:underline flex items-center gap-0.5"
                  >
                    <span>Mở kho</span>
                    <ChevronRight className="size-3.5" />
                  </Link>
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      {totalCollections > 0 && (
        <DataPagination
          page={collectionsPageNo}
          pageSize={collectionsPageSize}
          total={totalCollections}
          pageSizeOptions={[12, 24, 48]}
          itemLabel="kho tri thức"
          onPageChange={onChangePage}
          onPageSizeChange={onChangePageSize}
        />
      )}

      <CollectionFormDialog
        open={createCollectionOpen || Boolean(editingCollection)}
        onOpenChange={(open) => {
          if (!open) onCloseCollectionForm();
        }}
        workspaceId={activeWorkspaceId}
        collection={editingCollection}
        onSuccess={(item) => {
          onRefetchCollections();
          if (!editingCollection) {
            onSelectCollection(item.id);
          }
        }}
      />

      <LifecycleDeleteDialog
        open={Boolean(deletingCollection)}
        onOpenChange={(open) => {
          if (!open) onCloseDeleteCollection();
        }}
        workspaceId={activeWorkspaceId}
        kind="collection"
        resourceId={deletingCollection?.id || null}
        resourceTitle={deletingCollection?.name || ""}
        onSuccess={onRefetchCollections}
      />

      <ConfirmDialog
        open={Boolean(republishingCollection)}
        onOpenChange={(open) => {
          if (!open && !isRepublishing) onCloseRepublishCollection();
        }}
        title="Phát hành lại kho tri thức"
        description={
          <>
            Hệ thống sẽ đồng bộ lại toàn bộ tài liệu đã duyệt và phát hành trong
            kho{" "}
            <strong className="font-medium text-foreground">
              {republishingCollection?.name}
            </strong>{" "}
            để Trợ lý AI tra cứu chính xác hơn. Quá trình chạy ngầm và không làm
            gián đoạn hội thoại hiện tại.
          </>
        }
        confirmLabel="Phát hành lại"
        confirmVariant="default"
        isLoading={isRepublishing}
        onConfirm={onConfirmRepublish}
      />
    </div>
  );
}
