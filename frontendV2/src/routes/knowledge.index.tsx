import { useQueryClient } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import {
  CheckCircle2,
  FolderPlus,
  ListChecks,
  Loader2,
  RefreshCw,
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
import { ocrReviewKeys } from "@/api/ocr/queries";
import { cancelTextReview, rerunTextReview } from "@/api/ocr/requests";
import {
  operationsKeys,
  useOperationsJobsQuery,
} from "@/api/operations/queries";
import { ConfirmDialog } from "@/components/admin/confirm-dialog";
import { DataTableBulkActions } from "@/components/admin/data-table-bulk-actions";
import { DebouncedSearchInput } from "@/components/admin/debounced-search-input";
import { DetailBackNav } from "@/components/admin/detail-back-nav";
import { PageHeader } from "@/components/admin/page-header";
import { BulkApprovalDialog } from "@/components/knowledge/bulk-approval-dialog";
import { FolderDeleteDialog } from "@/components/knowledge/folder-delete-dialog";
import { FolderFormDialog } from "@/components/knowledge/folder-form-dialog";
import { FolderMoveDialog } from "@/components/knowledge/folder-move-dialog";
import { KnowledgeCollectionsView } from "@/components/knowledge/knowledge-collections-view";
import type { DragPayload } from "@/components/knowledge/knowledge-index-helpers";
import {
  KnowledgeFoldersSection,
  KnowledgeSourcesSection,
} from "@/components/knowledge/knowledge-sources-section";
import { LifecycleDeleteDialog } from "@/components/knowledge/lifecycle-delete-dialog";
import { SourceMoveDialog } from "@/components/knowledge/source-move-dialog";
import { SourceRenameDialog } from "@/components/knowledge/source-rename-dialog";
import { SourceUploadDialog } from "@/components/knowledge/source-upload-dialog";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  type ViewMode,
  ViewModeToggle,
} from "@/components/ui/view-mode-toggle";
import {
  matchesSourceFilters,
  type SourceSpellingFilter,
  type SourceStatusFilter,
} from "@/lib/knowledge-status";
import { useUiStore } from "@/lib/ui-store";
import { cn } from "@/lib/utils";

export type { DragPayload };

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
        `Đã bắt đầu phát hành lại kho "${republishingCollection.name}". Tiến độ sẽ hiển thị trực tiếp ngay trên trang này.`,
      );
      setRepublishingCollection(null);
      void queryClient.invalidateQueries({
        queryKey: knowledgeKeys.collections(activeWorkspaceId),
      });
      void queryClient.invalidateQueries({
        queryKey: operationsKeys.all,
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

  const activeIndexParams = useMemo(
    () =>
      selectedCollectionId
        ? {
            kind: "index",
            status: "active",
            collection_id: selectedCollectionId,
            limit: 1,
          }
        : undefined,
    [selectedCollectionId],
  );
  const { data: activeIndexData } = useOperationsJobsQuery(
    activeWorkspaceId,
    activeIndexParams,
    { enabled: Boolean(activeWorkspaceId && selectedCollectionId) },
  );
  const activeIndexJob = activeIndexData?.items?.[0] ?? null;
  const activeIndexPct = useMemo(() => {
    if (!activeIndexJob?.progress_total || activeIndexJob.progress_total <= 0) {
      return null;
    }
    const done = activeIndexJob.progress_done ?? 0;
    return Math.max(
      0,
      Math.min(100, Math.round((done / activeIndexJob.progress_total) * 100)),
    );
  }, [activeIndexJob]);

  const prevActiveIndexRef = useRef<{
    collectionId: string | null;
    jobId: string | null;
  }>({ collectionId: null, jobId: null });

  useEffect(() => {
    const prev = prevActiveIndexRef.current;
    const currentJobId = activeIndexJob?.id ?? null;
    if (
      prev.collectionId === selectedCollectionId &&
      prev.jobId &&
      !currentJobId &&
      activeWorkspaceId
    ) {
      void queryClient.invalidateQueries({
        queryKey: knowledgeKeys.collections(activeWorkspaceId),
      });
      void queryClient.invalidateQueries({
        queryKey: knowledgeKeys.all,
      });
      toast.success("Đã hoàn tất phát hành lại kho tri thức.");
    }
    prevActiveIndexRef.current = {
      collectionId: selectedCollectionId ?? null,
      jobId: currentJobId,
    };
  }, [
    activeIndexJob?.id,
    selectedCollectionId,
    activeWorkspaceId,
    queryClient,
  ]);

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
      <KnowledgeCollectionsView
        activeWorkspaceId={activeWorkspaceId || ""}
        collections={collections}
        deletingCollections={deletingCollections}
        isCollectionsLoading={isCollectionsLoading}
        isCollectionsError={isCollectionsError}
        collectionsError={collectionsError}
        totalCollections={totalCollections}
        collectionsPageNo={collectionsPageNo}
        collectionsPageSize={collectionsPageSize}
        createCollectionOpen={createCollectionOpen}
        editingCollection={editingCollection}
        deletingCollection={deletingCollection}
        republishingCollection={republishingCollection}
        isRepublishing={isRepublishing}
        onRefetchCollections={() => void refetchCollections()}
        onSelectCollection={handleSelectCollection}
        onChangePage={setCollectionsPageNo}
        onChangePageSize={(nextSize) => {
          setCollectionsPageSize(nextSize);
          setCollectionsPageNo(1);
        }}
        onOpenCreateCollection={() => setCreateCollectionOpen(true)}
        onCloseCollectionForm={() => {
          setCreateCollectionOpen(false);
          setEditingCollection(null);
        }}
        onEditCollection={setEditingCollection}
        onDeleteCollection={setDeletingCollection}
        onCloseDeleteCollection={() => setDeletingCollection(null)}
        onStartRepublishCollection={setRepublishingCollection}
        onCloseRepublishCollection={() => setRepublishingCollection(null)}
        onConfirmRepublish={() => void handleConfirmRepublish()}
      />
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
                disabled={
                  totalSources === 0 ||
                  isRepublishing ||
                  Boolean(activeIndexJob)
                }
                onClick={() =>
                  setRepublishingCollection({
                    id: currentCollection.id,
                    name: currentCollection.name,
                  })
                }
                className="gap-1.5 whitespace-nowrap"
              >
                <RefreshCw
                  className={activeIndexJob ? "size-4 animate-spin" : "size-4"}
                />
                <span>
                  {activeIndexJob
                    ? activeIndexPct !== null
                      ? `Đang phát hành (${activeIndexPct}%)`
                      : "Đang phát hành..."
                    : "Phát hành lại"}
                </span>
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

      {activeIndexJob && (
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2.5 pb-3 border-b border-border/60">
          <div className="flex items-center gap-2.5 min-w-0">
            <Loader2 className="size-4 shrink-0 animate-spin text-primary" />
            <span className="text-sm font-medium text-foreground whitespace-nowrap">
              {activeIndexJob.status === "queued"
                ? "Đang chờ phát hành lại kho tri thức"
                : "Đang phát hành lại kho tri thức"}
            </span>
            <span className="text-xs text-muted-foreground tabular-nums truncate">
              {activeIndexJob.progress_total &&
              activeIndexJob.progress_total > 0
                ? `${(activeIndexJob.progress_done ?? 0).toLocaleString("vi-VN")} / ${activeIndexJob.progress_total.toLocaleString("vi-VN")} đoạn (${activeIndexPct ?? 0}%)`
                : "Đang chuẩn bị dữ liệu..."}
            </span>
          </div>
          <div className="flex items-center gap-3 shrink-0">
            <div className="h-1.5 w-36 sm:w-44 rounded-full bg-muted overflow-hidden">
              <div
                className="h-full rounded-full bg-primary transition-[width] duration-300"
                style={{
                  width: `${activeIndexPct !== null ? Math.max(activeIndexPct, activeIndexJob.status === "running" ? 4 : 0) : 12}%`,
                }}
              />
            </div>
            <Link
              to="/operations"
              className="text-xs font-medium text-primary hover:underline whitespace-nowrap"
            >
              Xem nhật ký
            </Link>
          </div>
        </div>
      )}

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

      {/* 3. Folders Section & Pending Deletions */}
      <KnowledgeFoldersSection
        currentLevelFolders={currentLevelFolders}
        selectedFolderId={selectedFolderId}
        dragPayload={dragPayload}
        dragOverFolderId={dragOverFolderId}
        isRootDropHovered={isRootDropHovered}
        folderTotalSourceCounts={folderTotalSourceCounts}
        pendingSourceDeletions={pendingSourceDeletions}
        onSelectFolder={handleSelectFolder}
        onFolderDragStart={handleFolderDragStart}
        onDragEnd={handleDragEnd}
        onFolderDragOver={handleFolderDragOver}
        onFolderDragLeave={handleFolderDragLeave}
        onFolderDrop={(e, folder) => void handleFolderDrop(e, folder)}
        onRootDropHoverChange={setIsRootDropHovered}
        onDropOnRoot={(e) => void handleDropOnRoot(e)}
        onEditFolder={setEditingFolder}
        onMoveFolder={setMovingFolder}
        onDeleteFolder={setDeletingFolder}
      />

      {/* 4. Sources Section (Bảng hoặc Lưới tài liệu thật) */}
      <KnowledgeSourcesSection
        selectedCollectionId={selectedCollectionId}
        selectedFolderId={selectedFolderId}
        viewMode={viewMode}
        totalSources={totalSources}
        currentPage={currentPage}
        pageSize={pageSize}
        filteredSources={filteredSources}
        selected={selected}
        pageChecked={pageChecked}
        selectedOnPage={selectedOnPage}
        isSourcesLoading={isSourcesLoading}
        isSourcesError={isSourcesError}
        sourcesError={sourcesError}
        hasActiveFilters={hasActiveFilters}
        searchTerm={searchTerm}
        dragPayload={dragPayload}
        pendingSpellingSourceId={pendingSpellingSourceId}
        onSelectFolder={handleSelectFolder}
        onSelectItems={selectItems}
        onRefetchSources={() => void refetchSources()}
        onClearFilters={() => {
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
        onOpenUpload={() => {
          setDroppedFiles([]);
          setUploadDialogOpen(true);
        }}
        onOpenSource={(sourceId) =>
          void navigate({
            to: "/knowledge/$sourceId",
            params: { sourceId },
            search: { collectionId: selectedCollectionId },
          })
        }
        onDocDragStart={handleDocDragStart}
        onDragEnd={handleDragEnd}
        onRenameSource={setRenamingSource}
        onMoveSource={setMovingSource}
        onStopSpelling={(doc) => void handleStopDocSpelling(doc)}
        onRestartSpelling={(doc, retryOnly) =>
          void handleRestartDocSpelling(doc, retryOnly)
        }
        onDeleteSource={setDeletingSource}
        onPageChange={handlePageChange}
        onPageSizeChange={handlePageSizeChange}
      />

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
