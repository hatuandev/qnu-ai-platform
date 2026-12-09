import { useQueryClient } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import {
  AlertTriangle,
  Columns2,
  Download,
  Eye,
  FileJson,
  FileText,
  FolderArchive,
  Loader2,
  MoreVertical,
  Pencil,
  Plus,
  RefreshCw,
  Save,
  ShieldCheck,
  Sparkles,
  StopCircle,
  Table as TableIcon,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { type ChangeEvent, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { z } from "zod";
import {
  useCommitEditsMutation,
  useCompilationArtifactQuery,
  useCompilationDraftQuery,
  useCreateEditPreviewMutation,
  useEditContextQuery,
} from "@/api/compilation/queries";
import type { DraftContent } from "@/api/compilation/types";
import {
  getRevisionContentBlob,
  knowledgeKeys,
  useCollectionsQuery,
  useRevisionsQuery,
  useSourceQuery,
  useSourceSummaryQuery,
} from "@/api/knowledge";
import {
  ocrReviewKeys,
  useImportOcrBundleMutation,
  useSaveTextReviewMutation,
  useTextReviewQuery,
} from "@/api/ocr/queries";
import { downloadOcrBundle, type TextChange } from "@/api/ocr/requests";
import {
  useCancelPreparationIntentMutation,
  useCreatePreparationIntentMutation,
  usePreparationIntentQuery,
} from "@/api/preparation/queries";
import { DetailBackNav } from "@/components/admin/detail-back-nav";
import { EmptyState } from "@/components/admin/empty-state";
import { CitationBadge } from "@/components/knowledge/citation-badge";
import { DocxViewer } from "@/components/knowledge/docx-viewer";
import { JsonStructureDialog } from "@/components/knowledge/json-structure-dialog";
import { MarkdownView } from "@/components/knowledge/markdown-view";
import { PublicationDialog } from "@/components/knowledge/publication-dialog";
import { SourceRenameDialog } from "@/components/knowledge/source-rename-dialog";
import { SourceTextEditor } from "@/components/knowledge/source-text-editor";
import { SpellingStatusStrip } from "@/components/knowledge/spelling-status-strip";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Separator } from "@/components/ui/separator";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { useBackgroundTasksStore } from "@/lib/background-tasks-store";
import {
  buildCitationMap,
  canFetchCompilationRun,
  createUniqueKeyTracker,
  displayDocumentTitle,
  findViewedDerivation,
  resolveStudioAction,
} from "@/lib/knowledge-studio-helpers";
import { spellingScope } from "@/lib/spelling-review";
import { useUiStore } from "@/lib/ui-store";
import { cn } from "@/lib/utils";

const CJK_RUN_SPLIT_RE =
  /([\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+|\ufffd+)/g;
const CJK_CHAR_RE = /[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/;
const ISOLATED_FOREIGN_SYMBOL_RE = /^[\u0370-\u03ff\u0400-\u04ff\ufffd]{1,3}$/;
const LATIN_CHAR_RE = /[A-Za-zÀ-ỹà-ỹđĐ]/g;

function hasForeignNoise(text: string): boolean {
  const trimmed = text.trim();
  return (
    CJK_CHAR_RE.test(text) ||
    text.includes("\ufffd") ||
    ISOLATED_FOREIGN_SYMBOL_RE.test(trimmed)
  );
}

function renderHighlightedCjkText(text: string, highlight: boolean) {
  if (!highlight || !hasForeignNoise(text)) return text;
  if (ISOLATED_FOREIGN_SYMBOL_RE.test(text.trim())) {
    return (
      <mark className="rounded-xs bg-amber-500/20 px-0.5 text-amber-950 dark:text-amber-100 ring-1 ring-amber-500/40">
        {text}
      </mark>
    );
  }
  const nextKey = createUniqueKeyTracker();
  const parts = text.split(CJK_RUN_SPLIT_RE);
  return parts.map((part) =>
    CJK_CHAR_RE.test(part) || part.includes("\ufffd") ? (
      <mark
        key={nextKey(part)}
        className="rounded-xs bg-amber-500/20 px-0.5 text-amber-950 dark:text-amber-100 ring-1 ring-amber-500/40"
      >
        {part}
      </mark>
    ) : (
      part
    ),
  );
}

const sourceStudioSearchSchema = z.object({
  collectionId: z.string().optional(),
});

export const Route = createFileRoute("/knowledge/$sourceId")({
  validateSearch: (search) => sourceStudioSearchSchema.parse(search),
  component: SourceStudioPage,
});

type EditableParagraph = {
  id: string;
  text: string;
  citations: string[];
};

type EditableSection = {
  id: string;
  heading: string;
  paragraphs: EditableParagraph[];
};

type EditableDraft = {
  title: string;
  sections: EditableSection[];
  unknowns: string[];
};

function SourceStudioPage() {
  const { sourceId } = Route.useParams();
  const searchParams = Route.useSearch();
  const queryClient = useQueryClient();

  const activeWorkspaceId = useUiStore((s) => s.activeWorkspaceId);
  const registerBackgroundTask = useBackgroundTasksStore(
    (s) => s.registerPreparationTask,
  );

  // 1. Resolve collectionId
  const { data: collectionsPage } = useCollectionsQuery(activeWorkspaceId);
  const resolvedCollectionId = useMemo(() => {
    if (searchParams.collectionId) return searchParams.collectionId;
    return collectionsPage?.items?.[0]?.id || "";
  }, [searchParams.collectionId, collectionsPage]);

  // 2. Load Source & Summary
  const {
    data: source,
    isLoading: isSourceLoading,
    isError: isSourceError,
    error: sourceError,
    refetch: refetchSource,
  } = useSourceQuery(activeWorkspaceId, resolvedCollectionId, sourceId);

  const {
    data: summary,
    isLoading: isSummaryLoading,
    refetch: refetchSummary,
  } = useSourceSummaryQuery(activeWorkspaceId, resolvedCollectionId, sourceId);

  const { data: revisions } = useRevisionsQuery(
    activeWorkspaceId,
    resolvedCollectionId,
    sourceId,
  );

  // 3. Monitor active preparation intent
  const activeIntentId = summary?.preparation?.intent_id;
  const { data: intentData } = usePreparationIntentQuery(
    activeWorkspaceId,
    resolvedCollectionId,
    activeIntentId,
    { enabled: Boolean(activeIntentId) },
  );

  const createIntentMutation = useCreatePreparationIntentMutation(
    activeWorkspaceId,
    resolvedCollectionId,
  );
  const cancelIntentMutation = useCancelPreparationIntentMutation(
    activeWorkspaceId,
    resolvedCollectionId,
  );

  const isPreparing =
    intentData?.status === "queued" ||
    intentData?.status === "waiting_ocr" ||
    intentData?.status === "compiling" ||
    summary?.preparation?.status === "queued" ||
    summary?.preparation?.status === "waiting_ocr" ||
    summary?.preparation?.status === "compiling";

  // 4. Resolve active Compilation Run ID
  const [activeRunIdOverride, setActiveRunIdOverride] = useState<string | null>(
    null,
  );
  const compilationRunId = useMemo(() => {
    if (activeRunIdOverride) return activeRunIdOverride;
    if (intentData?.compilation_run_id) return intentData.compilation_run_id;
    if (summary?.derivations && summary.derivations.length > 0) {
      return summary.derivations[0].compilation_run_id;
    }
    return null;
  }, [activeRunIdOverride, intentData, summary]);

  const currentDerivation = useMemo(() => {
    return findViewedDerivation(summary?.derivations, compilationRunId);
  }, [summary?.derivations, compilationRunId]);

  const canLoadCompilationRun = canFetchCompilationRun({
    compilationRunId,
    activeRunIdOverride,
    isPreparing,
    hasActiveIntent: Boolean(activeIntentId),
    intentLoaded: intentData !== undefined,
    intentCompilationRunId: intentData?.compilation_run_id,
    currentDerivationStatus: currentDerivation?.compilation_status,
  });

  // 5. Load Compilation Draft & Markdown
  const {
    data: draftData,
    isLoading: isDraftLoading,
    refetch: refetchDraft,
  } = useCompilationDraftQuery(
    activeWorkspaceId,
    resolvedCollectionId,
    compilationRunId,
    canLoadCompilationRun,
  );

  // Sync summary, draft and spelling badges as soon as a polled intent finishes
  const lastSettledIntentRef = useRef<string | null>(null);
  useEffect(() => {
    const status = intentData?.status;
    if (
      !intentData?.id ||
      (status !== "ready" && status !== "failed" && status !== "cancelled")
    ) {
      return;
    }
    const key = `${intentData.id}:${status}`;
    if (lastSettledIntentRef.current === key) return;
    lastSettledIntentRef.current = key;
    if (summary?.preparation?.status !== status) {
      void refetchSummary();
      void refetchDraft();
      void queryClient.invalidateQueries({ queryKey: ocrReviewKeys.all });
    }
  }, [
    intentData?.id,
    intentData?.status,
    summary?.preparation?.status,
    refetchSummary,
    refetchDraft,
    queryClient,
  ]);

  // 6. Edit Context & Mutations
  const { data: editContext, refetch: refetchEditContext } =
    useEditContextQuery(
      activeWorkspaceId,
      resolvedCollectionId,
      compilationRunId,
      canLoadCompilationRun && Boolean(draftData),
    );

  const createEditPreviewMutation = useCreateEditPreviewMutation(
    activeWorkspaceId,
    resolvedCollectionId,
  );
  const commitEditsMutation = useCommitEditsMutation(
    activeWorkspaceId,
    resolvedCollectionId,
  );

  // UI View States
  const [isEditing, setIsEditing] = useState(false);
  const [editableDraft, setEditableDraft] = useState<EditableDraft | null>(
    null,
  );
  const [editReason, setEditReason] = useState("");
  const [isSavingEdit, setIsSavingEdit] = useState(false);

  const [activeTab, setActiveTab] = useState<
    "content" | "markdown" | "details"
  >("content");
  const [splitMode, setSplitMode] = useState<
    "split" | "editor-only" | "preview-only"
  >("split");
  const [mobileTab, setMobileTab] = useState<"original" | "prepared">(
    "prepared",
  );
  const [publicationOpen, setPublicationOpen] = useState(false);
  const [renameDialogOpen, setRenameDialogOpen] = useState(false);
  const [jsonDialogOpen, setJsonDialogOpen] = useState(false);
  const markdown = useCompilationArtifactQuery(
    "markdown",
    activeWorkspaceId,
    resolvedCollectionId,
    compilationRunId,
    activeTab === "markdown" && Boolean(draftData),
  );
  const json = useCompilationArtifactQuery(
    "json",
    activeWorkspaceId,
    resolvedCollectionId,
    compilationRunId,
    jsonDialogOpen && Boolean(draftData),
  );
  const exportName = (source?.file_name || "document").replace(/\.[^.]+$/, "");

  // Original Document Blob URL & loading
  const [docBlob, setDocBlob] = useState<Blob | null>(null);
  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const [blobLoading, setBlobLoading] = useState(false);
  const [blobError, setBlobError] = useState<string | null>(null);
  const [previewPage, setPreviewPage] = useState<number | null>(null);
  const [previewJumpNonce, setPreviewJumpNonce] = useState(0);
  const [contentPageFilter, setContentPageFilter] = useState<number | null>(
    null,
  );
  const [pageJumpInput, setPageJumpInput] = useState("");

  // Safe revision ID resolution
  const activeRevisionId = useMemo(() => {
    if (summary?.revision?.id) return summary.revision.id;
    if (revisions && revisions.length > 0) return revisions[0].id;
    return null;
  }, [summary?.revision?.id, revisions]);

  useEffect(() => {
    let active = true;
    let currentUrl: string | null = null;

    if (
      activeWorkspaceId &&
      resolvedCollectionId &&
      sourceId &&
      activeRevisionId
    ) {
      setBlobLoading(true);
      setBlobError(null);

      getRevisionContentBlob(
        activeWorkspaceId,
        resolvedCollectionId,
        sourceId,
        activeRevisionId,
      )
        .then((res) => {
          if (!active) return;
          currentUrl = URL.createObjectURL(res.blob);
          setDocBlob(res.blob);
          setBlobUrl(currentUrl);
          setBlobLoading(false);
        })
        .catch((err) => {
          if (active) {
            setBlobLoading(false);
            setBlobError(
              err instanceof Error ? err.message : "Không thể tải tệp gốc.",
            );
          }
        });
    }

    return () => {
      active = false;
      if (currentUrl) {
        URL.revokeObjectURL(currentUrl);
      }
    };
  }, [activeWorkspaceId, resolvedCollectionId, sourceId, activeRevisionId]);

  const isDocx = Boolean(source?.file_name.toLowerCase().endsWith(".docx"));
  const isPdf = Boolean(source?.file_name.toLowerCase().endsWith(".pdf"));

  const hasDraft = Boolean(draftData && draftData.sections?.length > 0);
  const reviewScope = spellingScope(
    summary,
    currentDerivation?.ocr_run_id ?? intentData?.ocr_run_id,
  );

  // Single-source documents edit directly on Layer 1 (ocr_text_versions) so
  // manual edits and Spelling Review always share the exact same source of truth.
  const canUseUnifiedTextEditor = Boolean(
    reviewScope && (!editContext?.sources || editContext.sources.length <= 1),
  );
  const {
    data: textReviewDoc,
    isLoading: isTextReviewLoading,
    isError: isTextReviewError,
    refetch: refetchTextReview,
  } = useTextReviewQuery(
    activeWorkspaceId,
    resolvedCollectionId,
    sourceId,
    isEditing && canUseUnifiedTextEditor ? reviewScope?.revisionId : null,
    isEditing && canUseUnifiedTextEditor ? reviewScope?.runId : null,
  );
  const saveTextReviewMutation = useSaveTextReviewMutation(
    activeWorkspaceId,
    resolvedCollectionId,
    sourceId,
    reviewScope?.revisionId,
    reviewScope?.runId,
  );
  const importBundleMutation = useImportOcrBundleMutation(
    activeWorkspaceId,
    resolvedCollectionId,
    sourceId,
    activeRevisionId,
  );
  const bundleInputRef = useRef<HTMLInputElement | null>(null);
  const [isExportingBundle, setIsExportingBundle] = useState(false);

  const handleExportBundle = async () => {
    if (
      !activeWorkspaceId ||
      !resolvedCollectionId ||
      !reviewScope ||
      isExportingBundle
    ) {
      return;
    }
    try {
      setIsExportingBundle(true);
      const { blob } = await downloadOcrBundle(
        activeWorkspaceId,
        resolvedCollectionId,
        sourceId,
        reviewScope.revisionId,
        reviewScope.runId,
      );
      const url = URL.createObjectURL(blob);
      const baseName = (source?.file_name || source?.title || "document")
        .replace(/\.[^.]+$/, "")
        .trim();
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${baseName || "document"}-ocr-bundle.zip`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast.success("Đã tải gói OCR (.zip) kèm bản đã soát chính tả (nếu có).");
    } catch (err) {
      toast.error(
        err instanceof Error ? err.message : "Không tải được gói OCR.",
      );
    } finally {
      setIsExportingBundle(false);
    }
  };

  const latestUsableOcrRun = useMemo(() => {
    const runs = summary?.processing_runs ?? [];
    return (
      runs.find(
        (run) =>
          run.revision_id === activeRevisionId &&
          (run.status === "completed" ||
            run.status === "completed_with_warnings"),
      ) ?? null
    );
  }, [summary?.processing_runs, activeRevisionId]);

  const hasUncompiledOcrUpdate = useMemo(() => {
    if (isPreparing || !latestUsableOcrRun || !currentDerivation) return false;
    if (latestUsableOcrRun.id !== currentDerivation.ocr_run_id) {
      return latestUsableOcrRun.generation > currentDerivation.ocr_generation;
    }
    const latestVer = latestUsableOcrRun.latest_text_version?.version ?? 0;
    const compiledVer = currentDerivation.text_version?.version ?? 0;
    return latestVer > compiledVer;
  }, [isPreparing, latestUsableOcrRun, currentDerivation]);

  const handleImportBundleFile = async (
    event: ChangeEvent<HTMLInputElement>,
  ) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (isPreparing) {
      toast.error(
        "Hệ thống đang chuẩn bị nội dung; vui lòng chờ hoàn tất hoặc dừng trước khi nhập gói OCR.",
      );
      return;
    }
    try {
      const res = await importBundleMutation.mutateAsync({
        file,
        idempotencyKey: `bundle-import:${crypto.randomUUID()}`,
      });
      const parts = [`${res.run.pages_done} trang`];
      if (res.images_imported > 0) parts.push(`${res.images_imported} ảnh`);
      if (res.imported_reviewed_text) parts.push("kèm bản sửa chính tả");
      if (res.spelling_reviewed) parts.push("đã duyệt chính tả");

      if (activeRevisionId) {
        try {
          const prepRes = await createIntentMutation.mutateAsync({
            sourceId,
            input: {
              mode: "auto",
              revision_id: activeRevisionId,
              ocr_run_id: res.run.id,
              ...(res.text_version > 0
                ? { text_version: res.text_version }
                : {}),
            },
            idempotencyKey: `prep_bundle_${res.run.id}_${Date.now()}`,
          });
          setActiveRunIdOverride(null);
          registerBackgroundTask({
            id: prepRes.intent.id,
            workspaceId: activeWorkspaceId || "",
            collectionId: resolvedCollectionId,
            sourceId,
            sourceTitle: source?.title || "Tài liệu",
            fileName: source?.file_name || "Tệp",
          });
          void refetchSummary();
          toast.success(
            `Đã nhập gói OCR (${parts.join(", ")}). Đang tự động biên dịch nội dung mới (bỏ qua OCR)...`,
          );
          return;
        } catch (prepErr) {
          void refetchSummary();
          const detail =
            prepErr instanceof Error ? prepErr.message : "lỗi không xác định";
          toast.warning(
            `Đã lưu gói OCR (${parts.join(", ")}), nhưng chưa khởi chạy biên dịch tự động (${detail}). Hãy bấm "Biên dịch bản mới" để áp dụng.`,
          );
          return;
        }
      }
      toast.success(
        `Đã nhập gói OCR thành công (${parts.join(", ")}). Bạn có thể bấm Chuẩn bị nội dung để lập chỉ mục ngay.`,
      );
    } catch (err) {
      toast.error(
        err instanceof Error ? err.message : "Không nhập được gói OCR.",
      );
    }
  };

  // Resolve Studio action state and user-friendly status badge
  const actionState = useMemo(() => {
    return resolveStudioAction({
      source,
      summary,
      intentSummary:
        summary?.preparation ||
        (intentData
          ? {
              intent_id: intentData.id,
              status: intentData.status,
              step: intentData.step || "",
              error_code: intentData.error_code,
            }
          : null),
      hasDraft,
      isEditing,
      currentDerivation,
    });
  }, [source, summary, intentData, hasDraft, isEditing, currentDerivation]);

  // Sequential citation mapping for clean [1], [2] badges
  const citationIndexMap = useMemo(() => {
    return buildCitationMap(draftData);
  }, [draftData]);

  // Pre-compute deterministic collision-free React keys when draft headings,
  // fallback messages, table rows, or cells repeat verbatim.
  const renderedDraft = useMemo(() => {
    if (!draftData) return null;
    const nextUnknownKey = createUniqueKeyTracker();
    const nextSectionKey = createUniqueKeyTracker();
    const nextParaKey = createUniqueKeyTracker();
    const nextTableKey = createUniqueKeyTracker();
    const pageSet = new Set<number>();
    let totalLatin = 0;
    let totalCjk = 0;
    const cjkPagesMap = new Map<number | null, number>();

    const countScripts = (txt: string) => {
      const latinMatches = txt.match(LATIN_CHAR_RE);
      if (latinMatches) totalLatin += latinMatches.length;
      if (CJK_CHAR_RE.test(txt)) {
        for (const ch of txt) {
          if (CJK_CHAR_RE.test(ch)) totalCjk += 1;
        }
        return true;
      }
      return hasForeignNoise(txt);
    };

    const resolveCitationsPage = (cits: string[]): number | null => {
      for (const c of cits) {
        const p = citationIndexMap.get(c)?.page;
        if (typeof p === "number" && p > 0) return p;
      }
      return null;
    };

    const sections = (draftData.sections ?? []).map((section) => {
      const sectionKey = nextSectionKey(section.heading || "section");
      return {
        key: sectionKey,
        heading: section.heading,
        paragraphs: (section.paragraphs ?? []).map((para) => {
          const uniqueCitations = Array.from(new Set(para.citations || []));
          const page = resolveCitationsPage(uniqueCitations);
          if (page !== null) pageSet.add(page);
          const hasCjk = countScripts(para.text);
          if (hasCjk) {
            cjkPagesMap.set(page, (cjkPagesMap.get(page) ?? 0) + 1);
          }
          return {
            key: nextParaKey(
              `${sectionKey}:${para.citations?.[0] ?? ""}:${para.text.slice(0, 64)}`,
            ),
            text: para.text,
            uniqueCitations,
            page,
            hasCjk,
          };
        }),
      };
    });

    const sourceTables = (draftData.source_tables ?? []).map((tbl) => {
      const tableKey = nextTableKey(tbl.citation || "table");
      const nextRowKey = createUniqueKeyTracker();
      const page = citationIndexMap.get(tbl.citation)?.page ?? null;
      if (page !== null) pageSet.add(page);
      let tableHasCjk = false;
      const rows = (tbl.table?.rows ?? []).map((row) => {
        const rowKey = nextRowKey(
          `${tableKey}:${row.map((cell) => cell.text).join("|")}`,
        );
        const nextCellKey = createUniqueKeyTracker();
        return {
          key: rowKey,
          cells: row.map((cell) => {
            const cellHasCjk = countScripts(cell.text);
            if (cellHasCjk) tableHasCjk = true;
            return {
              ...cell,
              hasCjk: cellHasCjk,
              key: nextCellKey(
                `${rowKey}:${cell.text}:${cell.row_span}:${cell.col_span}`,
              ),
            };
          }),
        };
      });
      if (tableHasCjk) {
        cjkPagesMap.set(page, (cjkPagesMap.get(page) ?? 0) + 1);
      }
      return {
        key: tableKey,
        citation: tbl.citation,
        page,
        hasCjk: tableHasCjk,
        rows,
      };
    });

    const isForeignCjkDoc =
      cjkPagesMap.size > 0 &&
      totalLatin >= 20 &&
      (totalCjk === 0 || totalCjk / (totalLatin + totalCjk) < 0.08);
    const foreignCjkPages = isForeignCjkDoc
      ? Array.from(cjkPagesMap.entries())
          .map(([page, count]) => ({ page, count }))
          .sort((a, b) => (a.page ?? 999999) - (b.page ?? 999999))
      : [];
    const foreignCjkCount = foreignCjkPages.reduce(
      (sum, item) => sum + item.count,
      0,
    );

    return {
      unknowns: (draftData.unknowns ?? []).map((text) => ({
        key: nextUnknownKey(text),
        text,
      })),
      sections,
      sourceTables,
      pages: Array.from(pageSet).sort((a, b) => a - b),
      isForeignCjkDoc,
      foreignCjkPages,
      foreignCjkCount,
    };
  }, [draftData, citationIndexMap]);

  const jumpToContentPage = (targetPage: number) => {
    setPreviewPage(targetPage);
    setPreviewJumpNonce((n) => n + 1);
    if (contentPageFilter !== null) {
      setContentPageFilter(targetPage);
      return;
    }
    requestAnimationFrame(() => {
      const anchor = document.getElementById(`content-page-${targetPage}`);
      anchor?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  };

  // Handler: Trigger preparation (optional force refresh OR pinned to an imported OCR run)
  const startPreparation = async (options?: {
    force?: boolean;
    ocrRunId?: string;
    textVersion?: number;
  }) => {
    const force = Boolean(options?.force);
    const pinnedRunId = options?.ocrRunId;
    const pinnedTextVersion = options?.textVersion ?? 0;
    if (!activeRevisionId) {
      toast.error("Không tìm thấy thông tin phiên bản tệp để chuẩn bị.");
      return;
    }
    try {
      const idempotencyKey = `${force ? "refresh" : pinnedRunId ? "compile_ocr" : "prep"}_${Date.now()}_${Math.random().toString(36).substring(2, 7)}`;
      const res = await createIntentMutation.mutateAsync({
        sourceId,
        input: {
          mode: "auto",
          revision_id: activeRevisionId,
          ...(force
            ? { force: true }
            : pinnedRunId
              ? {
                  ocr_run_id: pinnedRunId,
                  ...(pinnedTextVersion > 0
                    ? { text_version: pinnedTextVersion }
                    : {}),
                }
              : reviewScope?.revisionId === activeRevisionId &&
                  reviewScope.textVersion > 0
                ? {
                    ocr_run_id: reviewScope.runId,
                    text_version: reviewScope.textVersion,
                  }
                : {}),
        },
        idempotencyKey,
      });

      if (force || pinnedRunId) {
        setActiveRunIdOverride(null);
      }

      registerBackgroundTask({
        id: res.intent.id,
        workspaceId: activeWorkspaceId || "",
        collectionId: resolvedCollectionId,
        sourceId,
        sourceTitle: source?.title || "Tài liệu",
        fileName: source?.file_name || "Tệp",
      });

      toast.success(
        force
          ? "Đang làm mới văn bản từ tệp gốc! Khi xong bạn có thể xem và duyệt lại."
          : pinnedRunId
            ? "Đang biên dịch nội dung từ bản OCR mới nhất (bỏ qua OCR)..."
            : "Đã khởi tạo chuẩn bị nội dung! Hệ thống đang xử lý tự động trong nền.",
      );
      void refetchSummary();
    } catch (err: unknown) {
      const msg =
        err instanceof Error ? err.message : "Không thể khởi tạo chuẩn bị";
      toast.error(msg);
    }
  };

  const handleStartPreparation = () => {
    void startPreparation({ force: false });
  };

  const handleRefreshPreparation = () => {
    void startPreparation({ force: true });
  };

  const handleCompileLatestOcrRun = () => {
    if (!latestUsableOcrRun) return;
    void startPreparation({
      ocrRunId: latestUsableOcrRun.id,
      textVersion: latestUsableOcrRun.latest_text_version?.version ?? 0,
    });
  };

  const handleCancelPreparation = async () => {
    if (!activeIntentId) return;
    try {
      await cancelIntentMutation.mutateAsync(activeIntentId);
      toast.info("Đã gửi yêu cầu dừng chuẩn bị nội dung.");
      void refetchSummary();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Không thể dừng xử lý";
      toast.error(msg);
    }
  };

  // Structured Editor controls
  const handleStartEdit = () => {
    if (canUseUnifiedTextEditor) {
      setIsEditing(true);
      setActiveTab("content");
      return;
    }

    const baseContent = editContext?.content ||
      draftData || {
        title: source?.title || "Bản biên soạn",
        sections: [
          {
            heading: "Nội dung chính",
            paragraphs: [{ text: "", citations: [] }],
          },
        ],
        unknowns: [],
      };

    const formatted: EditableDraft = {
      title: baseContent.title,
      sections: baseContent.sections.map((s, sIdx) => ({
        id: `sec_${sIdx}_${Math.random().toString(36).substring(2, 7)}`,
        heading: s.heading,
        paragraphs: s.paragraphs.map((p, pIdx) => ({
          id: `p_${sIdx}_${pIdx}_${Math.random().toString(36).substring(2, 7)}`,
          text: p.text,
          citations: p.citations || [],
        })),
      })),
      unknowns: baseContent.unknowns || [],
    };

    setEditableDraft(formatted);
    setEditReason("");
    setIsEditing(true);
    setActiveTab("content");
  };

  const handleSaveUnifiedTextEdits = async (changes: TextChange[]) => {
    if (!textReviewDoc || !reviewScope || changes.length === 0) return;
    setIsSavingEdit(true);
    try {
      const savedDoc = await saveTextReviewMutation.mutateAsync({
        body: {
          expected_version: textReviewDoc.version,
          expected_sha256: textReviewDoc.canonical_sha256,
          changes,
          review_check_id: null,
        },
        idempotencyKey: `edit:text:${crypto.randomUUID()}`,
      });

      if (activeWorkspaceId && activeRevisionId && savedDoc.version_id) {
        try {
          const { intent } = await createIntentMutation.mutateAsync({
            sourceId,
            input: {
              revision_id: activeRevisionId,
              ocr_run_id: savedDoc.run_id,
              text_version: savedDoc.version,
              mode: "auto",
            },
            idempotencyKey: `prepare:edit:${savedDoc.version_id}`,
          });
          registerBackgroundTask({
            id: intent.id,
            workspaceId: activeWorkspaceId,
            collectionId: resolvedCollectionId,
            sourceId,
            sourceTitle: source?.title || "Tài liệu",
            fileName: source?.file_name || "Tệp",
          });
          toast.success(
            `Đã lưu phiên bản chữ v${savedDoc.version} và đồng bộ lại bản nháp.`,
          );
        } catch {
          toast.warning(
            `Đã lưu phiên bản chữ v${savedDoc.version}, nhưng chưa tự khởi tạo đóng gói bản nháp; hãy thử bấm Làm mới.`,
          );
        }
      } else {
        toast.success(`Đã lưu phiên bản chữ v${savedDoc.version} thành công!`);
      }

      setActiveRunIdOverride(null);
      setIsEditing(false);
      if (activeWorkspaceId && resolvedCollectionId) {
        void queryClient.invalidateQueries({
          queryKey: knowledgeKeys.sourceSummary(
            activeWorkspaceId,
            resolvedCollectionId,
            sourceId,
          ),
        });
      }
      void refetchSummary();
      void refetchDraft();
    } catch (err: unknown) {
      const msg =
        err instanceof Error ? err.message : "Không thể lưu chỉnh sửa văn bản.";
      toast.error(msg);
    } finally {
      setIsSavingEdit(false);
    }
  };

  const handleSaveEdits = async () => {
    if (!compilationRunId || !editContext || !editableDraft) return;

    if (!editableDraft.title.trim()) {
      toast.error("Tiêu đề tài liệu không được để trống.");
      return;
    }

    setIsSavingEdit(true);
    try {
      const draftContent: DraftContent = {
        title: editableDraft.title,
        sections: editableDraft.sections.map((s) => ({
          heading: s.heading,
          paragraphs: s.paragraphs.map((p) => ({
            text: p.text,
            citations: p.citations,
          })),
        })),
        unknowns: editableDraft.unknowns,
      };

      // Step 1: Create preview
      const preview = await createEditPreviewMutation.mutateAsync({
        runId: compilationRunId,
        data: {
          expected_bundle_sha256: editContext.bundle_sha256,
          reason:
            editReason.trim() || "Chỉnh sửa văn bản và hiệu đính số liệu.",
          content: draftContent,
        },
      });

      // Step 2: Commit edit with idempotency key
      const idempotencyKey = `edit_${Date.now()}_${Math.random().toString(36).substring(2, 7)}`;
      const commitRes = await commitEditsMutation.mutateAsync({
        runId: compilationRunId,
        data: {
          preview_id: preview.preview_id,
          preview_sha256: preview.preview_sha256,
        },
        idempotencyKey,
      });

      // Step 3: Switch to newly created child run
      setActiveRunIdOverride(commitRes.run.id);
      setIsEditing(false);
      setEditableDraft(null);
      toast.success("Đã lưu bản hiệu đính mới thành công!");

      void refetchDraft();
      void refetchEditContext();
      void refetchSummary();
    } catch (err: unknown) {
      const msg =
        err instanceof Error ? err.message : "Không thể lưu chỉnh sửa";
      toast.error(msg);
    } finally {
      setIsSavingEdit(false);
    }
  };

  if (isSourceLoading) {
    return (
      <div className="py-24 flex flex-col items-center justify-center gap-2 text-xs text-muted-foreground">
        <Loader2 className="size-6 animate-spin text-primary" />
        <span>Đang tải thông tin chi tiết tài liệu...</span>
      </div>
    );
  }

  if (isSourceError || !source) {
    return (
      <div className="p-6 max-w-4xl mx-auto">
        <EmptyState
          title="Không tìm thấy tài liệu"
          description={
            sourceError instanceof Error
              ? sourceError.message
              : "Tài liệu không tồn tại hoặc bạn không có quyền truy cập."
          }
          action={{
            label: "Quay lại Kho tri thức",
            onClick: () => {
              window.location.href = `/knowledge?collectionId=${resolvedCollectionId}`;
            },
          }}
        />
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col bg-background overflow-hidden min-h-0">
      {/* 1. Header Toolbar */}
      <header className="flex min-h-14 flex-wrap items-center justify-between border-b border-border/60 bg-card px-3 py-2 gap-x-3 gap-y-2 shrink-0">
        {/* Left: KTX-style Detail Back Nav + Status Badge */}
        <DetailBackNav
          bordered={false}
          className="flex-1 min-w-0"
          backLabel="Kho tri thức"
          to="/knowledge"
          search={{ collectionId: resolvedCollectionId }}
          currentLabel={displayDocumentTitle(source.title)}
          currentTooltip={displayDocumentTitle(source.title)}
          trailing={
            <>
              {source.document_number && (
                <span
                  title={
                    source.document_number_source === "manual"
                      ? `Số hiệu đã xác nhận: ${source.document_number}`
                      : `Số hiệu nhận diện tự động: ${source.document_number}`
                  }
                  className="shrink-0 rounded-md bg-primary/10 px-1.5 py-0.5 text-xs font-medium text-primary"
                >
                  {source.document_number}
                </span>
              )}
              <Badge
                variant={actionState.displayStatus.variant}
                className="text-xs h-4 px-1.5 font-medium shrink-0"
                title={actionState.displayStatus.hint}
              >
                {actionState.displayStatus.label}
              </Badge>

              {actionState.displayStatus.servingNote && (
                <span className="text-xs text-muted-foreground hidden xl:inline truncate">
                  ({actionState.displayStatus.servingNote})
                </span>
              )}
            </>
          }
        />

        {/* Right: Dynamic Primary Action + Outline Edit + Menu ⋯ + Split Switcher */}
        <div className="flex justify-end items-center gap-2 shrink-0">
          {/* STATE: Editing Mode */}
          {actionState.primaryAction === "save_edits" && (
            <div className="flex items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  setIsEditing(false);
                  setEditableDraft(null);
                }}
                disabled={isSavingEdit}
                className="h-8 text-xs"
              >
                {canUseUnifiedTextEditor ? "Đóng chỉnh sửa" : "Hủy"}
              </Button>
              {!canUseUnifiedTextEditor && (
                <Button
                  size="sm"
                  onClick={handleSaveEdits}
                  disabled={isSavingEdit}
                  className="h-8 gap-1.5 text-xs shadow-2xs"
                >
                  {isSavingEdit ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <Save className="size-3.5" />
                  )}
                  <span>Lưu thay đổi</span>
                </Button>
              )}
            </div>
          )}

          {/* STATE: Preparing Active -> Cancel */}
          {actionState.primaryAction === "cancel_prep" && (
            <Button
              variant="outline"
              size="sm"
              onClick={handleCancelPreparation}
              disabled={
                cancelIntentMutation.isPending ||
                summary?.actions?.can_stop !== true
              }
              className="h-8 text-xs text-destructive hover:bg-destructive/10 gap-1.5"
            >
              <StopCircle className="size-3.5" />
              <span>Dừng xử lý</span>
            </Button>
          )}

          {/* STATE: No draft -> Prepare */}
          {!isSummaryLoading && actionState.primaryAction === "prepare" && (
            <Button
              size="sm"
              onClick={handleStartPreparation}
              disabled={
                createIntentMutation.isPending ||
                summary?.capabilities?.can_prepare !== true
              }
              className="h-8 gap-1.5 text-xs shadow-2xs"
            >
              {createIntentMutation.isPending ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Sparkles className="size-3.5" />
              )}
              <span>Chuẩn bị nội dung</span>
            </Button>
          )}

          {/* STATE: Draft ready for Approval */}
          {actionState.primaryAction === "approve" && (
            <>
              {actionState.canEdit && summary?.capabilities?.can_prepare && (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={handleStartEdit}
                  className="h-8 gap-1.5 text-xs hidden sm:inline-flex"
                >
                  <Pencil className="size-3.5" />
                  <span>Chỉnh sửa</span>
                </Button>
              )}
              <Button
                size="sm"
                onClick={() => setPublicationOpen(true)}
                disabled={
                  summary?.capabilities?.can_approve !== true &&
                  summary?.capabilities?.can_register !== true
                }
                className="h-8 gap-1.5 text-xs shadow-2xs"
              >
                <ShieldCheck className="size-3.5" />
                <span>Duyệt</span>
              </Button>
            </>
          )}

          {/* STATE: Approved ready for Publication */}
          {actionState.primaryAction === "publish" && (
            <>
              {actionState.canEdit && summary?.capabilities?.can_prepare && (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={handleStartEdit}
                  className="h-8 gap-1.5 text-xs hidden sm:inline-flex"
                >
                  <Pencil className="size-3.5" />
                  <span>Chỉnh sửa</span>
                </Button>
              )}
              <Button
                size="sm"
                onClick={() => setPublicationOpen(true)}
                disabled={summary?.capabilities?.can_publish !== true}
                className="h-8 gap-1.5 text-xs shadow-2xs"
              >
                <ShieldCheck className="size-3.5" />
                <span>Phát hành</span>
              </Button>
            </>
          )}

          {(actionState.primaryAction === "syncing" ||
            actionState.primaryAction === "served") &&
            actionState.canEdit &&
            summary?.capabilities?.can_prepare && (
              <Button
                variant="outline"
                size="sm"
                onClick={handleStartEdit}
                className="h-8 gap-1.5 text-xs hidden sm:inline-flex"
              >
                <Pencil className="size-3.5" />
                Chỉnh sửa
              </Button>
            )}

          {/* More Actions Menu ⋯ */}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                variant="ghost"
                size="sm"
                className="size-8 p-0 text-muted-foreground hover:text-foreground"
                aria-label="Thao tác phụ"
              >
                <MoreVertical className="size-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-52">
              {actionState.canEdit && summary?.capabilities?.can_prepare && (
                <DropdownMenuItem
                  onClick={handleStartEdit}
                  className="sm:hidden cursor-pointer"
                >
                  <Pencil className="size-4 text-muted-foreground" />
                  <span>Chỉnh sửa nội dung</span>
                </DropdownMenuItem>
              )}

              {reviewScope && (
                <DropdownMenuItem asChild>
                  <Link
                    to="/knowledge/$sourceId/review"
                    params={{ sourceId }}
                    search={{
                      collectionId: resolvedCollectionId,
                      revisionId: reviewScope.revisionId,
                      runId: reviewScope.runId,
                    }}
                    className="flex items-center gap-2 cursor-pointer"
                  >
                    <Sparkles className="size-4 text-amber-500" />
                    <span>Rà soát chính tả</span>
                  </Link>
                </DropdownMenuItem>
              )}

              <DropdownMenuItem
                onClick={() => setRenameDialogOpen(true)}
                className="cursor-pointer"
              >
                <Pencil className="size-4 text-muted-foreground" />
                <span>Sửa tên &amp; số hiệu</span>
              </DropdownMenuItem>

              <DropdownMenuItem
                onClick={() => setJsonDialogOpen(true)}
                disabled={!hasDraft}
                className="cursor-pointer"
              >
                <FileJson className="size-4 text-muted-foreground" />
                <span>Xem cấu trúc JSON</span>
              </DropdownMenuItem>

              {blobUrl && (
                <DropdownMenuItem asChild>
                  <a
                    href={blobUrl}
                    download={source.file_name}
                    className="flex items-center gap-2 cursor-pointer"
                  >
                    <Download className="size-4 text-muted-foreground" />
                    <span>Tải tệp gốc về máy</span>
                  </a>
                </DropdownMenuItem>
              )}

              {(reviewScope || activeRevisionId) && <DropdownMenuSeparator />}

              {reviewScope && (
                <DropdownMenuItem
                  onClick={() => void handleExportBundle()}
                  disabled={isExportingBundle}
                  title="Tải gói .zip gồm kết quả OCR gốc và bản đã soát chính tả"
                  className="cursor-pointer"
                >
                  <FolderArchive className="size-4 text-muted-foreground" />
                  <span>
                    {isExportingBundle ? "Đang xuất gói..." : "Xuất gói OCR"}
                  </span>
                </DropdownMenuItem>
              )}

              {activeRevisionId && (
                <DropdownMenuItem
                  onClick={() => bundleInputRef.current?.click()}
                  disabled={importBundleMutation.isPending}
                  title="Nhập gói .zip OCR đã soát chính tả từ máy khác"
                  className="cursor-pointer"
                >
                  <Upload className="size-4 text-muted-foreground" />
                  <span>
                    {importBundleMutation.isPending
                      ? "Đang nhập gói..."
                      : "Nhập gói OCR"}
                  </span>
                </DropdownMenuItem>
              )}

              {(hasDraft || summary?.serving?.served_revision_no) &&
                !isPreparing && (
                  <>
                    <DropdownMenuSeparator />
                    <DropdownMenuItem
                      onClick={handleRefreshPreparation}
                      disabled={
                        createIntentMutation.isPending ||
                        summary?.capabilities?.can_prepare !== true
                      }
                      className="cursor-pointer"
                    >
                      <RefreshCw className="size-4 text-muted-foreground" />
                      <span>Làm mới văn bản</span>
                    </DropdownMenuItem>
                  </>
                )}
            </DropdownMenuContent>
          </DropdownMenu>

          {/* View Mode Switcher (Desktop only >= lg) */}
          <Separator orientation="vertical" className="hidden lg:block h-5" />
          <div className="hidden lg:flex items-center gap-1 border border-border/70 rounded-md p-0.5 bg-muted/30">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setSplitMode("preview-only")}
              className={cn(
                "size-7 p-0",
                splitMode === "preview-only" &&
                  "bg-background shadow-2xs font-bold",
              )}
              title="Chỉ xem tệp gốc"
              aria-label="Chỉ xem tệp gốc"
            >
              <Eye className="size-3.5" />
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setSplitMode("split")}
              className={cn(
                "size-7 p-0",
                splitMode === "split" && "bg-background shadow-2xs font-bold",
              )}
              title="Xem song song đối chiếu"
              aria-label="Xem song song đối chiếu"
            >
              <Columns2 className="size-3.5" />
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setSplitMode("editor-only")}
              className={cn(
                "size-7 p-0",
                splitMode === "editor-only" &&
                  "bg-background shadow-2xs font-bold",
              )}
              title="Chỉ xem nội dung biên soạn"
              aria-label="Chỉ xem nội dung biên soạn"
            >
              <FileText className="size-3.5" />
            </Button>
          </div>
        </div>
      </header>

      {/* Mobile Tab Switcher (< lg) */}
      <div className="flex lg:hidden items-center justify-center p-2 bg-muted/30 border-b border-border/60 shrink-0">
        <div className="grid grid-cols-2 w-full max-w-xs p-0.5 bg-muted rounded-lg text-xs font-medium">
          <button
            type="button"
            onClick={() => setMobileTab("original")}
            className={cn(
              "py-1 rounded-md transition-all text-center cursor-pointer",
              mobileTab === "original"
                ? "bg-card text-foreground shadow-2xs font-semibold"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            Tệp gốc ({isDocx ? "Word" : isPdf ? "PDF" : "Tệp"})
          </button>
          <button
            type="button"
            onClick={() => setMobileTab("prepared")}
            className={cn(
              "py-1 rounded-md transition-all text-center cursor-pointer",
              mobileTab === "prepared"
                ? "bg-card text-foreground shadow-2xs font-semibold"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            Nội dung đã chuẩn bị
          </button>
        </div>
      </div>

      {/* 2. Main Split Workspace Canvas */}
      <div className="flex-1 min-h-0 flex overflow-hidden">
        {/* Left Pane: Tệp gốc (Original Document Preview) */}
        <div
          className={cn(
            "flex flex-col border-r border-border/70 bg-muted/20 overflow-hidden min-h-0 min-w-0",
            // Desktop visibility based on splitMode
            splitMode === "editor-only" && "lg:hidden",
            splitMode === "preview-only" && "lg:w-full",
            splitMode === "split" && "lg:w-1/2",
            // Mobile visibility (< lg) based on mobileTab
            mobileTab === "original" ? "w-full flex" : "hidden lg:flex",
          )}
        >
          {/* Header bar of Left Column */}
          {!(isDocx && docBlob && !blobLoading && !blobError) && (
            <div className="h-8 border-b border-border/60 px-3 bg-muted/40 flex items-center justify-between text-xs text-muted-foreground shrink-0">
              <span className="font-semibold text-foreground flex items-center gap-1.5">
                <FileText className="size-3.5 text-primary" />
                <span>Tệp gốc</span>
                <Badge
                  variant="outline"
                  className="text-xs font-mono h-4 px-1 py-0 uppercase"
                >
                  {isDocx ? "DOCX" : isPdf ? "PDF" : "FILE"}
                </Badge>
              </span>

              {blobUrl && (
                <a
                  href={blobUrl}
                  download={source.file_name}
                  className="hover:text-primary transition-colors flex items-center gap-1 text-xs"
                  title="Tải tệp gốc về máy"
                >
                  <Download className="size-3" />
                  <span>Tải về</span>
                </a>
              )}
            </div>
          )}

          {/* Left Column Content Viewport */}
          <div className="flex-1 min-h-0 min-w-0 overflow-hidden flex justify-center items-start">
            {blobLoading ? (
              <div className="py-24 flex flex-col items-center justify-center gap-2 text-xs text-muted-foreground">
                <Loader2 className="size-5 animate-spin text-primary" />
                <span>Đang tải dữ liệu tệp gốc...</span>
              </div>
            ) : blobError ? (
              <div className="p-6 rounded-xl border border-destructive/30 bg-destructive/5 text-destructive text-xs max-w-md my-8 text-center space-y-2">
                <p className="font-semibold">Không thể tải nội dung tệp gốc:</p>
                <p className="text-muted-foreground">{blobError}</p>
              </div>
            ) : isPdf && blobUrl ? (
              <iframe
                key={
                  previewPage != null
                    ? `${blobUrl}#page=${previewPage}#${previewJumpNonce}`
                    : blobUrl
                }
                src={
                  previewPage != null
                    ? `${blobUrl}#page=${previewPage}&view=FitH`
                    : blobUrl
                }
                title="Xem trước tài liệu PDF"
                className="w-full h-full border-0 bg-white"
              />
            ) : isDocx && docBlob ? (
              <DocxViewer
                blob={docBlob}
                fileName={source.file_name}
                blobUrl={blobUrl}
              />
            ) : (
              <div className="text-center py-20 text-xs text-muted-foreground max-w-md space-y-3">
                <FileText className="size-10 text-muted-foreground/40 mx-auto" />
                <p>
                  Định dạng dữ liệu này không hỗ trợ xem trực tiếp trong trình
                  duyệt.
                </p>
                {blobUrl && (
                  <div>
                    <a
                      href={blobUrl}
                      download={source.file_name}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-card border border-border/70 text-primary font-medium hover:bg-muted transition-colors text-xs shadow-2xs"
                    >
                      <Download className="size-3.5" />
                      <span>Tải tệp về máy để xem</span>
                    </a>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>

        {/* Right Pane: Mặt giấy hiệu đính liền mạch (Document Sheet Canvas) */}
        <div
          className={cn(
            "flex flex-col bg-background overflow-hidden min-h-0 min-w-0",
            // Desktop visibility based on splitMode
            splitMode === "preview-only" && "lg:hidden",
            splitMode === "editor-only" && "lg:w-full",
            splitMode === "split" && "lg:w-1/2",
            // Mobile visibility (< lg) based on mobileTab
            mobileTab === "prepared" ? "w-full flex" : "hidden lg:flex",
          )}
        >
          {/* Tab header bar */}
          <div className="h-8 border-b border-border/60 px-3 bg-muted/20 flex items-center justify-between gap-2 text-xs shrink-0">
            <Tabs
              value={activeTab}
              onValueChange={(v) => setActiveTab(v as typeof activeTab)}
              className="w-auto min-w-0"
            >
              <TabsList className="h-7 bg-transparent p-0 gap-1">
                <TabsTrigger
                  value="content"
                  className="h-6 text-xs px-2.5 data-[state=active]:bg-card"
                >
                  Nội dung
                </TabsTrigger>
                <TabsTrigger
                  value="markdown"
                  className="h-6 text-xs px-2.5 data-[state=active]:bg-card"
                >
                  Markdown
                </TabsTrigger>
                <TabsTrigger
                  value="details"
                  className="h-6 text-xs px-2.5 data-[state=active]:bg-card"
                >
                  Lịch sử
                </TabsTrigger>
              </TabsList>
            </Tabs>

            {currentDerivation && (
              <span className="shrink-0 whitespace-nowrap text-xs text-muted-foreground">
                Lượt #{currentDerivation.compilation_generation}
              </span>
            )}
          </div>

          {/* Right Column Content Viewport */}
          <div className="flex-1 min-h-0 overflow-y-auto p-4 sm:p-6 flex justify-center">
            <div className="w-full max-w-3xl space-y-6">
              {/* Spelling Check Status Info Banner */}
              {reviewScope && (
                <SpellingStatusStrip
                  workspaceId={activeWorkspaceId}
                  collectionId={resolvedCollectionId}
                  sourceId={sourceId}
                  isPreparing={isPreparing}
                  {...reviewScope}
                />
              )}

              {/* Newer imported/edited OCR run not yet compiled into displayed content */}
              {hasUncompiledOcrUpdate && latestUsableOcrRun && (
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-lg border border-primary/30 bg-primary/5 px-4 py-3 text-xs">
                  <div className="space-y-0.5 min-w-0">
                    <div className="font-medium text-foreground">
                      Có bản OCR mới hơn (lượt OCR #
                      {latestUsableOcrRun.generation}
                      {latestUsableOcrRun.latest_text_version?.version
                        ? ` · bản sửa v${latestUsableOcrRun.latest_text_version.version}`
                        : ""}
                      ) chưa được biên dịch vào nội dung đang xem.
                    </div>
                    <p className="text-muted-foreground">
                      Bấm biên dịch để cập nhật trực tiếp từ gói OCR đã nhập
                      (không chạy lại OCR).
                    </p>
                  </div>
                  <Button
                    size="sm"
                    className="h-8 gap-1.5 text-xs shrink-0 whitespace-nowrap"
                    disabled={createIntentMutation.isPending}
                    onClick={handleCompileLatestOcrRun}
                  >
                    {createIntentMutation.isPending ? (
                      <Loader2 className="size-3.5 animate-spin" />
                    ) : (
                      <Sparkles className="size-3.5" />
                    )}
                    <span>Biên dịch bản mới</span>
                  </Button>
                </div>
              )}

              {/* STATE 1: Preparation is actively running */}
              {isPreparing && (
                <div className="p-8 rounded-xl border border-primary/30 bg-primary/5 text-center space-y-3.5">
                  <Loader2 className="size-8 text-primary animate-spin mx-auto" />
                  <div className="space-y-1">
                    <h3 className="font-semibold text-sm text-foreground">
                      {intentData?.step ||
                        "Hệ thống đang tự động chuẩn bị nội dung..."}
                    </h3>
                    <p className="text-xs text-muted-foreground leading-relaxed max-w-md mx-auto">
                      Đang đọc hiểu văn bản, trích xuất cấu trúc và gán căn cứ
                      truy vết. Quá trình xử lý diễn ra an toàn trong nền.
                    </p>
                  </div>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={handleCancelPreparation}
                    className="h-7 text-xs text-destructive hover:bg-destructive/10 gap-1.5"
                  >
                    <StopCircle className="size-3" />
                    <span>Dừng xử lý</span>
                  </Button>
                </div>
              )}

              {/* STATE 2: No draft and not running -> CTA to start preparation */}
              {!hasDraft &&
                !isPreparing &&
                !isDraftLoading &&
                !isSummaryLoading && (
                  <div className="p-8 rounded-xl border border-dashed border-border/80 bg-card/60 text-center space-y-4 my-8">
                    <div className="size-12 rounded-full bg-primary/10 text-primary flex items-center justify-center mx-auto">
                      <Sparkles className="size-6" />
                    </div>
                    <div className="space-y-1.5 max-w-md mx-auto">
                      <h3 className="font-semibold text-sm text-foreground">
                        Tài liệu sẵn sàng để chuẩn bị nội dung
                      </h3>
                      <p className="text-xs text-muted-foreground leading-relaxed">
                        Khởi tạo chuẩn bị để đọc hiểu nội dung có cấu trúc,
                        trích xuất bảng biểu và gán căn cứ đối chiếu từ tệp gốc.
                      </p>
                    </div>
                    <Button
                      size="sm"
                      onClick={handleStartPreparation}
                      disabled={
                        createIntentMutation.isPending ||
                        summary?.capabilities?.can_prepare !== true
                      }
                      className="h-8 gap-1.5 text-xs shadow-2xs"
                    >
                      {createIntentMutation.isPending ? (
                        <Loader2 className="size-3.5 animate-spin" />
                      ) : (
                        <Sparkles className="size-3.5" />
                      )}
                      <span>Chuẩn bị nội dung ngay</span>
                    </Button>
                  </div>
                )}

              {/* STATE 3: Loading summary or draft data */}
              {(isDraftLoading ||
                (isSummaryLoading && !hasDraft && !isPreparing)) && (
                <div className="py-24 flex flex-col items-center justify-center gap-2 text-xs text-muted-foreground">
                  <Loader2 className="size-5 animate-spin text-primary" />
                  <span>
                    {isSummaryLoading && !isDraftLoading
                      ? "Đang tải trạng thái và nội dung tài liệu..."
                      : "Đang tải dữ liệu nội dung đã chuẩn bị..."}
                  </span>
                </div>
              )}

              {/* STATE 4A: Unified Layer-1 Text Editor (single-source documents) */}
              {isEditing && canUseUnifiedTextEditor && (
                <SourceTextEditor
                  reviewDoc={textReviewDoc}
                  isLoading={isTextReviewLoading}
                  isError={isTextReviewError}
                  onRetry={() => void refetchTextReview()}
                  isSaving={isSavingEdit}
                  onSave={handleSaveUnifiedTextEdits}
                  onClose={() => setIsEditing(false)}
                  onJumpToPage={(page) => {
                    setPreviewPage(page);
                    setPreviewJumpNonce((n) => n + 1);
                  }}
                />
              )}

              {/* STATE 4B: Legacy Layer-2 Draft Editor (multi-source synthesis fallback) */}
              {hasDraft &&
                isEditing &&
                !canUseUnifiedTextEditor &&
                editableDraft && (
                  <div className="space-y-4 bg-card border border-border/70 rounded-xl p-6 shadow-2xs">
                    <div className="flex items-center justify-between border-b border-border/60 pb-3">
                      <div>
                        <h3 className="font-semibold text-sm text-foreground">
                          Chỉnh sửa nội dung bản biên soạn
                        </h3>
                        <p className="text-xs text-muted-foreground">
                          Hiệu đính câu chữ, bổ sung hoặc điều chỉnh đoạn văn
                          trước khi duyệt.
                        </p>
                      </div>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => {
                          setIsEditing(false);
                          setEditableDraft(null);
                        }}
                        className="size-7 p-0"
                        aria-label="Đóng chỉnh sửa"
                      >
                        <X className="size-4" />
                      </Button>
                    </div>

                    {/* Document Title Input */}
                    <div className="space-y-1">
                      <label
                        htmlFor="doc-title"
                        className="text-xs font-semibold text-foreground"
                      >
                        Tiêu đề tài liệu
                      </label>
                      <input
                        id="doc-title"
                        type="text"
                        value={editableDraft.title}
                        onChange={(e) =>
                          setEditableDraft({
                            ...editableDraft,
                            title: e.target.value,
                          })
                        }
                        className="w-full h-9 px-3 rounded-md border border-border/70 text-xs bg-background focus:ring-1 focus:ring-primary focus:outline-hidden"
                      />
                    </div>

                    {/* Sections list */}
                    <div className="space-y-4 pt-2">
                      {editableDraft.sections.map((section) => (
                        <div
                          key={section.id}
                          className="p-4 rounded-lg border border-border/60 bg-muted/20 space-y-3"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <input
                              type="text"
                              value={section.heading}
                              onChange={(e) => {
                                setEditableDraft({
                                  ...editableDraft,
                                  sections: editableDraft.sections.map((s) =>
                                    s.id === section.id
                                      ? { ...s, heading: e.target.value }
                                      : s,
                                  ),
                                });
                              }}
                              placeholder="Tiêu đề mục..."
                              className="font-semibold text-xs text-foreground bg-transparent border-b border-border/50 pb-1 focus:outline-hidden focus:border-primary flex-1"
                            />
                            {editableDraft.sections.length > 1 && (
                              <Button
                                variant="ghost"
                                size="sm"
                                onClick={() => {
                                  setEditableDraft({
                                    ...editableDraft,
                                    sections: editableDraft.sections.filter(
                                      (s) => s.id !== section.id,
                                    ),
                                  });
                                }}
                                className="size-6 p-0 text-muted-foreground hover:text-destructive"
                                title="Xóa mục này"
                                aria-label="Xóa mục này"
                              >
                                <Trash2 className="size-3" />
                              </Button>
                            )}
                          </div>

                          {/* Paragraphs in section */}
                          <div className="space-y-2">
                            {section.paragraphs.map((p) => (
                              <div key={p.id} className="space-y-1">
                                <div className="flex items-start gap-2">
                                  <Textarea
                                    value={p.text}
                                    onChange={(e) => {
                                      setEditableDraft({
                                        ...editableDraft,
                                        sections: editableDraft.sections.map(
                                          (s) =>
                                            s.id === section.id
                                              ? {
                                                  ...s,
                                                  paragraphs: s.paragraphs.map(
                                                    (para) =>
                                                      para.id === p.id
                                                        ? {
                                                            ...para,
                                                            text: e.target
                                                              .value,
                                                          }
                                                        : para,
                                                  ),
                                                }
                                              : s,
                                        ),
                                      });
                                    }}
                                    rows={3}
                                    className="text-xs leading-relaxed bg-background"
                                    placeholder="Nội dung đoạn văn..."
                                  />
                                  {section.paragraphs.length > 1 && (
                                    <Button
                                      variant="ghost"
                                      size="sm"
                                      onClick={() => {
                                        setEditableDraft({
                                          ...editableDraft,
                                          sections: editableDraft.sections.map(
                                            (s) =>
                                              s.id === section.id
                                                ? {
                                                    ...s,
                                                    paragraphs:
                                                      s.paragraphs.filter(
                                                        (para) =>
                                                          para.id !== p.id,
                                                      ),
                                                  }
                                                : s,
                                          ),
                                        });
                                      }}
                                      className="size-6 p-0 text-muted-foreground hover:text-destructive shrink-0 mt-1"
                                      title="Xóa đoạn này"
                                      aria-label="Xóa đoạn này"
                                    >
                                      <Trash2 className="size-3" />
                                    </Button>
                                  )}
                                </div>
                              </div>
                            ))}

                            <Button
                              variant="ghost"
                              size="sm"
                              onClick={() => {
                                const newPId = `p_${Date.now()}_${Math.random().toString(36).substring(2, 7)}`;
                                setEditableDraft({
                                  ...editableDraft,
                                  sections: editableDraft.sections.map((s) =>
                                    s.id === section.id
                                      ? {
                                          ...s,
                                          paragraphs: [
                                            ...s.paragraphs,
                                            {
                                              id: newPId,
                                              text: "",
                                              citations: [],
                                            },
                                          ],
                                        }
                                      : s,
                                  ),
                                });
                              }}
                              className="h-6 text-xs gap-1 text-primary hover:bg-primary/10"
                            >
                              <Plus className="size-3" />
                              <span>Thêm đoạn văn</span>
                            </Button>
                          </div>
                        </div>
                      ))}

                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => {
                          const newSecId = `sec_${Date.now()}_${Math.random().toString(36).substring(2, 7)}`;
                          const newPId = `p_${Date.now()}_${Math.random().toString(36).substring(2, 7)}`;
                          setEditableDraft({
                            ...editableDraft,
                            sections: [
                              ...editableDraft.sections,
                              {
                                id: newSecId,
                                heading: `Mục mới ${editableDraft.sections.length + 1}`,
                                paragraphs: [
                                  {
                                    id: newPId,
                                    text: "",
                                    citations: [],
                                  },
                                ],
                              },
                            ],
                          });
                        }}
                        className="h-7 text-xs gap-1.5"
                      >
                        <Plus className="size-3.5" />
                        <span>Thêm mục mới</span>
                      </Button>
                    </div>

                    {/* Edit Reason */}
                    <div className="space-y-1 pt-2 border-t border-border/60">
                      <label
                        htmlFor="doc-edit-reason"
                        className="text-xs font-medium text-muted-foreground"
                      >
                        Lý do chỉnh sửa
                      </label>
                      <input
                        id="doc-edit-reason"
                        type="text"
                        value={editReason}
                        onChange={(e) => setEditReason(e.target.value)}
                        placeholder="VD: Cập nhật chỉ tiêu tuyển sinh, đính chính số liệu bảng học phí..."
                        className="w-full h-8 px-2.5 rounded-md border border-border/70 text-xs bg-background"
                      />
                    </div>
                  </div>
                )}

              {/* STATE 5: Active tab is Markdown */}
              {hasDraft && !isEditing && activeTab === "markdown" && (
                <MarkdownView
                  content={markdown.data?.text}
                  artifact={markdown.data?.blob}
                  isLoading={markdown.isLoading}
                  isError={markdown.isError}
                  fileName={`${exportName}.md`}
                  sourceTitle={displayDocumentTitle(source?.title)}
                  lifecycleStatus={actionState.displayStatus.label}
                  citations={citationIndexMap}
                />
              )}

              {/* STATE 6: Active tab is Details (Lifecycle History) */}
              {hasDraft && !isEditing && activeTab === "details" && (
                <div className="space-y-4 text-xs">
                  <div className="p-4 rounded-xl border border-border/70 bg-card space-y-3">
                    <div className="font-semibold text-foreground text-sm">
                      Tình trạng phục vụ Trợ lý AI
                    </div>
                    <div className="grid grid-cols-2 gap-3 text-xs">
                      <div>
                        <span className="text-muted-foreground">
                          Phiên bản đang phục vụ:
                        </span>
                        <div className="font-mono font-medium mt-0.5">
                          {summary?.serving?.served_revision_no
                            ? `v${summary.serving.served_revision_no}`
                            : "Chưa phục vụ"}
                        </div>
                      </div>
                      <div>
                        <span className="text-muted-foreground">
                          Phiên bản đang chuẩn bị:
                        </span>
                        <div className="font-mono font-medium mt-0.5">
                          {summary?.serving?.preparing_revision_no
                            ? `v${summary.serving.preparing_revision_no}`
                            : "Không có"}
                        </div>
                      </div>
                    </div>
                  </div>

                  <div className="p-4 rounded-xl border border-border/70 bg-card space-y-2">
                    <div className="font-semibold text-foreground">
                      Lịch sử các lượt chuẩn bị & biên soạn
                    </div>
                    {summary?.derivations && summary.derivations.length > 0 ? (
                      <div className="space-y-2 pt-1">
                        {summary.derivations.map((d, i) => (
                          <div
                            key={d.compilation_run_id || i}
                            className="p-2.5 rounded-lg border border-border/60 bg-muted/20 flex items-center justify-between text-xs"
                          >
                            <div>
                              <div className="font-medium">
                                Lượt biên soạn #{d.compilation_generation}
                              </div>
                              <div className="text-xs text-muted-foreground font-mono">
                                Mã: {d.compilation_run_id}
                              </div>
                            </div>
                            <Badge
                              variant={d.is_serving ? "default" : "secondary"}
                              className="text-xs h-4"
                            >
                              {d.is_serving
                                ? "Đang phục vụ"
                                : d.compilation_status}
                            </Badge>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <div className="text-muted-foreground text-xs py-2">
                        Chưa có lượt biên soạn nào được ghi nhận.
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* STATE 7: Standard Seamless Document Sheet Canvas */}
              {hasDraft &&
                !isEditing &&
                activeTab === "content" &&
                draftData &&
                (() => {
                  const contentPages = renderedDraft?.pages ?? [];
                  const visibleSections = (renderedDraft?.sections ?? [])
                    .map((section) => ({
                      ...section,
                      paragraphs:
                        contentPageFilter === null
                          ? section.paragraphs
                          : section.paragraphs.filter(
                              (para) => para.page === contentPageFilter,
                            ),
                    }))
                    .filter((section) => section.paragraphs.length > 0);
                  const visibleTables =
                    contentPageFilter === null
                      ? (renderedDraft?.sourceTables ?? [])
                      : (renderedDraft?.sourceTables ?? []).filter(
                          (tbl) => tbl.page === contentPageFilter,
                        );
                  let lastRenderedPage: number | null = null;
                  const anchoredPages = new Set<number>();

                  return (
                    <article className="bg-card border border-border/60 rounded-xl p-6 sm:p-10 shadow-xs max-w-3xl w-full mx-auto select-text space-y-6">
                      {/* Page Navigation & Filter Bar */}
                      {contentPages.length > 1 && (
                        <div className="sticky top-0 z-10 -mx-2 px-2 py-2 bg-card/95 backdrop-blur-xs border-b border-border/50 flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2 text-xs text-muted-foreground">
                            <span className="font-medium text-foreground">
                              Trang:
                            </span>
                            <select
                              value={
                                contentPageFilter === null
                                  ? "all"
                                  : String(contentPageFilter)
                              }
                              onChange={(e) => {
                                const val = e.target.value;
                                if (val === "all") {
                                  setContentPageFilter(null);
                                  return;
                                }
                                const p = Number(val);
                                if (Number.isInteger(p) && p > 0) {
                                  setContentPageFilter(p);
                                  setPreviewPage(p);
                                  setPreviewJumpNonce((n) => n + 1);
                                }
                              }}
                              aria-label="Lọc theo trang"
                              className="h-8 rounded-md border border-border/70 bg-background px-2 text-xs text-foreground focus:outline-hidden focus:ring-1 focus:ring-primary"
                            >
                              <option value="all">
                                Tất cả ({contentPages.length} trang)
                              </option>
                              {contentPages.map((p) => (
                                <option key={p} value={String(p)}>
                                  Trang {p}
                                </option>
                              ))}
                            </select>
                            {contentPageFilter !== null && (
                              <Button
                                type="button"
                                variant="ghost"
                                size="sm"
                                onClick={() => setContentPageFilter(null)}
                                className="h-8 px-2 text-xs text-muted-foreground hover:text-foreground"
                              >
                                Hiện tất cả
                              </Button>
                            )}
                          </div>

                          <form
                            className="flex items-center gap-1.5"
                            onSubmit={(e) => {
                              e.preventDefault();
                              const parsed = Number(pageJumpInput.trim());
                              if (
                                Number.isInteger(parsed) &&
                                contentPages.includes(parsed)
                              ) {
                                jumpToContentPage(parsed);
                                setPageJumpInput("");
                              } else {
                                toast.info(
                                  `Không tìm thấy trang ${pageJumpInput.trim()} trong nội dung biên soạn.`,
                                );
                              }
                            }}
                          >
                            <input
                              type="number"
                              min={contentPages[0]}
                              max={contentPages[contentPages.length - 1]}
                              value={pageJumpInput}
                              onChange={(e) => setPageJumpInput(e.target.value)}
                              placeholder="Tới trang..."
                              aria-label="Nhập số trang cần nhảy tới"
                              className="h-8 w-24 rounded-md border border-border/70 bg-background px-2 text-xs text-foreground placeholder:text-muted-foreground focus:outline-hidden focus:ring-1 focus:ring-primary"
                            />
                            <Button
                              type="submit"
                              variant="outline"
                              size="sm"
                              disabled={!pageJumpInput.trim()}
                              className="h-8 px-2.5 text-xs"
                            >
                              Đi tới
                            </Button>
                          </form>
                        </div>
                      )}

                      {/* Foreign CJK Warning Banner (Vietnamese-dominant docs only) */}
                      {renderedDraft && renderedDraft.foreignCjkCount > 0 && (
                        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-500/35 bg-amber-500/8 px-3.5 py-2.5 text-xs text-amber-900 dark:text-amber-200">
                          <AlertTriangle className="size-4 shrink-0 text-amber-600 dark:text-amber-400" />
                          <span className="font-medium">
                            Phát hiện {renderedDraft.foreignCjkCount} vị trí
                            chứa ký tự ngoại lai/rác OCR:
                          </span>
                          <div className="flex flex-wrap items-center gap-1.5">
                            {renderedDraft.foreignCjkPages.map((hit) =>
                              hit.page !== null ? (
                                <button
                                  key={`cjk-p-${hit.page}`}
                                  type="button"
                                  onClick={() => {
                                    if (hit.page !== null) {
                                      setContentPageFilter(hit.page);
                                      setPreviewPage(hit.page);
                                      setPreviewJumpNonce((n) => n + 1);
                                    }
                                  }}
                                  className="inline-flex items-center rounded-md border border-amber-500/40 bg-background px-2 py-0.5 text-xs font-medium text-amber-900 dark:text-amber-200 hover:bg-amber-500/15 transition-colors"
                                >
                                  Trang {hit.page}
                                  {hit.count > 1 ? ` (${hit.count})` : ""}
                                </button>
                              ) : (
                                <span
                                  key="cjk-p-unknown"
                                  className="inline-flex items-center rounded-md bg-amber-500/15 px-2 py-0.5 text-xs font-medium"
                                >
                                  {hit.count} đoạn
                                </span>
                              ),
                            )}
                          </div>
                        </div>
                      )}

                      {/* Document Title Header */}
                      {displayDocumentTitle(draftData.title) !==
                        displayDocumentTitle(source.title) && (
                        <header className="border-b border-border/50 pb-4">
                          <h2 className="text-xl font-bold tracking-tight text-foreground">
                            {displayDocumentTitle(draftData.title)}
                          </h2>
                        </header>
                      )}

                      {/* Unknowns Callout if any */}
                      {draftData.unknowns && draftData.unknowns.length > 0 && (
                        <div className="p-4 rounded-lg border border-amber-500/30 bg-amber-500/5 text-amber-900 dark:text-amber-200 text-xs space-y-1.5">
                          <div className="flex items-center gap-1.5 font-semibold text-amber-800 dark:text-amber-300">
                            <AlertTriangle className="size-4" />
                            <span>Dữ kiện cần làm rõ:</span>
                          </div>
                          <ul className="list-disc list-inside space-y-1 pl-1 text-[13px] text-amber-950 dark:text-amber-100">
                            {renderedDraft?.unknowns.map((u) => (
                              <li key={u.key}>{u.text}</li>
                            ))}
                          </ul>
                        </div>
                      )}

                      {/* Sections & Paragraphs with Page Dividers */}
                      <div className="space-y-6">
                        {visibleSections.map((section) => (
                          <div key={section.key} className="space-y-3">
                            <h3 className="font-medium text-sm text-muted-foreground border-b border-border/40 pb-1.5 mt-6 first:mt-0">
                              {section.heading}
                            </h3>

                            <div className="space-y-3">
                              {section.paragraphs.map((para) => {
                                const showPageDivider =
                                  para.page !== null &&
                                  para.page !== lastRenderedPage;
                                const isFirstAnchor =
                                  para.page !== null &&
                                  !anchoredPages.has(para.page);
                                if (para.page !== null) {
                                  lastRenderedPage = para.page;
                                  if (isFirstAnchor) {
                                    anchoredPages.add(para.page);
                                  }
                                }
                                return (
                                  <div key={para.key} className="space-y-2">
                                    {showPageDivider && para.page !== null && (
                                      <div
                                        id={
                                          isFirstAnchor
                                            ? `content-page-${para.page}`
                                            : undefined
                                        }
                                        className="flex items-center gap-2 pt-2 scroll-mt-14"
                                      >
                                        <button
                                          type="button"
                                          onClick={() => {
                                            if (para.page !== null) {
                                              setPreviewPage(para.page);
                                              setPreviewJumpNonce((n) => n + 1);
                                            }
                                          }}
                                          title={`Xem trang ${para.page} trên tệp gốc`}
                                          className="inline-flex items-center rounded-md bg-muted/70 px-2 py-0.5 text-xs font-medium text-muted-foreground hover:bg-primary/10 hover:text-primary transition-colors"
                                        >
                                          Trang {para.page}
                                        </button>
                                        <div className="h-px flex-1 bg-border/50" />
                                      </div>
                                    )}
                                    <p className="text-[15px] leading-relaxed text-foreground/90 font-normal">
                                      <span>
                                        {renderHighlightedCjkText(
                                          para.text,
                                          Boolean(
                                            renderedDraft?.isForeignCjkDoc,
                                          ),
                                        )}
                                      </span>
                                      {para.uniqueCitations.map((c) => {
                                        const citInfo = citationIndexMap.get(c);
                                        const idx = citInfo?.index ?? 1;
                                        return (
                                          <CitationBadge
                                            key={c}
                                            index={idx}
                                            rawKey={c}
                                            sourceFile={
                                              citInfo?.sourceId === sourceId &&
                                              citInfo?.revisionId ===
                                                activeRevisionId
                                                ? source.file_name
                                                : undefined
                                            }
                                            location={citInfo?.location}
                                          />
                                        );
                                      })}
                                    </p>
                                  </div>
                                );
                              })}
                            </div>
                          </div>
                        ))}
                      </div>

                      {/* Source Tables with Page & Citation Badges */}
                      {visibleTables.length > 0 && (
                        <div className="space-y-4 pt-6 border-t border-border/50">
                          <div className="flex items-center gap-2 font-semibold text-sm text-foreground">
                            <TableIcon className="size-4 text-primary" />
                            <span>Bảng dữ liệu trích xuất từ tệp gốc</span>
                          </div>

                          {visibleTables.map((tbl) => {
                            const citInfo = citationIndexMap.get(tbl.citation);
                            const citIdx = citInfo?.index ?? 1;
                            const isFirstAnchor =
                              tbl.page !== null && !anchoredPages.has(tbl.page);
                            if (tbl.page !== null && isFirstAnchor) {
                              anchoredPages.add(tbl.page);
                            }

                            return (
                              <div
                                key={tbl.key}
                                id={
                                  isFirstAnchor && tbl.page !== null
                                    ? `content-page-${tbl.page}`
                                    : undefined
                                }
                                className="rounded-lg border border-border/70 overflow-hidden shadow-2xs space-y-1 bg-background scroll-mt-14"
                              >
                                <div className="bg-muted/40 px-3 py-1.5 text-xs text-muted-foreground border-b border-border/60 flex items-center justify-between gap-2">
                                  <div className="flex items-center gap-2">
                                    <span className="font-medium text-foreground">
                                      Bảng dữ liệu
                                    </span>
                                    {tbl.page !== null && (
                                      <button
                                        type="button"
                                        onClick={() => {
                                          if (tbl.page !== null) {
                                            setPreviewPage(tbl.page);
                                            setPreviewJumpNonce((n) => n + 1);
                                          }
                                        }}
                                        title={`Xem trang ${tbl.page} trên tệp gốc`}
                                        className="rounded bg-background px-1.5 py-0.5 text-xs font-medium text-muted-foreground border border-border/60 hover:text-primary hover:border-primary/40 transition-colors"
                                      >
                                        Trang {tbl.page}
                                      </button>
                                    )}
                                  </div>
                                  <CitationBadge
                                    index={citIdx}
                                    rawKey={tbl.citation}
                                    sourceFile={
                                      citInfo?.sourceId === sourceId &&
                                      citInfo?.revisionId === activeRevisionId
                                        ? source.file_name
                                        : undefined
                                    }
                                    location={citInfo?.location}
                                  />
                                </div>
                                <div className="overflow-x-auto p-2">
                                  <table className="w-full text-xs text-left border-collapse">
                                    <tbody>
                                      {tbl.rows.map((row) => (
                                        <tr
                                          key={row.key}
                                          className="border-b border-border/40 last:border-0 hover:bg-muted/30"
                                        >
                                          {row.cells.map((cell) => {
                                            const CellTag = cell.header
                                              ? "th"
                                              : "td";
                                            return (
                                              <CellTag
                                                key={cell.key}
                                                rowSpan={cell.row_span || 1}
                                                colSpan={cell.col_span || 1}
                                                className={cn(
                                                  "p-2.5 border border-border/40 text-foreground/90",
                                                  cell.header &&
                                                    "bg-muted/50 font-semibold text-foreground",
                                                )}
                                              >
                                                {renderHighlightedCjkText(
                                                  cell.text,
                                                  Boolean(
                                                    renderedDraft?.isForeignCjkDoc,
                                                  ),
                                                )}
                                              </CellTag>
                                            );
                                          })}
                                        </tr>
                                      ))}
                                    </tbody>
                                  </table>
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </article>
                  );
                })()}
            </div>
          </div>
        </div>
      </div>

      <input
        ref={bundleInputRef}
        type="file"
        accept=".zip,application/zip"
        onChange={(event) => void handleImportBundleFile(event)}
        className="hidden"
        aria-label="Chọn tệp gói OCR (.zip) để nhập"
      />

      {/* 3. Publication & Approval Dialog */}
      {compilationRunId && (
        <PublicationDialog
          open={publicationOpen}
          onOpenChange={setPublicationOpen}
          workspaceId={activeWorkspaceId || ""}
          collectionId={resolvedCollectionId}
          sourceTitle={displayDocumentTitle(source.title)}
          key={compilationRunId}
          compilationRunId={compilationRunId}
          existingVersion={currentDerivation?.version}
          canRegister={summary?.capabilities?.can_register === true}
          existingDocumentId={
            currentDerivation?.version?.document_id ||
            summary?.serving?.served_document_id
          }
          onSuccess={() => {
            void refetchSource();
            void refetchSummary();
            if (activeWorkspaceId && resolvedCollectionId) {
              void queryClient.invalidateQueries({
                queryKey: [
                  ...knowledgeKeys.all,
                  "sources",
                  activeWorkspaceId,
                  resolvedCollectionId,
                ],
              });
            }
          }}
        />
      )}
      {/* 4. Rename & Document Number Dialog */}
      <SourceRenameDialog
        open={renameDialogOpen}
        onOpenChange={setRenameDialogOpen}
        workspaceId={activeWorkspaceId || ""}
        collectionId={resolvedCollectionId}
        source={source}
        onSuccess={() => {
          void refetchSource();
          void refetchSummary();
        }}
      />
      {/* 5. JSON Structure Inspection Dialog */}
      <JsonStructureDialog
        open={jsonDialogOpen}
        onOpenChange={setJsonDialogOpen}
        title={`Cấu trúc dữ liệu JSON - ${displayDocumentTitle(source?.title || "Tài liệu")}`}
        artifact={json.data}
        isLoading={json.isLoading}
        isError={json.isError}
        fileName={`${exportName}.json`}
      />
    </div>
  );
}
