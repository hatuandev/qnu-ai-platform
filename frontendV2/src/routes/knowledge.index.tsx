import { useQueryClient } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import {
  AlertCircle,
  ArrowLeft,
  CheckCircle2,
  ChevronRight,
  FileText,
  Folder,
  FolderOpen,
  FolderPlus,
  ListChecks,
  Loader2,
  MoreHorizontal,
  Pencil,
  RefreshCw,
  RotateCcw,
  Square,
  Trash2,
  Upload,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { z } from "zod";
import { startCollectionIndexingRun } from "@/api/indexing/requests";
import {
  knowledgeKeys,
  useCollectionQuery,
  useCollectionsQuery,
  useFoldersQuery,
  useMoveFolderMutation,
  useMoveSourceMutation,
  useSourcesQuery,
} from "@/api/knowledge/queries";
import { listAllSources } from "@/api/knowledge/requests";
import type {
  CollectionResponse,
  FolderResponse,
  SourceResponse,
} from "@/api/knowledge/types";
import { usePendingDeletionsQuery } from "@/api/lifecycle/queries";
import type { LifecycleActionReceipt } from "@/api/lifecycle/types";
import { ocrReviewKeys } from "@/api/ocr/queries";
import { cancelTextReview, rerunTextReview } from "@/api/ocr/requests";
import { ConfirmDialog } from "@/components/admin/confirm-dialog";
import { DataPagination } from "@/components/admin/data-pagination";
import { DataTableBulkActions } from "@/components/admin/data-table-bulk-actions";
import { DebouncedSearchInput } from "@/components/admin/debounced-search-input";
import { DetailBackNav } from "@/components/admin/detail-back-nav";
import { DocumentTypeIcon } from "@/components/admin/document-file-icon";
import { EmptyState } from "@/components/admin/empty-state";
import { PageHeader } from "@/components/admin/page-header";
import { BulkApprovalDialog } from "@/components/knowledge/bulk-approval-dialog";
import { CollectionFormDialog } from "@/components/knowledge/collection-form-dialog";
import { FolderDeleteDialog } from "@/components/knowledge/folder-delete-dialog";
import { FolderFormDialog } from "@/components/knowledge/folder-form-dialog";
import { FolderMoveDialog } from "@/components/knowledge/folder-move-dialog";
import { LifecycleDeleteDialog } from "@/components/knowledge/lifecycle-delete-dialog";
import { SourceMoveDialog } from "@/components/knowledge/source-move-dialog";
import { SourceRenameDialog } from "@/components/knowledge/source-rename-dialog";
import { SourceSpellingStatus } from "@/components/knowledge/source-spelling-status";
import { SourceUploadDialog } from "@/components/knowledge/source-upload-dialog";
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
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  type ViewMode,
  ViewModeToggle,
} from "@/components/ui/view-mode-toggle";
import {
  matchesSourceFilters,
  resolveSourceDisplayStatus,
  type SourceSpellingFilter,
  type SourceStatusFilter,
} from "@/lib/knowledge-status";
import { useUiStore } from "@/lib/ui-store";
import { cn } from "@/lib/utils";

const knowledgeSearchSchema = z.object({
  collectionId: z.string().optional(),
  folderId: z.string().optional(),
  view: z.enum(["table", "grid"]).optional().catch("table"),
  page: z.number().int().positive().optional().catch(1),
  pageSize: z.number().int().positive().optional().catch(20),
  status: z
    .enum([
      "all",
      "ready_to_approve",
      "approved",
      "published",
      "processing",
      "failed",
    ])
    .optional(),
  spelling: z
    .enum(["all", "needs_review", "incomplete", "running", "clean", "failed"])
    .optional(),
});

export type DragPayload =
  | { type: "document"; doc: SourceResponse }
  | { type: "folder"; folder: FolderResponse };

function formatDeletionStatus(action: LifecycleActionReceipt) {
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

function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 KB";
  if (bytes < 1024) return `${bytes} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${kb.toFixed(1)} KB`;
  return `${(kb / 1024).toFixed(2)} MB`;
}

export const Route = createFileRoute("/knowledge/")({
  validateSearch: (search) => knowledgeSearchSchema.parse(search),
  component: KnowledgePage,
});

function KnowledgePage() {
  const searchParams = Route.useSearch();
  const navigate = Route.useNavigate();
  const queryClient = useQueryClient();

  const activeWorkspaceId = useUiStore((s) => s.activeWorkspaceId);

  const selectedCollectionId = searchParams.collectionId;
  const selectedFolderId = searchParams.folderId;
  const viewMode: ViewMode = (searchParams.view as ViewMode) || "table";
  const currentPage = searchParams.page || 1;
  const pageSize = searchParams.pageSize || 20;
  const statusFilter: SourceStatusFilter = searchParams.status || "all";
  const spellingFilter: SourceSpellingFilter = searchParams.spelling || "all";
  const hasActiveFilters = statusFilter !== "all" || spellingFilter !== "all";
  const selectionScope = JSON.stringify([
    activeWorkspaceId,
    selectedCollectionId,
    selectedFolderId,
    statusFilter,
    spellingFilter,
  ]);
  const [selection, setSelection] = useState<{
    scope: string;
    items: Map<string, SourceResponse>;
  }>();
  const [selectingAll, setSelectingAll] = useState(false);
  const [bulkSources, setBulkSources] = useState<SourceResponse[] | null>(null);
  const selected =
    selection?.scope === selectionScope
      ? selection.items
      : new Map<string, SourceResponse>();

  // Local filter for loaded items on page
  const [searchTerm, setSearchTerm] = useState("");

  // Dialog States
  const [createCollectionOpen, setCreateCollectionOpen] = useState(false);
  const [editingCollection, setEditingCollection] =
    useState<CollectionResponse | null>(null);
  const [deletingCollection, setDeletingCollection] =
    useState<CollectionResponse | null>(null);

  const [createFolderOpen, setCreateFolderOpen] = useState(false);
  const [editingFolder, setEditingFolder] = useState<FolderResponse | null>(
    null,
  );
  const [movingFolder, setMovingFolder] = useState<FolderResponse | null>(null);
  const [deletingFolder, setDeletingFolder] = useState<FolderResponse | null>(
    null,
  );

  const [uploadDialogOpen, setUploadDialogOpen] = useState(false);
  const [droppedFiles, setDroppedFiles] = useState<File[]>([]);
  const [isFullPageDragging, setIsFullPageDragging] = useState(false);

  const [renamingSource, setRenamingSource] = useState<SourceResponse | null>(
    null,
  );
  const [movingSource, setMovingSource] = useState<SourceResponse | null>(null);
  const [deletingSource, setDeletingSource] = useState<SourceResponse | null>(
    null,
  );
  const [republishingCollection, setRepublishingCollection] = useState<{
    id: string;
    name: string;
  } | null>(null);
  const [isRepublishing, setIsRepublishing] = useState(false);

  // In-page Drag & Drop State
  const [dragPayload, setDragPayload] = useState<DragPayload | null>(null);
  const [dragOverFolderId, setDragOverFolderId] = useState<string | null>(null);
  const [isRootDropHovered, setIsRootDropHovered] = useState(false);

  const moveSourceMutation = useMoveSourceMutation(
    activeWorkspaceId,
    selectedCollectionId,
  );
  const moveFolderMutation = useMoveFolderMutation(
    activeWorkspaceId,
    selectedCollectionId,
  );

  const [pendingSpellingSourceId, setPendingSpellingSourceId] = useState<
    string | null
  >(null);
  const [awaitingSpellingPoll, setAwaitingSpellingPoll] = useState(false);

  useEffect(() => {
    if (!awaitingSpellingPoll) return;
    const timer = window.setTimeout(() => {
      setAwaitingSpellingPoll(false);
    }, 12_000);
    return () => window.clearTimeout(timer);
  }, [awaitingSpellingPoll]);

  const handleConfirmRepublish = async () => {
    if (!activeWorkspaceId || !republishingCollection) return;
    setIsRepublishing(true);
    try {
      await startCollectionIndexingRun(
        activeWorkspaceId,
        republishingCollection.id,
      );
      toast.success(
        `Đã bắt đầu phát hành lại kho "${republishingCollection.name}". Bạn có thể theo dõi tiến trình tại Tiến trình & Tác vụ.`,
      );
      setRepublishingCollection(null);
      void queryClient.invalidateQueries({
        queryKey: knowledgeKeys.collections(activeWorkspaceId),
      });
    } catch (error) {
      toast.error(
        error instanceof Error
          ? error.message
          : "Không thể phát hành lại kho tri thức.",
      );
    } finally {
      setIsRepublishing(false);
    }
  };

  const handleStopDocSpelling = async (doc: SourceResponse) => {
    const runId = doc.processing?.id;
    const revId = doc.processing?.revision_id;
    const collectionId = doc.collection_id || selectedCollectionId;
    if (!activeWorkspaceId || !collectionId || !runId || !revId) return;
    setPendingSpellingSourceId(doc.id);
    try {
      await cancelTextReview(
        activeWorkspaceId,
        collectionId,
        doc.id,
        revId,
        runId,
        { version: doc.review?.text_version ?? 0 },
      );
      toast.info(`Đã dừng soát chính tả cho "${doc.title}".`);
      void queryClient.invalidateQueries({ queryKey: knowledgeKeys.all });
      void queryClient.invalidateQueries({ queryKey: ocrReviewKeys.all });
    } catch (err) {
      toast.error(
        err instanceof Error ? err.message : "Chưa dừng được soát chính tả.",
      );
    } finally {
      setPendingSpellingSourceId(null);
    }
  };

  const handleRestartDocSpelling = async (
    doc: SourceResponse,
    retryMode: boolean,
  ) => {
    const runId = doc.processing?.id;
    const revId = doc.processing?.revision_id;
    const collectionId = doc.collection_id || selectedCollectionId;
    if (!activeWorkspaceId || !collectionId || !runId || !revId) return;
    const wasRunning = doc.review?.spelling === "running";
    setPendingSpellingSourceId(doc.id);
    try {
      const result = await rerunTextReview(
        activeWorkspaceId,
        collectionId,
        doc.id,
        revId,
        runId,
        {
          version: doc.review?.text_version ?? 0,
          retry: retryMode,
          force: !retryMode,
          cancel_running: wasRunning,
        },
      );
      if (result.status === "queued") {
        setAwaitingSpellingPoll(true);
      }
      toast.success(
        wasRunning
          ? `Đã dừng và chạy lại soát chính tả cho "${doc.title}".`
          : retryMode
            ? `Đã tiếp tục soát các đoạn còn thiếu cho "${doc.title}".`
            : `Đã gửi yêu cầu soát lại chính tả cho "${doc.title}".`,
      );
      void queryClient.invalidateQueries({ queryKey: knowledgeKeys.all });
      void queryClient.invalidateQueries({ queryKey: ocrReviewKeys.all });
    } catch (err) {
      toast.error(
        err instanceof Error
          ? err.message
          : "Chưa chạy lại được soát chính tả.",
      );
    } finally {
      setPendingSpellingSourceId(null);
    }
  };

  // Collections pagination (View 1)
  const [collectionsPageNo, setCollectionsPageNo] = useState(1);
  const [collectionsPageSize, setCollectionsPageSize] = useState(12);

  // Queries
  const {
    data: collectionsPage,
    isLoading: isCollectionsLoading,
    isError: isCollectionsError,
    error: collectionsError,
    refetch: refetchCollections,
  } = useCollectionsQuery(
    selectedCollectionId ? undefined : activeWorkspaceId,
    {
      page: collectionsPageNo,
      pageSize: collectionsPageSize,
    },
  );

  const collections = useMemo(
    () => collectionsPage?.items || [],
    [collectionsPage],
  );
  const totalCollections = collectionsPage?.meta?.total ?? collections.length;

  // Auto-redirect if only 1 collection and none chosen
  const activeCollection = useMemo(() => {
    if (selectedCollectionId) {
      return collections.find((c) => c.id === selectedCollectionId) || null;
    }
    return null;
  }, [collections, selectedCollectionId]);

  // Query specific collection detail if not in list yet
  const { data: directCollection } = useCollectionQuery(
    activeWorkspaceId,
    selectedCollectionId,
  );

  const currentCollection = activeCollection || directCollection || null;

  // Query folders inside current collection
  const { data: folders = [], refetch: refetchFolders } = useFoldersQuery(
    activeWorkspaceId,
    selectedCollectionId,
  );

  // Active folder object if navigating inside a subfolder
  const currentFolder = useMemo(() => {
    if (!selectedFolderId || selectedFolderId === "root") return null;
    return folders.find((f) => f.id === selectedFolderId) || null;
  }, [folders, selectedFolderId]);

  // Query sources inside current collection/folder
  const {
    data: sourcesPage,
    isLoading: isSourcesLoading,
    isError: isSourcesError,
    error: sourcesError,
    refetch: refetchSources,
    isFetching: isSourcesFetching,
  } = useSourcesQuery(
    activeWorkspaceId,
    selectedCollectionId,
    {
      folderId: selectedFolderId || "root",
      allFolders: selectedFolderId === "all",
      page: currentPage,
      pageSize,
      statusFilter,
      spellingFilter,
    },
    { awaitingPoll: awaitingSpellingPoll },
  );

  const sources = useMemo(() => sourcesPage?.items || [], [sourcesPage]);

  const { data: pendingCollectionDeletions = [] } = usePendingDeletionsQuery(
    activeWorkspaceId,
    { kind: "collection" },
    !selectedCollectionId,
  );
  const { data: pendingSourceDeletions = [] } = usePendingDeletionsQuery(
    activeWorkspaceId,
    { kind: "source", collectionId: selectedCollectionId },
    Boolean(selectedCollectionId),
  );

  const prevCollectionDelCount = useRef(0);
  useEffect(() => {
    if (
      prevCollectionDelCount.current > 0 &&
      pendingCollectionDeletions.length < prevCollectionDelCount.current
    ) {
      void refetchCollections();
    }
    prevCollectionDelCount.current = pendingCollectionDeletions.length;
  }, [pendingCollectionDeletions.length, refetchCollections]);

  const prevSourceDelCount = useRef(0);
  useEffect(() => {
    if (
      prevSourceDelCount.current > 0 &&
      pendingSourceDeletions.length < prevSourceDelCount.current
    ) {
      void refetchSources();
      void refetchCollections();
    }
    prevSourceDelCount.current = pendingSourceDeletions.length;
  }, [pendingSourceDeletions.length, refetchCollections, refetchSources]);

  const deletingCollections = useMemo(() => {
    const activeIds = new Set(collections.map((c) => c.id));
    return pendingCollectionDeletions.filter(
      (item) => !activeIds.has(item.resource_id),
    );
  }, [collections, pendingCollectionDeletions]);

  // Local search filter applied on the current page's sources
  const filteredSources = useMemo(() => {
    if (!searchTerm.trim()) return sources;
    const term = searchTerm.toLowerCase();
    return sources.filter(
      (s) =>
        s.title.toLowerCase().includes(term) ||
        s.file_name.toLowerCase().includes(term) ||
        (s.document_number ?? "").toLowerCase().includes(term),
    );
  }, [sources, searchTerm]);

  const selectedOnPage = filteredSources.filter((item) =>
    selected.has(item.id),
  ).length;
  const pageChecked =
    selectedOnPage > 0 && selectedOnPage === filteredSources.length;

  function selectItems(items: SourceResponse[], checked: boolean) {
    setSelection((previous) => {
      const next = new Map(
        previous?.scope === selectionScope ? previous.items : undefined,
      );
      for (const item of items) {
        if (checked) next.set(item.id, item);
        else next.delete(item.id);
      }
      return { scope: selectionScope, items: next };
    });
  }

  async function selectAll() {
    if (selectingAll || !activeWorkspaceId || !selectedCollectionId) return;
    setSelectingAll(true);
    try {
      const folderId = selectedFolderId;
      const items = await listAllSources(
        activeWorkspaceId,
        selectedCollectionId,
        {
          allFolders: !folderId || folderId === "root" || folderId === "all",
          folderId,
        },
      );
      selectItems(
        hasActiveFilters
          ? items.filter((item) =>
              matchesSourceFilters(item, { statusFilter, spellingFilter }),
            )
          : items,
        true,
      );
    } catch (error: unknown) {
      toast.error(
        error instanceof Error
          ? error.message
          : "Không tải được toàn bộ tài liệu.",
      );
    } finally {
      setSelectingAll(false);
    }
  }

  function openBulkApproval() {
    const liveRows = new Map(sources.map((item) => [item.id, item]));
    setBulkSources(
      [...selected.values()].map((item) => liveRows.get(item.id) ?? item),
    );
  }

  // Filtered folders
  const currentLevelFolders = useMemo(() => {
    if (!selectedFolderId || selectedFolderId === "root") {
      return folders.filter((f) => !f.parent_id);
    }
    return folders.filter((f) => f.parent_id === selectedFolderId);
  }, [folders, selectedFolderId]);

  // Tổng số tài liệu của từng thư mục (gồm cả thư mục con)
  const folderTotalSourceCounts = useMemo(() => {
    const childrenByParent = new Map<string, FolderResponse[]>();
    const byId = new Map<string, FolderResponse>();
    for (const folder of folders) {
      byId.set(folder.id, folder);
      if (folder.parent_id) {
        const list = childrenByParent.get(folder.parent_id) ?? [];
        list.push(folder);
        childrenByParent.set(folder.parent_id, list);
      }
    }
    const memo = new Map<string, number>();
    const computeTotal = (id: string, visited: Set<string>): number => {
      const cached = memo.get(id);
      if (cached !== undefined) return cached;
      if (visited.has(id)) return 0;
      visited.add(id);
      const node = byId.get(id);
      if (!node) return 0;
      let total = node.source_count ?? 0;
      for (const child of childrenByParent.get(id) ?? []) {
        total += computeTotal(child.id, visited);
      }
      memo.set(id, total);
      return total;
    };
    for (const folder of folders) {
      computeTotal(folder.id, new Set());
    }
    return memo;
  }, [folders]);

  // Handlers
  const handleSelectCollection = (collectionId: string) => {
    void navigate({
      search: (prev) => ({
        ...prev,
        collectionId,
        folderId: undefined,
        page: 1,
      }),
    });
  };

  const handleSelectFolder = (folderId?: string) => {
    void navigate({
      search: (prev) => ({
        ...prev,
        folderId: folderId || undefined,
        page: 1,
      }),
    });
  };

  const handlePageChange = (newPage: number) => {
    void navigate({
      search: (prev) => ({
        ...prev,
        page: newPage,
      }),
    });
  };

  const handlePageSizeChange = (newSize: number) => {
    void navigate({
      search: (prev) => ({
        ...prev,
        pageSize: newSize,
        page: 1,
      }),
    });
  };

  const handleViewModeChange = (newView: ViewMode) => {
    void navigate({
      search: (prev) => ({
        ...prev,
        view: newView,
      }),
    });
  };

  // In-page Drag and Drop handlers
  const handleDocDragStart = (e: React.DragEvent, doc: SourceResponse) => {
    setDragPayload({ type: "document", doc });
    e.dataTransfer.setData("application/qnu-doc-id", doc.id);
    e.dataTransfer.setData("application/qnu-type", "document");
    e.dataTransfer.effectAllowed = "move";
  };

  const handleFolderDragStart = (
    e: React.DragEvent,
    folder: FolderResponse,
  ) => {
    setDragPayload({ type: "folder", folder });
    e.dataTransfer.setData("application/qnu-folder-id", folder.id);
    e.dataTransfer.setData("application/qnu-type", "folder");
    e.dataTransfer.effectAllowed = "move";
  };

  const handleDragEnd = () => {
    setDragPayload(null);
    setDragOverFolderId(null);
    setIsRootDropHovered(false);
  };

  const handleFolderDragOver = (e: React.DragEvent, targetFolderId: string) => {
    if (!dragPayload) return;
    if (dragPayload.type === "document") {
      if (dragPayload.doc.folder_id === targetFolderId) return;
      e.preventDefault();
      e.stopPropagation();
      e.dataTransfer.dropEffect = "move";
      if (dragOverFolderId !== targetFolderId) {
        setDragOverFolderId(targetFolderId);
      }
    } else if (dragPayload.type === "folder") {
      if (dragPayload.folder.id === targetFolderId) return;
      e.preventDefault();
      e.stopPropagation();
      e.dataTransfer.dropEffect = "move";
      if (dragOverFolderId !== targetFolderId) {
        setDragOverFolderId(targetFolderId);
      }
    }
  };

  const handleFolderDragLeave = (
    e: React.DragEvent,
    targetFolderId: string,
  ) => {
    e.preventDefault();
    e.stopPropagation();
    if (dragOverFolderId === targetFolderId) {
      setDragOverFolderId(null);
    }
  };

  const handleFolderDrop = async (
    e: React.DragEvent,
    targetFolder: FolderResponse,
  ) => {
    e.preventDefault();
    e.stopPropagation();
    if (!dragPayload) return;

    if (dragPayload.type === "document") {
      const doc = dragPayload.doc;
      if (doc.folder_id !== targetFolder.id) {
        try {
          await moveSourceMutation.mutateAsync({
            sourceId: doc.id,
            data: { target_folder_id: targetFolder.id },
          });
          toast.success(
            `Đã chuyển "${doc.title}" vào thư mục "${targetFolder.name}"`,
          );
          void refetchSources();
          void refetchFolders();
        } catch (err: unknown) {
          const msg =
            err instanceof Error ? err.message : "Không thể di chuyển tài liệu";
          toast.error(msg);
        }
      }
    } else if (dragPayload.type === "folder") {
      const folder = dragPayload.folder;
      if (
        folder.id !== targetFolder.id &&
        folder.parent_id !== targetFolder.id
      ) {
        try {
          await moveFolderMutation.mutateAsync({
            folderId: folder.id,
            data: { target_parent_id: targetFolder.id },
          });
          toast.success(
            `Đã chuyển thư mục "${folder.name}" vào "${targetFolder.name}"`,
          );
          void refetchFolders();
        } catch (err: unknown) {
          const msg =
            err instanceof Error ? err.message : "Không thể di chuyển thư mục";
          toast.error(msg);
        }
      }
    }
    handleDragEnd();
  };

  const handleDropOnRoot = async (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    setIsRootDropHovered(false);

    if (dragPayload?.type === "document") {
      const doc = dragPayload.doc;
      if (doc.folder_id !== null) {
        try {
          await moveSourceMutation.mutateAsync({
            sourceId: doc.id,
            data: { target_folder_id: null },
          });
          toast.success(`Đã chuyển "${doc.title}" về Gốc kho tri thức`);
          void refetchSources();
          void refetchFolders();
        } catch (err: unknown) {
          const msg =
            err instanceof Error
              ? err.message
              : "Không thể di chuyển tài liệu về gốc";
          toast.error(msg);
        }
      }
    }
    handleDragEnd();
  };

  // Full-page drag-and-drop
  const handleDragOver = (e: React.DragEvent) => {
    e.preventDefault();
    if (dragPayload) return;
    if (e.dataTransfer.types.includes("Files")) {
      setIsFullPageDragging(true);
    }
  };

  const handleDragLeave = (e: React.DragEvent) => {
    if (e.currentTarget.contains(e.relatedTarget as Node)) return;
    setIsFullPageDragging(false);
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setIsFullPageDragging(false);
    if (dragPayload) return;
    const files = Array.from(e.dataTransfer.files ?? []);
    if (files.length > 0) {
      setDroppedFiles(files);
      setUploadDialogOpen(true);
    }
  };

  // ==========================================
  // VIEW 1: Trang Danh sách Kho Tri Thức (Chưa chọn kho)
  // ==========================================
  if (!selectedCollectionId) {
    return (
      <div className="w-full max-w-[1600px] mx-auto px-4 py-6 sm:px-6 sm:py-7 lg:px-8 space-y-6">
        <PageHeader
          eyebrow="Tài liệu & Dữ liệu"
          title="Kho tri thức"
          description="Quản lý các kho tài liệu văn bản phục vụ Trợ lý AI và tra cứu tri thức."
          actions={
            <Button
              onClick={() => setCreateCollectionOpen(true)}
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
              onClick: () => {
                void refetchCollections();
              },
            }}
          />
        ) : collections.length === 0 && deletingCollections.length === 0 ? (
          <EmptyState
            title="Đơn vị chưa có kho tri thức nào"
            description="Tạo kho tri thức đầu tiên để bắt đầu lưu trữ và bóc tách tài liệu phục vụ hỏi đáp."
            action={{
              label: "Tạo kho đầu tiên",
              onClick: () => setCreateCollectionOpen(true),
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
                          onClick={() => handleSelectCollection(col.id)}
                          className="gap-2"
                        >
                          <FolderOpen className="size-3.5" />
                          <span>Mở kho tri thức</span>
                        </DropdownMenuItem>
                        <DropdownMenuItem
                          onClick={() => setEditingCollection(col)}
                          className="gap-2"
                        >
                          <Pencil className="size-3.5" />
                          <span>Chỉnh sửa thông tin</span>
                        </DropdownMenuItem>
                        <DropdownMenuItem
                          disabled={col.source_count === 0 || isRepublishing}
                          onClick={() =>
                            setRepublishingCollection({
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
                          onClick={() => setDeletingCollection(col)}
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
            onPageChange={setCollectionsPageNo}
            onPageSizeChange={(nextSize) => {
              setCollectionsPageSize(nextSize);
              setCollectionsPageNo(1);
            }}
          />
        )}

        <CollectionFormDialog
          open={createCollectionOpen || Boolean(editingCollection)}
          onOpenChange={(open) => {
            if (!open) {
              setCreateCollectionOpen(false);
              setEditingCollection(null);
            }
          }}
          workspaceId={activeWorkspaceId || ""}
          collection={editingCollection}
          onSuccess={(item) => {
            void refetchCollections();
            if (!editingCollection) {
              handleSelectCollection(item.id);
            }
          }}
        />

        <LifecycleDeleteDialog
          open={Boolean(deletingCollection)}
          onOpenChange={(open) => !open && setDeletingCollection(null)}
          workspaceId={activeWorkspaceId || ""}
          kind="collection"
          resourceId={deletingCollection?.id || null}
          resourceTitle={deletingCollection?.name || ""}
          onSuccess={() => void refetchCollections()}
        />

        <ConfirmDialog
          open={Boolean(republishingCollection)}
          onOpenChange={(open) => {
            if (!open && !isRepublishing) setRepublishingCollection(null);
          }}
          title="Phát hành lại kho tri thức"
          description={
            <>
              Hệ thống sẽ đồng bộ lại toàn bộ tài liệu đã duyệt và phát hành
              trong kho{" "}
              <strong className="font-medium text-foreground">
                {republishingCollection?.name}
              </strong>{" "}
              để Trợ lý AI tra cứu chính xác hơn. Quá trình chạy ngầm và không
              làm gián đoạn hội thoại hiện tại.
            </>
          }
          confirmLabel="Phát hành lại"
          confirmVariant="default"
          isLoading={isRepublishing}
          onConfirm={() => void handleConfirmRepublish()}
        />
      </div>
    );
  }

  // ==========================================
  // VIEW 2: Trang Bên Trong Kho Tri Thức (Thư mục & Tài liệu thật)
  // ==========================================
  const totalSources = sourcesPage?.meta?.total ?? sources.length;

  return (
    <section
      aria-label="Khu vực quản lý kho tri thức"
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
      className="w-full max-w-[1600px] mx-auto px-4 py-6 sm:px-6 sm:py-7 lg:px-8 space-y-6 min-h-screen relative min-w-0"
    >
      {/* Full-page Drag & Drop Overlay */}
      {isFullPageDragging && (
        <div className="fixed inset-0 z-50 bg-background/80 backdrop-blur-sm flex flex-col items-center justify-center p-8 animate-in fade-in-0 duration-150">
          <div className="flex flex-col items-center max-w-md text-center p-10 rounded-2xl border-2 border-dashed border-primary bg-primary/5 shadow-xl">
            <div className="size-16 rounded-full bg-primary/10 text-primary flex items-center justify-center mb-4 ring-8 ring-primary/5 animate-pulse">
              <Upload className="size-8" />
            </div>
            <h3 className="text-base font-semibold text-foreground">
              Thả tệp vào đây để tải vào kho
            </h3>
            <p className="text-xs text-muted-foreground mt-2">
              Hệ thống sẽ tải tệp lên và tự động khởi chạy tiến trình bóc tách
              AI.
            </p>
            <div className="mt-4 text-xs text-primary font-medium bg-primary/10 px-3 py-1 rounded-full">
              Hỗ trợ .PDF, .DOCX, .XLSX, .PPTX, .MD, .TXT (Tối đa 60 MB/tệp)
            </div>
          </div>
        </div>
      )}

      {/* 1. KTX-style Detail Back Nav + Page Header */}
      <DetailBackNav
        backLabel={
          currentFolder
            ? currentCollection?.name || "Kho tri thức"
            : "Kho tri thức"
        }
        to="/knowledge"
        search={
          currentFolder
            ? { collectionId: selectedCollectionId, folderId: undefined }
            : { collectionId: undefined, folderId: undefined }
        }
        currentLabel={
          currentFolder
            ? currentFolder.name
            : currentCollection?.name || "Kho tri thức"
        }
        backLinkClassName={cn(
          isRootDropHovered &&
            "rounded px-1.5 py-0.5 bg-primary/15 text-primary ring-1 ring-primary",
        )}
        onBackDragOver={(e) => {
          if (dragPayload?.type === "document") {
            e.preventDefault();
            e.stopPropagation();
            e.dataTransfer.dropEffect = "move";
            setIsRootDropHovered(true);
          }
        }}
        onBackDragLeave={() => setIsRootDropHovered(false)}
        onBackDrop={(e) => void handleDropOnRoot(e)}
      />

      <PageHeader
        eyebrow={
          currentFolder
            ? `Kho: ${currentCollection?.name || ""}`
            : "Kho tri thức"
        }
        title={
          currentFolder
            ? currentFolder.name
            : currentCollection?.name || "Kho tri thức"
        }
        description={
          currentCollection?.description ||
          "Quản lý tệp tài liệu và chuẩn bị dữ liệu tri thức phục vụ Trợ lý AI."
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {currentCollection && (
              <Button
                variant="outline"
                disabled={totalSources === 0 || isRepublishing}
                onClick={() =>
                  setRepublishingCollection({
                    id: currentCollection.id,
                    name: currentCollection.name,
                  })
                }
                className="gap-1.5 whitespace-nowrap"
              >
                <RefreshCw className="size-4" />
                <span>Phát hành lại</span>
              </Button>
            )}
            <Button
              variant="outline"
              onClick={() => setCreateFolderOpen(true)}
              className="gap-1.5 whitespace-nowrap"
            >
              <FolderPlus className="size-4" />
              <span>Thư mục mới</span>
            </Button>
            <Button
              onClick={() => {
                setDroppedFiles([]);
                setUploadDialogOpen(true);
              }}
              className="gap-1.5 shadow-2xs whitespace-nowrap"
            >
              <Upload className="size-4" />
              <span>Tải tài liệu</span>
            </Button>
          </div>
        }
      />

      {/* 2. Flat Filter Bar (KTX style - search left, Select filters + ViewModeToggle right) */}
      <div className="flex flex-col lg:flex-row items-stretch lg:items-center justify-between gap-3 pb-2 border-b border-border/60">
        <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2.5 min-w-0">
          <DebouncedSearchInput
            value={searchTerm}
            onChange={setSearchTerm}
            placeholder="Tìm theo tên hoặc số hiệu văn bản..."
            className="w-full sm:w-72"
          />
          {searchTerm && (
            <span className="text-xs text-muted-foreground whitespace-nowrap">
              (Lọc trên {sources.length} tài liệu của trang)
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Select
            value={statusFilter}
            onValueChange={(value) => {
              const next = value as SourceStatusFilter;
              setSelection(undefined);
              void navigate({
                search: (previous) => ({
                  ...previous,
                  status: next === "all" ? undefined : next,
                  page: 1,
                }),
              });
            }}
          >
            <SelectTrigger
              className="h-[var(--control-height)] w-full sm:w-auto sm:min-w-40"
              aria-label="Lọc theo trạng thái tài liệu"
            >
              <SelectValue placeholder="Tất cả trạng thái" />
            </SelectTrigger>
            <SelectContent align="end">
              <SelectItem value="all">Tất cả trạng thái</SelectItem>
              <SelectItem value="ready_to_approve">Sẵn sàng duyệt</SelectItem>
              <SelectItem value="approved">Đã duyệt</SelectItem>
              <SelectItem value="published">Đã phát hành</SelectItem>
              <SelectItem value="processing">Đang xử lý</SelectItem>
              <SelectItem value="failed">Có lỗi</SelectItem>
            </SelectContent>
          </Select>

          <Select
            value={spellingFilter}
            onValueChange={(value) => {
              const next = value as SourceSpellingFilter;
              setSelection(undefined);
              void navigate({
                search: (previous) => ({
                  ...previous,
                  spelling: next === "all" ? undefined : next,
                  page: 1,
                }),
              });
            }}
          >
            <SelectTrigger
              className="h-[var(--control-height)] w-full sm:w-auto sm:min-w-40"
              aria-label="Lọc theo soát chính tả"
            >
              <SelectValue placeholder="Tất cả chính tả" />
            </SelectTrigger>
            <SelectContent align="end">
              <SelectItem value="all">Tất cả chính tả</SelectItem>
              <SelectItem value="needs_review">Có lỗi cần xem</SelectItem>
              <SelectItem value="incomplete">Chưa soát đủ</SelectItem>
              <SelectItem value="running">Đang soát</SelectItem>
              <SelectItem value="clean">Không lỗi / Đã xong</SelectItem>
              <SelectItem value="failed">Lỗi soát</SelectItem>
            </SelectContent>
          </Select>

          {hasActiveFilters && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setSelection(undefined);
                void navigate({
                  search: (previous) => ({
                    ...previous,
                    status: undefined,
                    spelling: undefined,
                    page: 1,
                  }),
                });
              }}
              className="h-9 px-2.5 text-muted-foreground hover:text-foreground"
            >
              Xóa lọc
            </Button>
          )}

          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              void refetchFolders();
              void refetchSources();
            }}
            disabled={isSourcesFetching}
            className="h-9 px-2.5 text-muted-foreground hover:text-foreground gap-1.5"
            title="Làm mới dữ liệu từ máy chủ"
          >
            <RefreshCw
              className={cn("size-3.5", isSourcesFetching && "animate-spin")}
            />
            <span className="hidden sm:inline">Làm mới</span>
          </Button>
          <ViewModeToggle value={viewMode} onChange={handleViewModeChange} />
        </div>
      </div>

      {/* 3. Folders Section (Lưới thư mục thật) */}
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
                onClick={() => handleSelectFolder(undefined)}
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
                  onDragStart={(e) => handleFolderDragStart(e, f)}
                  onDragEnd={handleDragEnd}
                  onDragOver={(e) => handleFolderDragOver(e, f.id)}
                  onDragLeave={(e) => handleFolderDragLeave(e, f.id)}
                  onDrop={(e) => void handleFolderDrop(e, f)}
                  onClick={() => handleSelectFolder(f.id)}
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
                            setEditingFolder(f);
                          }}
                          className="gap-2"
                        >
                          <Pencil className="size-3.5" />
                          <span>Đổi tên</span>
                        </DropdownMenuItem>
                        <DropdownMenuItem
                          onClick={(e) => {
                            e.stopPropagation();
                            setMovingFolder(f);
                          }}
                          className="gap-2"
                        >
                          <span>Di chuyển</span>
                        </DropdownMenuItem>
                        <DropdownMenuSeparator />
                        <DropdownMenuItem
                          onClick={(e) => {
                            e.stopPropagation();
                            setDeletingFolder(f);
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

      {/* Subfolder Drop-out Zone when user is dragging a file inside a subfolder */}
      {dragPayload?.type === "document" && selectedFolderId && (
        <section
          aria-label="Khu vực thả tệp về thư mục gốc"
          onDragOver={(e) => {
            e.preventDefault();
            e.stopPropagation();
            e.dataTransfer.dropEffect = "move";
            setIsRootDropHovered(true);
          }}
          onDragLeave={() => setIsRootDropHovered(false)}
          onDrop={(e) => void handleDropOnRoot(e)}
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

      {/* Active background source deletions inside collection */}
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

      {/* 4. Sources Section (Bảng hoặc Lưới tài liệu thật) */}
      <div className="space-y-3 min-w-0">
        <div className="flex items-center justify-between text-xs font-semibold text-foreground px-0.5">
          <span>Tài liệu lưu trữ ({totalSources})</span>
          {selectedFolderId && (
            <Button
              variant="link"
              size="sm"
              onClick={() => handleSelectFolder(undefined)}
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
                  selectItems(filteredSources, checked === true)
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
              onClick: () => {
                void refetchSources();
              },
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
                    onClick: () => {
                      setSelection(undefined);
                      void navigate({
                        search: (previous) => ({
                          ...previous,
                          status: undefined,
                          spelling: undefined,
                          page: 1,
                        }),
                      });
                    },
                  }
                : !searchTerm
                  ? {
                      label: "Tải tài liệu ngay",
                      onClick: () => {
                        setDroppedFiles([]);
                        setUploadDialogOpen(true);
                      },
                    }
                  : undefined
            }
          />
        ) : viewMode === "table" ? (
          /* TABLE VIEW */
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
                        selectItems(filteredSources, checked === true)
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
                      onDragStart={(e) => handleDocDragStart(e, doc)}
                      onDragEnd={handleDragEnd}
                      onClick={() =>
                        void navigate({
                          to: "/knowledge/$sourceId",
                          params: { sourceId: doc.id },
                          search: { collectionId: selectedCollectionId },
                        })
                      }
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
                            selectItems([doc], checked === true)
                          }
                        />
                      </TableCell>
                      {/* Cột 1: Icon loại tệp */}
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

                      {/* Cột 2: Tên tài liệu */}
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

                      {/* Cột 3: Trạng thái vòng đời */}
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

                      {/* Cột 4: Dung lượng */}
                      <TableCell className="text-right text-xs tabular-nums text-muted-foreground whitespace-nowrap">
                        {formatFileSize(doc.size_bytes)}
                      </TableCell>

                      {/* Cột 5: Phiên bản */}
                      <TableCell className="text-center text-xs tabular-nums text-muted-foreground whitespace-nowrap">
                        v{doc.current_revision_no}
                      </TableCell>

                      {/* Cột 6: Ngày cập nhật */}
                      <TableCell className="text-xs tabular-nums text-muted-foreground whitespace-nowrap">
                        {new Date(doc.updated_at).toLocaleDateString("vi-VN", {
                          hour: "2-digit",
                          minute: "2-digit",
                        })}
                      </TableCell>

                      {/* Cột 7: Menu ⋯ duy nhất */}
                      <TableCell
                        className="text-right"
                        onClick={(e) => e.stopPropagation()}
                      >
                        <DropdownMenu>
                          <DropdownMenuTrigger asChild>
                            <Button
                              variant="ghost"
                              size="sm"
                              className="size-7 p-0 text-muted-foreground hover:text-foreground"
                              aria-label="Thao tác"
                            >
                              <MoreHorizontal className="size-4" />
                            </Button>
                          </DropdownMenuTrigger>
                          <DropdownMenuContent
                            align="end"
                            className="w-48 text-xs"
                          >
                            <DropdownMenuItem
                              onClick={() =>
                                void navigate({
                                  to: "/knowledge/$sourceId",
                                  params: { sourceId: doc.id },
                                  search: {
                                    collectionId: selectedCollectionId,
                                  },
                                })
                              }
                              className="gap-2 font-medium"
                            >
                              <FileText className="size-3.5 text-primary" />
                              <span>Chi tiết & Biên soạn</span>
                            </DropdownMenuItem>
                            <DropdownMenuItem
                              onClick={() => setRenamingSource(doc)}
                              className="gap-2"
                            >
                              <Pencil className="size-3.5" />
                              <span>Sửa tên &amp; số hiệu</span>
                            </DropdownMenuItem>
                            <DropdownMenuItem
                              onClick={() => setMovingSource(doc)}
                              className="gap-2"
                            >
                              <Folder className="size-3.5" />
                              <span>Di chuyển</span>
                            </DropdownMenuItem>
                            {doc.processing?.id &&
                              doc.processing?.revision_id &&
                              doc.review?.spelling === "running" && (
                                <>
                                  <DropdownMenuSeparator />
                                  <DropdownMenuItem
                                    disabled={
                                      pendingSpellingSourceId === doc.id
                                    }
                                    onClick={() =>
                                      void handleStopDocSpelling(doc)
                                    }
                                    className="gap-2"
                                  >
                                    <Square className="size-3.5" />
                                    <span>Dừng soát chính tả</span>
                                  </DropdownMenuItem>
                                  <DropdownMenuItem
                                    disabled={
                                      pendingSpellingSourceId === doc.id
                                    }
                                    onClick={() =>
                                      void handleRestartDocSpelling(doc, false)
                                    }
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
                                    disabled={
                                      pendingSpellingSourceId === doc.id
                                    }
                                    onClick={() =>
                                      void handleRestartDocSpelling(doc, true)
                                    }
                                    className="gap-2"
                                  >
                                    <RotateCcw className="size-3.5" />
                                    <span>Soát tiếp chính tả</span>
                                  </DropdownMenuItem>
                                  <DropdownMenuItem
                                    disabled={
                                      pendingSpellingSourceId === doc.id
                                    }
                                    onClick={() =>
                                      void handleRestartDocSpelling(doc, false)
                                    }
                                    className="gap-2"
                                  >
                                    <RefreshCw className="size-3.5" />
                                    <span>Rà soát lại từ đầu</span>
                                  </DropdownMenuItem>
                                </>
                              )}
                            <DropdownMenuSeparator />
                            <DropdownMenuItem
                              onClick={() => setDeletingSource(doc)}
                              className="gap-2 text-destructive focus:text-destructive focus:bg-destructive/10"
                            >
                              <Trash2 className="size-3.5" />
                              <span>Xóa tài liệu</span>
                            </DropdownMenuItem>
                          </DropdownMenuContent>
                        </DropdownMenu>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        ) : (
          /* GRID VIEW */
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
            {filteredSources.map((doc) => {
              const statusInfo = resolveSourceDisplayStatus(doc);
              const isDocBeingDragged =
                dragPayload?.type === "document" &&
                dragPayload.doc.id === doc.id;

              return (
                <Card
                  key={doc.id}
                  draggable={true}
                  onDragStart={(e) => handleDocDragStart(e, doc)}
                  onDragEnd={handleDragEnd}
                  onClick={() =>
                    void navigate({
                      to: "/knowledge/$sourceId",
                      params: { sourceId: doc.id },
                      search: { collectionId: selectedCollectionId },
                    })
                  }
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
                            selectItems([doc], checked === true)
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

                      <DropdownMenu>
                        <DropdownMenuTrigger
                          asChild
                          onClick={(e) => e.stopPropagation()}
                        >
                          <Button
                            variant="ghost"
                            size="sm"
                            className="size-6 p-0 text-muted-foreground hover:text-foreground shrink-0"
                          >
                            <MoreHorizontal className="size-3.5" />
                          </Button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent
                          align="end"
                          className="w-44 text-xs"
                        >
                          <DropdownMenuItem
                            onClick={() =>
                              void navigate({
                                to: "/knowledge/$sourceId",
                                params: { sourceId: doc.id },
                                search: { collectionId: selectedCollectionId },
                              })
                            }
                            className="gap-2"
                          >
                            <FileText className="size-3.5" />
                            <span>Chi tiết & Biên tập</span>
                          </DropdownMenuItem>
                          <DropdownMenuItem
                            onClick={() => setRenamingSource(doc)}
                            className="gap-2"
                          >
                            <Pencil className="size-3.5" />
                            <span>Sửa tên &amp; số hiệu</span>
                          </DropdownMenuItem>
                          <DropdownMenuItem
                            onClick={() => setMovingSource(doc)}
                            className="gap-2"
                          >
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
                                  onClick={() =>
                                    void handleStopDocSpelling(doc)
                                  }
                                  className="gap-2"
                                >
                                  <Square className="size-3.5" />
                                  <span>Dừng soát chính tả</span>
                                </DropdownMenuItem>
                                <DropdownMenuItem
                                  disabled={pendingSpellingSourceId === doc.id}
                                  onClick={() =>
                                    void handleRestartDocSpelling(doc, false)
                                  }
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
                                  onClick={() =>
                                    void handleRestartDocSpelling(doc, true)
                                  }
                                  className="gap-2"
                                >
                                  <RotateCcw className="size-3.5" />
                                  <span>Soát tiếp chính tả</span>
                                </DropdownMenuItem>
                                <DropdownMenuItem
                                  disabled={pendingSpellingSourceId === doc.id}
                                  onClick={() =>
                                    void handleRestartDocSpelling(doc, false)
                                  }
                                  className="gap-2"
                                >
                                  <RefreshCw className="size-3.5" />
                                  <span>Rà soát lại từ đầu</span>
                                </DropdownMenuItem>
                              </>
                            )}
                          <DropdownMenuSeparator />
                          <DropdownMenuItem
                            onClick={() => setDeletingSource(doc)}
                            className="gap-2 text-destructive focus:text-destructive focus:bg-destructive/10"
                          >
                            <Trash2 className="size-3.5" />
                            <span>Xóa</span>
                          </DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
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

        {/* Server-based Pagination */}
        {totalSources > 0 && (
          <DataPagination
            page={currentPage}
            pageSize={pageSize}
            total={totalSources}
            itemLabel="tài liệu"
            onPageChange={handlePageChange}
            onPageSizeChange={handlePageSizeChange}
          />
        )}
      </div>

      <DataTableBulkActions
        selectedCount={selected.size}
        selectedLabel="tài liệu"
        onClear={() => setSelection(undefined)}
      >
        <Button
          variant="outline"
          size="sm"
          disabled={selectingAll}
          onClick={() => void selectAll()}
          className="h-8 gap-1.5 rounded-xl border-border/80 px-3 text-xs font-medium shadow-2xs hover:bg-muted"
        >
          <ListChecks className="size-3.5" />
          <span>
            {selectingAll
              ? "Đang chọn…"
              : selectedFolderId &&
                  selectedFolderId !== "all" &&
                  selectedFolderId !== "root"
                ? "Chọn cả thư mục"
                : "Chọn cả kho"}
          </span>
        </Button>
        <Button
          variant="outline"
          size="sm"
          disabled={selectingAll}
          onClick={openBulkApproval}
          className="h-8 gap-1.5 rounded-xl border-border/80 px-3 text-xs font-medium shadow-2xs hover:bg-muted"
        >
          <CheckCircle2 className="size-3.5" />
          <span>Duyệt &amp; phát hành ({selected.size})</span>
        </Button>
      </DataTableBulkActions>

      {/* DIALOGS */}
      {bulkSources && (
        <BulkApprovalDialog
          sources={bulkSources}
          onClose={() => setBulkSources(null)}
          onComplete={(approved) => {
            selectItems(
              bulkSources.filter((source) => approved.includes(source.id)),
              false,
            );
            void queryClient.invalidateQueries({ queryKey: knowledgeKeys.all });
          }}
        />
      )}
      <FolderFormDialog
        open={createFolderOpen || Boolean(editingFolder)}
        onOpenChange={(open) => {
          if (!open) {
            setCreateFolderOpen(false);
            setEditingFolder(null);
          }
        }}
        workspaceId={activeWorkspaceId || ""}
        collectionId={selectedCollectionId}
        parentFolderId={selectedFolderId}
        folder={editingFolder}
        onSuccess={() => void refetchFolders()}
      />

      <FolderMoveDialog
        open={Boolean(movingFolder)}
        onOpenChange={(open) => !open && setMovingFolder(null)}
        workspaceId={activeWorkspaceId || ""}
        collectionId={selectedCollectionId}
        folder={movingFolder}
        onSuccess={() => void refetchFolders()}
      />

      <FolderDeleteDialog
        open={Boolean(deletingFolder)}
        onOpenChange={(open) => !open && setDeletingFolder(null)}
        workspaceId={activeWorkspaceId || ""}
        collectionId={selectedCollectionId}
        folder={deletingFolder}
        onSuccess={() => void refetchFolders()}
      />

      <SourceUploadDialog
        open={uploadDialogOpen}
        onOpenChange={setUploadDialogOpen}
        workspaceId={activeWorkspaceId || ""}
        collectionId={selectedCollectionId}
        folders={folders}
        defaultFolderId={selectedFolderId}
        initialFiles={droppedFiles}
        onSuccess={() => {
          void refetchSources();
          void refetchCollections();
        }}
      />

      <SourceRenameDialog
        open={Boolean(renamingSource)}
        onOpenChange={(open) => !open && setRenamingSource(null)}
        workspaceId={activeWorkspaceId || ""}
        collectionId={selectedCollectionId}
        source={renamingSource}
        onSuccess={() => void refetchSources()}
      />

      <SourceMoveDialog
        open={Boolean(movingSource)}
        onOpenChange={(open) => !open && setMovingSource(null)}
        workspaceId={activeWorkspaceId || ""}
        collectionId={selectedCollectionId}
        source={movingSource}
        onSuccess={() => void refetchSources()}
      />

      <LifecycleDeleteDialog
        open={Boolean(deletingSource)}
        onOpenChange={(open) => !open && setDeletingSource(null)}
        workspaceId={activeWorkspaceId || ""}
        kind="source"
        resourceId={deletingSource?.id || null}
        resourceTitle={deletingSource?.title || ""}
        onSuccess={() => {
          void refetchSources();
          void refetchCollections();
        }}
      />

      <ConfirmDialog
        open={Boolean(republishingCollection)}
        onOpenChange={(open) => {
          if (!open && !isRepublishing) setRepublishingCollection(null);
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
        onConfirm={() => void handleConfirmRepublish()}
      />
    </section>
  );
}
