import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  createFileRoute,
  Link,
  useBlocker,
  useNavigate,
} from "@tanstack/react-router";
import {
  BadgeCheck,
  CheckCheck,
  Eye,
  Filter,
  Loader2,
  MoreHorizontal,
  ReplaceAll,
  RotateCcw,
  Search,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { z } from "zod";
import { useMeQuery } from "@/api/auth/queries";
import { ApiProblemError } from "@/api/client";
import {
  getRevisionContentBlob,
  knowledgeKeys,
  useCollectionsQuery,
  useSourceQuery,
  useSourceSummaryQuery,
} from "@/api/knowledge";
import {
  useAcknowledgeOcrWarningsMutation,
  useBulkIgnoreTextReviewSuggestionsMutation,
  useCancelTextReviewMutation,
  useRerunTextReviewMutation,
  useSaveTextReviewMutation,
  useSetTextReviewDispositionMutation,
  useTextReviewChecksQuery,
  useTextReviewQuery,
} from "@/api/ocr/queries";
import type { ReviewDocument, Suggestion } from "@/api/ocr/requests";
import { useCreatePreparationIntentMutation } from "@/api/preparation/queries";
import { useWorkspaceMembersQuery } from "@/api/workspaces/queries";
import { DetailBackNav } from "@/components/admin/detail-back-nav";
import { PageHeader } from "@/components/admin/page-header";
import { SpellingFindReplaceDialog } from "@/components/knowledge/spelling-find-replace-dialog";
import {
  SpellingOriginalPane,
  SpellingSummaryRail,
} from "@/components/knowledge/spelling-original-pane";
import { SpellingReviewBanners } from "@/components/knowledge/spelling-review-banners";
import {
  type RecheckDialogMode,
  SpellingReviewDialogs,
} from "@/components/knowledge/spelling-review-dialogs";
import { SpellingReviewStream } from "@/components/knowledge/spelling-review-stream";
import type { SpellingFilter } from "@/components/knowledge/spelling-review-types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { useBackgroundTasksStore } from "@/lib/background-tasks-store";
import { displayDocumentTitle } from "@/lib/knowledge-studio-helpers";
import { isPlatformAdmin } from "@/lib/permissions";
import {
  clearSpellingDraft,
  loadSpellingDraft,
  saveSpellingDraft,
} from "@/lib/spelling-draft-storage";
import type {
  FindReplaceBatch,
  FindReplaceEdit,
  FindReplaceMatch,
} from "@/lib/spelling-find-replace";
import {
  buildTextChanges,
  isForeignCjkSuggestion,
  type SuggestionDecision,
} from "@/lib/spelling-replacement-helpers";
import {
  currentSpellingCheck,
  formatSpellingMoment,
  isRecentPassHandoff,
  spellingCoverage,
  spellingScope,
} from "@/lib/spelling-review";
import { useUiStore } from "@/lib/ui-store";
import { cn } from "@/lib/utils";

const reviewSearchSchema = z.object({
  collectionId: z.string().optional(),
  revisionId: z.string().optional(),
  runId: z.string().optional(),
});

const suggestionKey = (item: {
  evidence_id: string;
  start: number;
  end: number;
}) => `${item.evidence_id}:${item.start}:${item.end}`;

export const Route = createFileRoute("/knowledge/$sourceId_/review")({
  validateSearch: (search) => reviewSearchSchema.parse(search),
  component: SpellingReviewPage,
});

function SpellingReviewPage() {
  const { sourceId } = Route.useParams();
  const { collectionId, revisionId, runId } = Route.useSearch();
  const workspaceId = useUiStore((s) => s.activeWorkspaceId);
  return (
    <SpellingReviewWorkspace
      key={JSON.stringify([
        workspaceId,
        collectionId,
        sourceId,
        revisionId,
        runId,
      ])}
    />
  );
}

function SpellingReviewWorkspace() {
  const { sourceId } = Route.useParams();
  const search = Route.useSearch();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const registerBackgroundTask = useBackgroundTasksStore(
    (s) => s.registerPreparationTask,
  );
  const activeWorkspaceId = useUiStore((s) => s.activeWorkspaceId);

  // 1. Resolve collection & source
  const { data: collections } = useCollectionsQuery(activeWorkspaceId);
  const resolvedCollectionId = useMemo(() => {
    if (search.collectionId) return search.collectionId;
    if (collections?.items && collections.items.length > 0) {
      return collections.items[0].id;
    }
    return "";
  }, [search.collectionId, collections]);

  const { data: source } = useSourceQuery(
    activeWorkspaceId,
    resolvedCollectionId,
    sourceId,
  );

  const { data: summary } = useSourceSummaryQuery(
    activeWorkspaceId,
    resolvedCollectionId,
    sourceId,
  );

  const scope = spellingScope(summary, search.runId);
  const activeRevisionId = search.revisionId ?? scope?.revisionId;
  const ocrRunId = search.runId ?? scope?.runId;
  const [isRecheckPending, setIsRecheckPending] = useState(false);
  const [handoffTimedOutId, setHandoffTimedOutId] = useState<string | null>(
    null,
  );
  const hadRunningCheckRef = useRef(false);

  // 2. One working text per source: always the latest saved text.
  const {
    data: reviewDoc,
    isLoading: isReviewDocLoading,
    isFetching: isReviewFetching,
    isError: hasReviewError,
    refetch: refetchReview,
  } = useTextReviewQuery(
    activeWorkspaceId,
    resolvedCollectionId,
    sourceId,
    activeRevisionId,
    ocrRunId,
  );

  const {
    data: checks,
    isLoading: isChecksLoading,
    isFetching: isChecksFetching,
    error: checksError,
    refetch: refetchChecks,
  } = useTextReviewChecksQuery(
    activeWorkspaceId,
    resolvedCollectionId,
    sourceId,
    activeRevisionId,
    ocrRunId,
    undefined,
    {
      shouldPoll: (items) => {
        if (isRecheckPending) return 1000;
        const hasRunning = Boolean(
          items?.some(
            (check) =>
              check.status === "running" &&
              (reviewDoc?.version === undefined ||
                check.version === reviewDoc.version),
          ),
        );
        if (hasRunning) return 2500;
        const active = currentSpellingCheck(items, reviewDoc?.version);
        if (
          active &&
          active.id !== handoffTimedOutId &&
          spellingCoverage(active).awaitingNextPass &&
          (hadRunningCheckRef.current || isRecentPassHandoff(active.created_at))
        ) {
          return 1500;
        }
        return false;
      },
    },
  );

  const hasLoadError = hasReviewError || Boolean(checksError);
  const isLoadingReview = isReviewDocLoading || isChecksLoading;
  const isChecksUnsupported =
    checksError instanceof ApiProblemError && checksError.status === 405;

  const latestCheck = currentSpellingCheck(checks, reviewDoc?.version);
  const isReviewed = latestCheck?.reviewed_at != null;
  const coverage = latestCheck ? spellingCoverage(latestCheck) : null;
  const hasRunningCheck = Boolean(
    checks?.some(
      (check) =>
        check.status === "running" &&
        (reviewDoc?.version === undefined ||
          check.version === reviewDoc.version),
    ),
  );
  useEffect(() => {
    if (hasRunningCheck) {
      hadRunningCheckRef.current = true;
    }
  }, [hasRunningCheck]);
  const isTransitioningNextPass = Boolean(
    latestCheck &&
      coverage?.awaitingNextPass &&
      latestCheck.id !== handoffTimedOutId &&
      (hadRunningCheckRef.current ||
        isRecentPassHandoff(latestCheck.created_at)),
  );
  useEffect(() => {
    if (!isTransitioningNextPass || !latestCheck) return;
    const checkId = latestCheck.id;
    const timer = window.setTimeout(() => {
      setHandoffTimedOutId(checkId);
    }, 15_000);
    return () => window.clearTimeout(timer);
  }, [isTransitioningNextPass, latestCheck]);
  const percent = coverage?.percent ?? null;

  // All suggestions from the check
  const allSuggestions: Suggestion[] = useMemo(() => {
    return latestCheck?.suggestions || [];
  }, [latestCheck]);

  // Withheld suggestions (cần đối chiếu bản gốc)
  const withheldSuggestions: Suggestion[] = useMemo(() => {
    return latestCheck?.withheld_suggestions || [];
  }, [latestCheck]);

  // Decisions map: key = `${evidence_id}:${start}:${end}`
  const [decisions, setDecisions] = useState<Map<string, SuggestionDecision>>(
    new Map(),
  );

  // Filters & search: "pending" | "applied" | "ignored" | "withheld" | "all"
  const [filter, setFilter] = useState<SpellingFilter>("pending");
  const [searchQuery, setSearchQuery] = useState("");

  // Selection
  const [selectedIndex, setSelectedIndex] = useState(0);

  // Manual editing state
  const [isEditingManually, setIsEditingManually] = useState(false);
  const [manualEditText, setManualEditText] = useState("");

  // Server-persisted "Bỏ qua" + local draft decisions are restored whenever the check/version changes.
  const seededDraftKeyRef = useRef<string | null>(null);
  useEffect(() => {
    if (!latestCheck || !reviewDoc) return;
    const draftScopeKey = `${latestCheck.id}:${reviewDoc.version}:${reviewDoc.canonical_sha256}`;
    if (seededDraftKeyRef.current === draftScopeKey) return;
    seededDraftKeyRef.current = draftScopeKey;

    const ignoredKeys = new Set(
      (latestCheck.ignored_suggestions ?? []).map(
        (ignored) => `${ignored.evidence_id}:${ignored.start}:${ignored.end}`,
      ),
    );
    const validKeys = new Set(
      [
        ...(latestCheck.suggestions ?? []),
        ...(latestCheck.withheld_suggestions ?? []),
      ].map((item) => `${item.evidence_id}:${item.start}:${item.end}`),
    );

    if (isReviewed) {
      clearSpellingDraft(
        latestCheck.id,
        reviewDoc.version,
        reviewDoc.canonical_sha256,
      );
    }

    const savedDraft = isReviewed
      ? new Map<string, SuggestionDecision>()
      : loadSpellingDraft(
          latestCheck.id,
          reviewDoc.version,
          reviewDoc.canonical_sha256,
          validKeys,
          ignoredKeys,
        );

    setDecisions((prev) => {
      const restored = new Map<string, SuggestionDecision>(savedDraft);
      for (const [key, value] of prev.entries()) {
        if (!ignoredKeys.has(key) && validKeys.has(key)) {
          restored.set(key, value);
        }
      }
      for (const key of ignoredKeys) {
        restored.set(key, { status: "ignored" });
      }
      return restored;
    });
    // Multi-pass update: Do NOT overwrite user's in-progress manual edit
    if (!isEditingManually) {
      setSelectedIndex(0);
      setIsEditingManually(false);
    }
  }, [latestCheck, reviewDoc, isReviewed, isEditingManually]);

  // Persist pending "Áp dụng" / "Sửa tay" draft decisions locally across F5 reloads.
  useEffect(() => {
    if (!latestCheck || !reviewDoc) return;
    const draftScopeKey = `${latestCheck.id}:${reviewDoc.version}:${reviewDoc.canonical_sha256}`;
    if (seededDraftKeyRef.current !== draftScopeKey) return;
    if (isReviewed) {
      clearSpellingDraft(
        latestCheck.id,
        reviewDoc.version,
        reviewDoc.canonical_sha256,
      );
      return;
    }
    saveSpellingDraft(
      latestCheck.id,
      reviewDoc.version,
      reviewDoc.canonical_sha256,
      decisions,
    );
  }, [decisions, isReviewed, latestCheck, reviewDoc]);

  // Completion & bulk confirmation state
  const [isSaving, setIsSaving] = useState(false);
  const [isCompleteDialogOpen, setIsCompleteDialogOpen] = useState(false);
  const [isApplyAllDialogOpen, setIsApplyAllDialogOpen] = useState(false);
  const [withheldOnlyUnresolved, setWithheldOnlyUnresolved] = useState(false);
  const [isFindReplaceOpen, setIsFindReplaceOpen] = useState(false);
  const [extraReplaceEdits, setExtraReplaceEdits] = useState<
    Map<string, FindReplaceEdit>
  >(() => new Map());
  const [replaceHistory, setReplaceHistory] = useState<FindReplaceBatch[]>([]);
  const [isIgnoreAllDialogOpen, setIsIgnoreAllDialogOpen] = useState(false);
  const [recheckMode, setRecheckMode] = useState<RecheckDialogMode | null>(
    null,
  );
  const saveAttempt = useRef<{ signature: string; key: string } | null>(null);

  // Original document preview (wide right drawer with exact page jump)
  const [showOriginalFile, setShowOriginalFile] = useState(false);
  const [originalTargetPage, setOriginalTargetPage] = useState<number | null>(
    null,
  );
  const [originalJumpNonce, setOriginalJumpNonce] = useState(0);
  const [preview, setPreview] = useState<{ blob: Blob; url: string } | null>(
    null,
  );
  const { data: originalFile, isLoading: blobLoading } = useQuery({
    queryKey: [
      "revision-content",
      activeWorkspaceId,
      resolvedCollectionId,
      sourceId,
      activeRevisionId,
    ],
    queryFn: ({ signal }) => {
      if (!activeWorkspaceId || !activeRevisionId)
        throw new Error("Thiếu phiên bản tệp.");
      return getRevisionContentBlob(
        activeWorkspaceId,
        resolvedCollectionId,
        sourceId,
        activeRevisionId,
        { signal },
      );
    },
    enabled: Boolean(
      showOriginalFile &&
        activeWorkspaceId &&
        resolvedCollectionId &&
        activeRevisionId,
    ),
  });
  const docBlob = originalFile?.blob;
  const blobUrl = preview?.blob === docBlob ? preview?.url : undefined;

  // Mutations
  const saveReviewMutation = useSaveTextReviewMutation(
    activeWorkspaceId,
    resolvedCollectionId,
    sourceId,
    activeRevisionId,
    ocrRunId,
  );

  const rerunReviewMutation = useRerunTextReviewMutation(
    activeWorkspaceId,
    resolvedCollectionId,
    sourceId,
    activeRevisionId,
    ocrRunId,
  );

  const cancelReviewMutation = useCancelTextReviewMutation(
    activeWorkspaceId,
    resolvedCollectionId,
    sourceId,
    activeRevisionId,
    ocrRunId,
  );

  const dispositionMutation = useSetTextReviewDispositionMutation(
    activeWorkspaceId,
    resolvedCollectionId,
    sourceId,
    activeRevisionId,
    ocrRunId,
  );

  const bulkIgnoreMutation = useBulkIgnoreTextReviewSuggestionsMutation(
    activeWorkspaceId,
    resolvedCollectionId,
    sourceId,
    activeRevisionId,
    ocrRunId,
  );

  const createIntentMutation = useCreatePreparationIntentMutation(
    activeWorkspaceId,
    resolvedCollectionId,
  );

  const ackWarningsMutation = useAcknowledgeOcrWarningsMutation(
    activeWorkspaceId,
    resolvedCollectionId,
    sourceId,
    activeRevisionId,
    ocrRunId,
  );
  const meQuery = useMeQuery();
  const membersQuery = useWorkspaceMembersQuery(activeWorkspaceId);
  const [isAckDialogOpen, setIsAckDialogOpen] = useState(false);
  const [ackReason, setAckReason] = useState("");

  const imageFailures = useMemo(
    () => reviewDoc?.image_ocr_failures ?? [],
    [reviewDoc],
  );
  const failedPages = useMemo(
    () =>
      [...new Set(imageFailures.map((failure) => failure.page))].sort(
        (a, b) => a - b,
      ),
    [imageFailures],
  );
  const canAcknowledgeWarnings = useMemo(() => {
    const actor = meQuery.data?.actor;
    if (isPlatformAdmin(actor)) return true;
    if (!actor) return false;
    const members = membersQuery.data?.items ?? [];
    return members.some(
      (member) =>
        member.actor_ref === actor.actor_id &&
        member.role === "admin" &&
        member.status === "active",
    );
  }, [meQuery.data, membersQuery.data]);

  const handleAcknowledgeWarnings = async () => {
    if (!activeWorkspaceId) return;
    const reason = ackReason.trim();
    if (reason.length < 5) {
      toast.error("Vui lòng nhập lý do ít nhất 5 ký tự.");
      return;
    }
    try {
      const result = await ackWarningsMutation.mutateAsync({ reason });
      toast.success(
        result.created
          ? "Đã ghi nhận xác nhận cảnh báo."
          : "Cảnh báo này đã được xác nhận trước đó.",
      );
      setIsAckDialogOpen(false);
      setAckReason("");
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: knowledgeKeys.sourceSummary(
            activeWorkspaceId,
            resolvedCollectionId,
            sourceId,
          ),
        }),
        queryClient.invalidateQueries({
          queryKey: knowledgeKeys.source(
            activeWorkspaceId,
            resolvedCollectionId,
            sourceId,
          ),
        }),
      ]);
    } catch (err) {
      toast.error(
        err instanceof Error
          ? err.message
          : "Không thể xác nhận cảnh báo ảnh OCR.",
      );
    }
  };

  useEffect(() => {
    if (!docBlob) return;
    const url = URL.createObjectURL(docBlob);
    setPreview({ blob: docBlob, url });
    return () => URL.revokeObjectURL(url);
  }, [docBlob]);

  // After approval every remaining suggestion was applied or ignored; show it
  // as handled instead of pretending it is still waiting for a decision.
  const viewDecisions = useMemo(() => {
    if (!isReviewed) return decisions;
    const next = new Map(decisions);
    for (const s of [...allSuggestions, ...withheldSuggestions]) {
      const key = `${s.evidence_id}:${s.start}:${s.end}`;
      if (!next.has(key)) next.set(key, { status: "applied" });
    }
    return next;
  }, [allSuggestions, decisions, isReviewed, withheldSuggestions]);

  const unitPageById = useMemo(() => {
    const pages = new Map<string, number>();
    for (const unit of reviewDoc?.units ?? []) {
      pages.set(unit.evidence_id, unit.page);
    }
    return pages;
  }, [reviewDoc]);

  // Tab-scoped suggestions before keyword filtering
  const tabSuggestions = useMemo(() => {
    if (filter === "withheld") {
      const activeWithheld = withheldSuggestions.filter(
        (s) =>
          viewDecisions.get(`${s.evidence_id}:${s.start}:${s.end}`)?.status !==
          "ignored",
      );
      if (withheldOnlyUnresolved) {
        return activeWithheld.filter(
          (s) => !viewDecisions.has(`${s.evidence_id}:${s.start}:${s.end}`),
        );
      }
      // Prioritize unresolved "Cần đối chiếu" items at the top while keeping page order within each group
      const unresolved: Suggestion[] = [];
      const resolved: Suggestion[] = [];
      for (const s of activeWithheld) {
        if (viewDecisions.has(`${s.evidence_id}:${s.start}:${s.end}`)) {
          resolved.push(s);
        } else {
          unresolved.push(s);
        }
      }
      return [...unresolved, ...resolved];
    }

    if (filter === "ignored") {
      const seen = new Set<string>();
      const result: Suggestion[] = [];
      for (const s of [...withheldSuggestions, ...allSuggestions]) {
        const key = `${s.evidence_id}:${s.start}:${s.end}`;
        if (seen.has(key)) continue;
        seen.add(key);
        if (viewDecisions.get(key)?.status === "ignored") result.push(s);
      }
      return result;
    }

    if (filter === "applied") {
      const seen = new Set<string>();
      const result: Suggestion[] = [];
      for (const s of [...allSuggestions, ...withheldSuggestions]) {
        const key = `${s.evidence_id}:${s.start}:${s.end}`;
        if (seen.has(key)) continue;
        seen.add(key);
        const status = viewDecisions.get(key)?.status;
        if (status === "applied" || status === "custom") result.push(s);
      }
      return result;
    }

    return allSuggestions.filter((s) => {
      const key = `${s.evidence_id}:${s.start}:${s.end}`;
      const d = viewDecisions.get(key);
      const status = d?.status || "pending";

      if (filter === "pending") return status === "pending";
      return true; // "all"
    });
  }, [
    allSuggestions,
    withheldSuggestions,
    viewDecisions,
    filter,
    withheldOnlyUnresolved,
  ]);

  const filteredSuggestions = useMemo(() => {
    const needle = searchQuery.trim().toLowerCase();
    if (!needle) return tabSuggestions;
    return tabSuggestions.filter((s) => {
      const page = unitPageById.get(s.evidence_id);
      const pageText = page != null ? `trang ${page}` : "";
      return (
        s.original.toLowerCase().includes(needle) ||
        s.replacement.toLowerCase().includes(needle) ||
        s.reason.toLowerCase().includes(needle) ||
        pageText.includes(needle)
      );
    });
  }, [tabSuggestions, searchQuery, unitPageById]);

  // Clamp selected index when list changes
  useEffect(() => {
    if (selectedIndex >= filteredSuggestions.length) {
      setSelectedIndex(Math.max(0, filteredSuggestions.length - 1));
    }
    setIsEditingManually(false);
  }, [filteredSuggestions.length, selectedIndex]);

  const activeSuggestion = filteredSuggestions[selectedIndex] || null;

  // Counts for tabs and summary rail
  const counts = useMemo(() => {
    let pending = 0;
    let applied = 0;
    let withheld = 0;
    const seen = new Set<string>();
    const ignoredKeys = new Set<string>();

    for (const s of allSuggestions) {
      const key = `${s.evidence_id}:${s.start}:${s.end}`;
      seen.add(key);
      const status = viewDecisions.get(key)?.status || "pending";
      if (status === "pending") pending++;
      else if (status === "applied" || status === "custom") applied++;
      else if (status === "ignored") ignoredKeys.add(key);
    }

    for (const s of withheldSuggestions) {
      const key = `${s.evidence_id}:${s.start}:${s.end}`;
      const status = viewDecisions.get(key)?.status;
      if (status === "ignored") {
        ignoredKeys.add(key);
      } else if (status === "applied" || status === "custom") {
        applied++;
      } else {
        withheld++;
      }
      seen.add(key);
    }

    return {
      pending,
      applied,
      ignored: ignoredKeys.size,
      withheld,
      total: seen.size,
    };
  }, [allSuggestions, withheldSuggestions, viewDecisions]);

  // Every suggestion must be applied, hand-edited or ignored before approval.
  const openSuggestions = useMemo(() => {
    const seen = new Set<string>();
    const result: Suggestion[] = [];
    for (const s of [...allSuggestions, ...withheldSuggestions]) {
      const key = `${s.evidence_id}:${s.start}:${s.end}`;
      if (seen.has(key)) continue;
      seen.add(key);
      if (!viewDecisions.has(key)) result.push(s);
    }
    return result;
  }, [allSuggestions, withheldSuggestions, viewDecisions]);

  const remaining = openSuggestions.length;
  const openForeignCjkSuggestions = useMemo(
    () => openSuggestions.filter(isForeignCjkSuggestion),
    [openSuggestions],
  );
  const isCheckComplete =
    latestCheck?.status === "completed" &&
    coverage?.complete === true &&
    !isTransitioningNextPass;
  const canComplete =
    Boolean(latestCheck) &&
    !isReviewed &&
    isCheckComplete &&
    remaining === 0 &&
    !dispositionMutation.isPending &&
    !bulkIgnoreMutation.isPending;

  // Unsaved changes check
  const hasUnsavedChanges = useMemo(() => {
    for (const d of decisions.values()) {
      if (d.status === "applied" || d.status === "custom") return true;
    }
    return false;
  }, [decisions]);

  // Decision actions
  const makeDecision = useCallback(
    (s: Suggestion, decision: SuggestionDecision) => {
      const key = `${s.evidence_id}:${s.start}:${s.end}`;
      const previous = decisions.get(key);
      setDecisions((prev) => {
        const next = new Map(prev);
        next.set(key, decision);
        return next;
      });
      setIsEditingManually(false);

      if (
        previous?.status === "ignored" &&
        decision.status !== "ignored" &&
        latestCheck
      ) {
        dispositionMutation.mutate(
          {
            checkId: latestCheck.id,
            body: {
              evidence_id: s.evidence_id,
              start: s.start,
              end: s.end,
              ignored: false,
            },
          },
          {
            onError: (err) => {
              setDecisions((prev) => {
                const next = new Map(prev);
                next.set(key, previous);
                return next;
              });
              toast.error(
                err instanceof Error
                  ? err.message
                  : "Không đồng bộ được thay đổi từ mục đã bỏ qua.",
              );
            },
          },
        );
      }

      // Auto-advance to next item if available (ignored tab removes the item in place)
      if (
        filter !== "pending" &&
        filter !== "ignored" &&
        selectedIndex < filteredSuggestions.length - 1
      ) {
        setSelectedIndex((idx) => idx + 1);
      }
    },
    [
      decisions,
      dispositionMutation,
      filter,
      filteredSuggestions.length,
      latestCheck,
      selectedIndex,
    ],
  );

  const handleApply = useCallback(() => {
    if (!activeSuggestion) return;
    makeDecision(activeSuggestion, { status: "applied" });
    toast.success(`Đã áp dụng: "${activeSuggestion.replacement}"`);
  }, [activeSuggestion, makeDecision]);

  const matchingIgnorableSuggestions = useMemo(() => {
    if (!activeSuggestion || isReviewed) return [];
    const pool = filter === "withheld" ? withheldSuggestions : allSuggestions;
    return pool.filter(
      (item) =>
        item.original === activeSuggestion.original &&
        item.replacement === activeSuggestion.replacement &&
        !decisions.has(suggestionKey(item)),
    );
  }, [
    activeSuggestion,
    allSuggestions,
    decisions,
    filter,
    isReviewed,
    withheldSuggestions,
  ]);

  const matchingPendingSuggestions =
    filter === "withheld" ? [] : matchingIgnorableSuggestions;

  const matchingEditableSuggestions = useMemo(() => {
    if (!activeSuggestion || isReviewed) return [];
    const pool = filter === "withheld" ? withheldSuggestions : allSuggestions;
    const activeKey = suggestionKey(activeSuggestion);
    return pool.filter((item) => {
      if (item.original !== activeSuggestion.original) return false;
      const key = suggestionKey(item);
      return key === activeKey || !decisions.has(key);
    });
  }, [
    activeSuggestion,
    allSuggestions,
    decisions,
    filter,
    isReviewed,
    withheldSuggestions,
  ]);

  const handleApplyMatching = useCallback(() => {
    if (matchingPendingSuggestions.length < 2 || !activeSuggestion) return;
    setDecisions((prev) => {
      const next = new Map(prev);
      for (const item of matchingPendingSuggestions) {
        next.set(`${item.evidence_id}:${item.start}:${item.end}`, {
          status: "applied",
        });
      }
      return next;
    });
    setIsEditingManually(false);
    toast.success(
      `Đã áp dụng ${matchingPendingSuggestions.length} vị trí "${activeSuggestion.original}" → "${activeSuggestion.replacement}".`,
    );
  }, [activeSuggestion, matchingPendingSuggestions]);

  const handleIgnoreMatching = useCallback(() => {
    if (
      matchingIgnorableSuggestions.length < 2 ||
      !activeSuggestion ||
      !latestCheck
    )
      return;
    const targets = matchingIgnorableSuggestions;
    const prevSnapshot = new Map<string, ReturnType<typeof decisions.get>>();
    setDecisions((prev) => {
      const next = new Map(prev);
      for (const item of targets) {
        const key = `${item.evidence_id}:${item.start}:${item.end}`;
        prevSnapshot.set(key, prev.get(key));
        next.set(key, { status: "ignored" });
      }
      return next;
    });
    setIsEditingManually(false);
    bulkIgnoreMutation.mutate(
      {
        checkId: latestCheck.id,
        body: {
          suggestions: targets.map((item) => ({
            evidence_id: item.evidence_id,
            start: item.start,
            end: item.end,
          })),
        },
      },
      {
        onSuccess: () => {
          toast.info(
            `Đã bỏ qua ${targets.length} vị trí "${activeSuggestion.original}" → "${activeSuggestion.replacement}".`,
          );
        },
        onError: (err) => {
          setDecisions((prev) => {
            const next = new Map(prev);
            for (const [key, oldVal] of prevSnapshot) {
              if (oldVal) next.set(key, oldVal);
              else next.delete(key);
            }
            return next;
          });
          toast.error(
            err instanceof Error
              ? err.message
              : "Không lưu được trạng thái bỏ qua hàng loạt.",
          );
        },
      },
    );
  }, [
    activeSuggestion,
    bulkIgnoreMutation,
    latestCheck,
    matchingIgnorableSuggestions,
  ]);

  const handleIgnore = useCallback(() => {
    if (!activeSuggestion || !latestCheck) return;
    const suggestion = activeSuggestion;
    const key = `${suggestion.evidence_id}:${suggestion.start}:${suggestion.end}`;
    const previous = decisions.get(key);
    makeDecision(suggestion, { status: "ignored" });
    dispositionMutation.mutate(
      {
        checkId: latestCheck.id,
        body: {
          evidence_id: suggestion.evidence_id,
          start: suggestion.start,
          end: suggestion.end,
          ignored: true,
        },
      },
      {
        onSuccess: () => {
          toast.info("Đã bỏ qua gợi ý và lưu trạng thái cho lượt soát này.");
        },
        onError: (err) => {
          setDecisions((prev) => {
            const next = new Map(prev);
            if (previous) next.set(key, previous);
            else next.delete(key);
            return next;
          });
          toast.error(
            err instanceof Error
              ? err.message
              : "Không lưu được trạng thái bỏ qua.",
          );
        },
      },
    );
  }, [
    activeSuggestion,
    decisions,
    dispositionMutation,
    latestCheck,
    makeDecision,
  ]);

  const startManualEdit = useCallback(() => {
    if (!activeSuggestion || isSaving || isReviewed) return;
    const key = `${activeSuggestion.evidence_id}:${activeSuggestion.start}:${activeSuggestion.end}`;
    const existing = decisions.get(key);
    const isWithheldItem =
      filter === "withheld" || Boolean(activeSuggestion.review_reason);
    setManualEditText(
      existing?.status === "custom"
        ? existing.customReplacement
        : isWithheldItem
          ? activeSuggestion.original
          : activeSuggestion.replacement || activeSuggestion.original,
    );
    setIsEditingManually(true);
  }, [activeSuggestion, decisions, filter, isReviewed, isSaving]);

  const handleCustomSubmit = useCallback(() => {
    if (!activeSuggestion) return;
    const replacement = manualEditText.trim();
    if (replacement === activeSuggestion.original) {
      toast.info("Chọn Bỏ qua để giữ nguyên văn.");
      return;
    }
    makeDecision(activeSuggestion, {
      status: "custom",
      customReplacement: replacement,
    });
    toast.success(
      replacement === ""
        ? "Đã đánh dấu xóa ký tự rác."
        : "Đã ghi nhận sửa tay.",
    );
  }, [activeSuggestion, manualEditText, makeDecision]);

  const handleCustomSubmitMatching = useCallback(
    (overrideReplacement?: string) => {
      if (!activeSuggestion || matchingEditableSuggestions.length < 2) return;
      const replacement = (overrideReplacement ?? manualEditText).trim();
      if (replacement === activeSuggestion.original) {
        toast.info("Chọn Bỏ qua để giữ nguyên văn.");
        return;
      }
      setDecisions((prev) => {
        const next = new Map(prev);
        for (const item of matchingEditableSuggestions) {
          next.set(`${item.evidence_id}:${item.start}:${item.end}`, {
            status: "custom",
            customReplacement: replacement,
          });
        }
        return next;
      });
      setIsEditingManually(false);
      toast.success(
        replacement === ""
          ? `Đã xóa ký tự rác cho cả ${matchingEditableSuggestions.length} vị trí giống nhau.`
          : `Đã sửa tay "${activeSuggestion.original}" → "${replacement}" cho cả ${matchingEditableSuggestions.length} vị trí giống nhau.`,
      );
    },
    [activeSuggestion, manualEditText, matchingEditableSuggestions],
  );

  const handleApplyFindReplaceBatch = useCallback(
    ({
      findText,
      replacement,
      selectedMatches,
    }: {
      findText: string;
      replacement: string;
      selectedMatches: FindReplaceMatch[];
    }) => {
      if (selectedMatches.length === 0) return;
      const extraKeys: string[] = [];
      const linkedPrevDecisions: Array<{
        key: string;
        prev: ReturnType<typeof decisions.get>;
      }> = [];
      for (const m of selectedMatches) {
        if (m.linkedSuggestionKey) {
          linkedPrevDecisions.push({
            key: m.linkedSuggestionKey,
            prev: decisions.get(m.linkedSuggestionKey),
          });
        } else {
          extraKeys.push(m.id);
        }
      }

      if (linkedPrevDecisions.length > 0) {
        setDecisions((prev) => {
          const next = new Map(prev);
          for (const { key } of linkedPrevDecisions) {
            next.set(key, {
              status: "custom",
              customReplacement: replacement,
            });
          }
          return next;
        });
      }

      if (extraKeys.length > 0) {
        setExtraReplaceEdits((prev) => {
          const next = new Map(prev);
          for (const m of selectedMatches) {
            if (!m.linkedSuggestionKey) {
              next.set(m.id, {
                key: m.id,
                evidence_id: m.evidence_id,
                start: m.start,
                end: m.end,
                original: m.original,
                replacement,
              });
            }
          }
          return next;
        });
      }

      setReplaceHistory((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          findText,
          replacement,
          extraKeys,
          linkedPrevDecisions,
          totalCount: selectedMatches.length,
        },
      ]);

      toast.success(
        replacement === ""
          ? `Đã đánh dấu xóa ${selectedMatches.length} vị trí "${findText}".`
          : `Đã thay "${findText}" → "${replacement}" tại ${selectedMatches.length} vị trí.`,
      );
    },
    [decisions],
  );

  const handleUndoFindReplaceBatch = useCallback(() => {
    const last = replaceHistory[replaceHistory.length - 1];
    if (!last) return;
    setReplaceHistory((prev) => prev.slice(0, -1));
    if (last.extraKeys.length > 0) {
      setExtraReplaceEdits((prev) => {
        const next = new Map(prev);
        for (const key of last.extraKeys) {
          next.delete(key);
        }
        return next;
      });
    }
    if (last.linkedPrevDecisions.length > 0) {
      setDecisions((prev) => {
        const next = new Map(prev);
        for (const { key, prev: prevDec } of last.linkedPrevDecisions) {
          if (prevDec) {
            next.set(key, prevDec);
          } else {
            next.delete(key);
          }
        }
        return next;
      });
    }
    toast.info(
      `Đã hoàn tác lần thay thế "${last.findText}" (${last.totalCount} vị trí).`,
    );
  }, [replaceHistory]);

  const handleDeleteManualEdit = useCallback(() => {
    if (!activeSuggestion) return;
    makeDecision(activeSuggestion, {
      status: "custom",
      customReplacement: "",
    });
    toast.success("Đã đánh dấu xóa ký tự rác.");
  }, [activeSuggestion, makeDecision]);

  const handleDeleteAllForeignCjk = useCallback(() => {
    if (openForeignCjkSuggestions.length === 0) return;
    setDecisions((prev) => {
      const next = new Map(prev);
      for (const s of openForeignCjkSuggestions) {
        next.set(`${s.evidence_id}:${s.start}:${s.end}`, {
          status: "custom",
          customReplacement: "",
        });
      }
      return next;
    });
    setIsEditingManually(false);
    toast.success(
      `Đã đánh dấu xóa ${openForeignCjkSuggestions.length} ký tự chữ Hán rác.`,
    );
  }, [openForeignCjkSuggestions]);

  const handleUndo = useCallback(() => {
    if (!activeSuggestion) return;
    const suggestion = activeSuggestion;
    const key = `${suggestion.evidence_id}:${suggestion.start}:${suggestion.end}`;
    const previous = decisions.get(key);
    setDecisions((prev) => {
      const next = new Map(prev);
      next.delete(key);
      return next;
    });
    setIsEditingManually(false);
    if (previous?.status !== "ignored" || !latestCheck) {
      toast.info("Đã hoàn tác quyết định.");
      return;
    }
    dispositionMutation.mutate(
      {
        checkId: latestCheck.id,
        body: {
          evidence_id: suggestion.evidence_id,
          start: suggestion.start,
          end: suggestion.end,
          ignored: false,
        },
      },
      {
        onSuccess: () => {
          toast.info("Đã hoàn tác bỏ qua gợi ý.");
        },
        onError: (err) => {
          setDecisions((prev) => {
            const next = new Map(prev);
            next.set(key, previous);
            return next;
          });
          toast.error(
            err instanceof Error
              ? err.message
              : "Không hoàn tác được trạng thái bỏ qua.",
          );
        },
      },
    );
  }, [activeSuggestion, decisions, dispositionMutation, latestCheck]);

  useEffect(() => {
    const handleShortcut = (event: KeyboardEvent) => {
      if (
        event.defaultPrevented ||
        event.isComposing ||
        event.repeat ||
        event.metaKey ||
        event.ctrlKey ||
        event.altKey
      ) {
        return;
      }
      const target = event.target as HTMLElement | null;
      if (
        target?.closest(
          "input, textarea, select, [contenteditable='true'], [role='dialog'], [role='listbox'], [role='menu'], [role='combobox']",
        )
      ) {
        return;
      }
      if (isEditingManually) {
        if (event.key === "Escape") {
          event.preventDefault();
          setIsEditingManually(false);
        }
        return;
      }
      switch (event.key.toLowerCase()) {
        case "j":
        case "arrowdown":
        case "arrowright":
          if (filteredSuggestions.length === 0) return;
          event.preventDefault();
          setSelectedIndex((index) =>
            Math.min(filteredSuggestions.length - 1, index + 1),
          );
          break;
        case "k":
        case "arrowup":
        case "arrowleft":
          if (filteredSuggestions.length === 0) return;
          event.preventDefault();
          setSelectedIndex((index) => Math.max(0, index - 1));
          break;
        case "a":
          if (
            !activeSuggestion ||
            filter === "withheld" ||
            isSaving ||
            isReviewed
          ) {
            return;
          }
          event.preventDefault();
          handleApply();
          break;
        case "x":
          if (
            !activeSuggestion ||
            isReviewed ||
            dispositionMutation.isPending
          ) {
            return;
          }
          event.preventDefault();
          handleIgnore();
          break;
        case "e":
          if (!activeSuggestion || isSaving || isReviewed) return;
          event.preventDefault();
          startManualEdit();
          break;
        case "u":
          if (
            !activeSuggestion ||
            !decisions.has(
              `${activeSuggestion.evidence_id}:${activeSuggestion.start}:${activeSuggestion.end}`,
            ) ||
            isSaving ||
            isReviewed ||
            dispositionMutation.isPending
          ) {
            return;
          }
          event.preventDefault();
          handleUndo();
          break;
        case "s":
          if (!canComplete || isSaving) return;
          event.preventDefault();
          setIsCompleteDialogOpen(true);
          break;
      }
    };
    window.addEventListener("keydown", handleShortcut);
    return () => window.removeEventListener("keydown", handleShortcut);
  }, [
    activeSuggestion,
    canComplete,
    decisions,
    dispositionMutation.isPending,
    filter,
    filteredSuggestions.length,
    handleApply,
    handleIgnore,
    handleUndo,
    isEditingManually,
    isReviewed,
    isSaving,
    startManualEdit,
  ]);

  // Unit lookup for syncing the original file page preview
  const activeUnit = useMemo(() => {
    if (!activeSuggestion || !reviewDoc?.units) return null;
    return (
      reviewDoc.units.find(
        (u) => u.evidence_id === activeSuggestion.evidence_id,
      ) ?? null
    );
  }, [activeSuggestion, reviewDoc]);

  useBlocker({
    shouldBlockFn: () =>
      hasUnsavedChanges &&
      !isSaving &&
      !window.confirm("Bạn có thay đổi chính tả chưa lưu. Rời trang?"),
    enableBeforeUnload: hasUnsavedChanges && !isSaving,
  });

  const recheckPreviousCheckIdRef = useRef<string | null>(null);
  const recheckPreviousWasRunningRef = useRef(false);
  useEffect(() => {
    if (!isRecheckPending) return;
    const isNewCheck =
      Boolean(latestCheck?.id) &&
      latestCheck?.id !== recheckPreviousCheckIdRef.current;
    const startedRunning =
      !recheckPreviousWasRunningRef.current &&
      latestCheck?.status === "running";
    if (isNewCheck || startedRunning) {
      recheckPreviousCheckIdRef.current = null;
      recheckPreviousWasRunningRef.current = false;
      setIsRecheckPending(false);
    }
  }, [isRecheckPending, latestCheck?.id, latestCheck?.status]);

  useEffect(() => {
    if (!isRecheckPending) return;
    const timer = window.setTimeout(() => {
      recheckPreviousCheckIdRef.current = null;
      recheckPreviousWasRunningRef.current = false;
      setIsRecheckPending(false);
      void refetchChecks();
    }, 15_000);
    return () => window.clearTimeout(timer);
  }, [isRecheckPending, refetchChecks]);

  const prepareAfterSave = async (saved: ReviewDocument) => {
    if (!activeWorkspaceId || !activeRevisionId || !saved.version_id) {
      return true;
    }
    try {
      const { intent } = await createIntentMutation.mutateAsync({
        sourceId,
        input: {
          revision_id: activeRevisionId,
          ocr_run_id: saved.run_id,
          text_version: saved.version,
          mode: "auto",
        },
        idempotencyKey: `prepare:spelling:${saved.version_id}`,
      });
      registerBackgroundTask({
        id: intent.id,
        workspaceId: activeWorkspaceId,
        collectionId: resolvedCollectionId,
        sourceId,
        sourceTitle: source?.title || "Tài liệu",
        fileName: source?.file_name || "Tệp",
      });
      void queryClient.invalidateQueries({
        queryKey: knowledgeKeys.sourceSummary(
          activeWorkspaceId,
          resolvedCollectionId,
          sourceId,
        ),
      });
      return true;
    } catch {
      return false;
    }
  };

  const openRecheckDialog = (retry: boolean, force = false) => {
    setRecheckMode({ retry, force });
  };

  const handleCancelCheck = async () => {
    if (!reviewDoc || latestCheck?.status !== "running") return;
    try {
      await cancelReviewMutation.mutateAsync({ version: reviewDoc.version });
      setIsRecheckPending(false);
      toast.info("Đã dừng lượt soát chính tả.");
      await refetchChecks();
    } catch (err) {
      toast.error(
        err instanceof Error ? err.message : "Không dừng được lượt soát.",
      );
    }
  };

  const handleConfirmRecheck = async () => {
    if (!recheckMode || !reviewDoc) return;
    const isForced = Boolean(recheckMode.force);
    const wasRunning = latestCheck?.status === "running";
    recheckPreviousCheckIdRef.current = latestCheck?.id ?? null;
    recheckPreviousWasRunningRef.current = wasRunning;
    try {
      setIsRecheckPending(true);
      const result = await rerunReviewMutation.mutateAsync({
        version: reviewDoc.version,
        retry: recheckMode.retry,
        force: isForced,
        cancel_running: wasRunning,
      });
      setRecheckMode(null);
      if (result.status !== "queued" && result.status !== "running") {
        recheckPreviousCheckIdRef.current = null;
        recheckPreviousWasRunningRef.current = false;
        setIsRecheckPending(false);
      }
      if (isForced && result.status === "queued") {
        if (latestCheck) {
          clearSpellingDraft(
            latestCheck.id,
            reviewDoc.version,
            reviewDoc.canonical_sha256,
          );
        }
        setDecisions(new Map());
        seededDraftKeyRef.current = null;
        setFilter("pending");
        setSelectedIndex(0);
      }
      if (result.status === "queued") {
        toast.success(
          isForced
            ? "Đã gửi yêu cầu rà soát lại bằng AI."
            : "Đã gửi yêu cầu soát chính tả.",
        );
      } else if (result.status === "running") {
        toast.info("Đang chạy kiểm tra chính tả.");
      } else if (result.status === "completed") {
        toast.info("Văn bản này đã có kết quả soát.");
      } else {
        toast.info(`Trạng thái soát: ${result.status}.`);
      }
      await refetchChecks();
    } catch (err) {
      setIsRecheckPending(false);
      toast.error(
        err instanceof Error ? err.message : "Không gửi được yêu cầu soát lại.",
      );
    }
  };

  const openCompleteDialog = () => {
    if (!latestCheck) {
      toast.info("Chưa có kết quả soát chính tả để duyệt.");
      return;
    }
    if (isReviewed) {
      toast.info("Văn bản này đã được duyệt chính tả.");
      return;
    }
    if (!isCheckComplete) {
      toast.info("Cần soát xong các đoạn của lượt này trước khi duyệt.");
      return;
    }
    if (remaining > 0) {
      toast.info(`Còn ${remaining} vị trí chưa xử lý.`);
      return;
    }
    setIsCompleteDialogOpen(true);
  };

  const pendingApprovableSuggestions = useMemo(
    () =>
      allSuggestions.filter(
        (item) =>
          !decisions.has(`${item.evidence_id}:${item.start}:${item.end}`),
      ),
    [allSuggestions, decisions],
  );

  const handleApplyAllPending = () => {
    if (pendingApprovableSuggestions.length === 0) return;
    const count = pendingApprovableSuggestions.length;
    setDecisions((prev) => {
      const next = new Map(prev);
      for (const item of pendingApprovableSuggestions) {
        next.set(`${item.evidence_id}:${item.start}:${item.end}`, {
          status: "applied",
        });
      }
      return next;
    });
    setIsEditingManually(false);
    setSelectedIndex(0);
    setIsApplyAllDialogOpen(false);
    toast.success(`Đã áp dụng nhanh ${count} đề xuất chờ duyệt.`);
  };

  const handleIgnoreAll = async () => {
    if (!latestCheck || openSuggestions.length === 0) return;
    const batch = openSuggestions.map((item) => ({
      evidence_id: item.evidence_id,
      start: item.start,
      end: item.end,
    }));
    try {
      await bulkIgnoreMutation.mutateAsync({
        checkId: latestCheck.id,
        body: { suggestions: batch },
      });
      setDecisions((prev) => {
        const next = new Map(prev);
        for (const item of batch) {
          next.set(`${item.evidence_id}:${item.start}:${item.end}`, {
            status: "ignored",
          });
        }
        return next;
      });
      setIsIgnoreAllDialogOpen(false);
      toast.info(`Đã bỏ qua ${batch.length} vị trí còn lại.`);
    } catch (err) {
      toast.error(
        err instanceof Error
          ? err.message
          : "Không lưu được trạng thái bỏ qua.",
      );
    }
  };

  const handleComplete = async () => {
    if (!reviewDoc || !ocrRunId || !latestCheck) {
      toast.error("Không tìm thấy thông tin bản đọc văn bản.");
      return;
    }
    const extraSuggestions: Suggestion[] = Array.from(
      extraReplaceEdits.values(),
    ).map((edit) => ({
      evidence_id: edit.evidence_id,
      start: edit.start,
      end: edit.end,
      original: edit.original,
      replacement: edit.replacement,
      reason: "Tìm & thay thế",
    }));
    const mergedDecisions = new Map(decisions);
    for (const edit of extraReplaceEdits.values()) {
      mergedDecisions.set(edit.key, {
        status: "custom",
        customReplacement: edit.replacement,
      });
    }
    const { changes, errors } = buildTextChanges(
      reviewDoc.units,
      [...allSuggestions, ...withheldSuggestions, ...extraSuggestions],
      mergedDecisions,
    );
    if (errors.length > 0) {
      toast.error(`Có lỗi định vị: ${errors[0]}`);
      return;
    }
    try {
      setIsSaving(true);
      const body = {
        expected_version: reviewDoc.version,
        expected_sha256: reviewDoc.canonical_sha256,
        changes,
        review_check_id: latestCheck.id,
      };
      const signature = JSON.stringify([ocrRunId, body]);
      if (saveAttempt.current?.signature !== signature) {
        saveAttempt.current = {
          signature,
          key: `review:spelling:${crypto.randomUUID()}`,
        };
      }
      const savedDoc = await saveReviewMutation.mutateAsync({
        body,
        idempotencyKey: saveAttempt.current.key,
      });
      clearSpellingDraft(
        latestCheck.id,
        reviewDoc.version,
        reviewDoc.canonical_sha256,
      );
      const needsPreparation = savedDoc.version_id != null;
      const prepared = await prepareAfterSave(savedDoc);
      setIsCompleteDialogOpen(false);
      if (!needsPreparation) {
        toast.success("Đã duyệt chính tả cho văn bản.");
      } else if (prepared) {
        toast.success("Đã duyệt chính tả và gửi yêu cầu chuẩn bị nội dung.");
      } else {
        toast.warning(
          "Đã duyệt chính tả nhưng chưa gửi được yêu cầu chuẩn bị nội dung; hãy thử lại ở trang tài liệu.",
        );
      }
      await navigate({
        to: "/knowledge/$sourceId",
        params: { sourceId },
        search: { collectionId: resolvedCollectionId },
        ignoreBlocker: true,
      });
    } catch (err) {
      toast.error(
        err instanceof Error
          ? err.message
          : "Không thể hoàn tất duyệt chính tả.",
      );
    } finally {
      setIsSaving(false);
    }
  };

  const openOriginalFileAtPage = useCallback(
    (page?: number | null) => {
      setOriginalTargetPage(page ?? activeUnit?.page ?? null);
      setOriginalJumpNonce((n) => n + 1);
      setShowOriginalFile(true);
    },
    [activeUnit?.page],
  );

  const isDocx = Boolean(source?.file_name.toLowerCase().endsWith(".docx"));
  const isPdf = Boolean(source?.file_name.toLowerCase().endsWith(".pdf"));
  const isFailed =
    latestCheck?.status === "failed" ||
    latestCheck?.status === "uncertain" ||
    latestCheck?.status === "cancelled";
  const isIncompleteCompleted =
    latestCheck?.status === "completed" && coverage?.complete === false;
  const canResumeMissing = isFailed || isIncompleteCompleted;

  const filterTabs: ReadonlyArray<{
    id: Exclude<SpellingFilter, "all">;
    label: string;
    count: number;
    title?: string;
  }> = [
    { id: "pending", label: "Chờ duyệt", count: counts.pending },
    { id: "applied", label: "Đã nhận", count: counts.applied },
    { id: "ignored", label: "Bỏ qua", count: counts.ignored },
    {
      id: "withheld",
      label: "Cần dò",
      count: counts.withheld,
      title: "Các vị trí cần đối chiếu trực tiếp với tệp gốc",
    },
  ];

  const headerDescription = (
    <span className="flex flex-wrap items-center gap-2">
      <span>
        {isReviewed && latestCheck?.reviewed_at
          ? `Đã duyệt chính tả lúc ${formatSpellingMoment(latestCheck.reviewed_at)}.`
          : remaining > 0
            ? `${remaining} vị trí chưa xử lý cần rà soát trước khi duyệt.`
            : counts.total > 0
              ? "Đã xử lý hết các đề xuất chỉnh sửa chính tả."
              : "Kiểm tra ngữ cảnh và chính tả trên từng đoạn trích xuất."}
      </span>
      {(hasRunningCheck || isTransitioningNextPass) && (
        <Badge variant="info" className="gap-1 whitespace-nowrap">
          <Loader2 className="size-3 animate-spin" />
          {latestCheck?.status === "running" &&
          latestCheck.visual_verification?.status === "running"
            ? "Đang đối chiếu ảnh"
            : "Đang rà soát"}
        </Badge>
      )}
      {isReviewed && (
        <Badge variant="success" className="whitespace-nowrap">
          Đã duyệt
        </Badge>
      )}
    </span>
  );

  return (
    <section
      aria-label="Khu vực rà soát chính tả"
      className="mx-auto w-full min-w-0 max-w-[1600px] space-y-6 px-4 py-6 sm:px-6 sm:py-7 lg:px-8"
    >
      {/* 1. KTX-style Detail Back Nav + Compact Page Header */}
      <DetailBackNav
        backLabel="Chi tiết tài liệu"
        to="/knowledge/$sourceId"
        params={{ sourceId }}
        search={{ collectionId: resolvedCollectionId }}
        currentLabel="Rà soát chính tả"
      />

      <PageHeader
        eyebrow="Rà soát chính tả"
        title={
          <span title={displayDocumentTitle(source?.title || "Tài liệu")}>
            {displayDocumentTitle(source?.title || "Tài liệu")}
          </span>
        }
        size="compact"
        description={headerDescription}
        className="sm:flex-col sm:items-stretch xl:flex-row xl:items-end"
        actions={
          <>
            <Button
              type="button"
              variant={showOriginalFile ? "secondary" : "outline"}
              size="sm"
              onClick={() => {
                if (showOriginalFile) {
                  setShowOriginalFile(false);
                } else {
                  openOriginalFileAtPage(activeUnit?.page ?? null);
                }
              }}
              className="h-8 gap-1.5 text-xs"
            >
              <Eye className="size-3.5" />
              <span>
                {showOriginalFile ? "Đóng đối chiếu" : "Đối chiếu tệp gốc"}
              </span>
            </Button>

            {latestCheck?.scope === "selected" &&
              latestCheck.status !== "running" && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => openRecheckDialog(false)}
                  disabled={isRecheckPending || rerunReviewMutation.isPending}
                  className="h-8 gap-1.5 text-xs"
                >
                  Soát toàn bộ
                </Button>
              )}

            {latestCheck?.status === "running" && (
              <>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => void handleCancelCheck()}
                  disabled={
                    cancelReviewMutation.isPending ||
                    rerunReviewMutation.isPending
                  }
                  className="h-8 gap-1.5 text-xs"
                >
                  <Square className="size-3.5" />
                  <span>Dừng soát</span>
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => openRecheckDialog(false, true)}
                  disabled={
                    cancelReviewMutation.isPending ||
                    rerunReviewMutation.isPending
                  }
                  className="h-8 gap-1.5 text-xs"
                >
                  <RotateCcw className="size-3.5" />
                  <span>Dừng &amp; chạy lại</span>
                </Button>
              </>
            )}

            {latestCheck &&
              latestCheck.scope !== "selected" &&
              latestCheck.status !== "running" && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() =>
                    openRecheckDialog(
                      isFailed,
                      latestCheck.status === "completed",
                    )
                  }
                  disabled={isRecheckPending || rerunReviewMutation.isPending}
                  className="h-8 gap-1.5 text-xs"
                >
                  <RotateCcw className="size-3.5" />
                  <span>Rà soát lại</span>
                </Button>
              )}

            {isReviewed ? (
              <Button
                asChild
                variant="outline"
                size="sm"
                className="h-8 text-xs"
              >
                <Link
                  to="/knowledge/$sourceId"
                  params={{ sourceId }}
                  search={{ collectionId: resolvedCollectionId }}
                >
                  Về trang tài liệu
                </Link>
              </Button>
            ) : (
              <Button
                type="button"
                variant={canComplete ? "default" : "outline"}
                size="sm"
                onClick={openCompleteDialog}
                disabled={!canComplete || isSaving}
                className="h-8 gap-1.5 text-xs shadow-2xs"
                title={
                  canComplete
                    ? "Hoàn tất duyệt chính tả (S)"
                    : "Cần soát xong và xử lý hết gợi ý trước khi duyệt"
                }
                aria-keyshortcuts="S"
              >
                {isSaving ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <BadgeCheck className="size-3.5" />
                )}
                <span>
                  {latestCheck?.scope === "selected"
                    ? "Duyệt phần đã soát"
                    : "Hoàn tất duyệt"}
                </span>
              </Button>
            )}
          </>
        }
      />

      {/* 2. Alerts & Active Scan Progress */}
      <SpellingReviewBanners
        imageFailures={imageFailures}
        failedPages={failedPages}
        imageOcrAcknowledged={Boolean(reviewDoc?.image_ocr_acknowledged)}
        canAcknowledgeWarnings={canAcknowledgeWarnings}
        onOpenAckDialog={() => setIsAckDialogOpen(true)}
        latestCheck={latestCheck ?? null}
        coverage={coverage}
        percent={percent}
        isTransitioningNextPass={isTransitioningNextPass}
        onResumeMissing={
          canResumeMissing ? () => openRecheckDialog(true, false) : undefined
        }
        isResumeDisabled={isRecheckPending || rerunReviewMutation.isPending}
      />

      {/* 3. Flat Filter Bar (Same AppShell pattern as Kho tri thức) */}
      {!hasLoadError && !isLoadingReview && (
        <div className="flex flex-col items-stretch justify-between gap-3 border-b border-border/60 pb-3 sm:flex-row sm:items-center">
          <div
            role="tablist"
            aria-label="Lọc trạng thái gợi ý"
            className="flex flex-wrap items-center gap-1.5"
          >
            {filterTabs.map((tab) => {
              const active = filter === tab.id;
              return (
                <Button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  title={tab.title}
                  variant={active ? "secondary" : "ghost"}
                  size="sm"
                  onClick={() => {
                    setFilter(tab.id);
                    setSelectedIndex(0);
                  }}
                  className={cn(
                    "h-8 gap-1.5 rounded-lg px-3 text-xs",
                    active
                      ? "bg-primary/12 font-semibold text-primary hover:bg-primary/15"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  <span>{tab.label}</span>
                  <span
                    className={cn(
                      "rounded-full px-1.5 py-0.2 text-xs tabular-nums",
                      active
                        ? "bg-primary/15 text-primary"
                        : "bg-muted text-muted-foreground",
                    )}
                  >
                    {tab.count}
                  </span>
                </Button>
              );
            })}
          </div>

          <div className="flex items-center gap-2">
            <div className="relative min-w-0 flex-1 sm:w-64">
              <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                type="text"
                value={searchQuery}
                onChange={(event) => {
                  setSearchQuery(event.target.value);
                  setSelectedIndex(0);
                }}
                placeholder="Tìm từ, lý do hoặc trang..."
                aria-label="Tìm gợi ý chính tả"
                className="h-8 bg-card pl-8 pr-7 text-xs"
              />
              {searchQuery && (
                <button
                  type="button"
                  onClick={() => {
                    setSearchQuery("");
                    setSelectedIndex(0);
                  }}
                  aria-label="Xóa từ khóa tìm kiếm"
                  className="absolute top-1/2 right-2 -translate-y-1/2 cursor-pointer rounded-sm p-0.5 text-muted-foreground hover:text-foreground"
                >
                  <X className="size-3.5" />
                </button>
              )}
            </div>

            {filter === "withheld" && !isReviewed && (
              <Button
                type="button"
                variant={withheldOnlyUnresolved ? "secondary" : "outline"}
                size="sm"
                onClick={() => {
                  setWithheldOnlyUnresolved((prev) => !prev);
                  setSelectedIndex(0);
                }}
                className={cn(
                  "h-8 shrink-0 gap-1.5 text-xs whitespace-nowrap",
                  withheldOnlyUnresolved
                    ? "bg-primary/12 font-medium text-primary hover:bg-primary/15"
                    : "bg-card",
                )}
                title="Mặc định đã đưa các mục Cần đối chiếu lên trên cùng; bấm để chỉ hiện các mục chưa xử lý"
              >
                <Filter className="size-3.5" />
                <span>
                  {withheldOnlyUnresolved
                    ? `Chỉ hiện cần đối chiếu (${counts.withheld})`
                    : `Cần đối chiếu lên đầu (${counts.withheld})`}
                </span>
              </Button>
            )}

            {!isReviewed && (reviewDoc?.units.length ?? 0) > 0 && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setIsFindReplaceOpen(true)}
                disabled={isSaving}
                className="h-8 shrink-0 gap-1.5 bg-card text-xs whitespace-nowrap"
                title="Tìm và thay thế hàng loạt chuỗi OCR sai trên toàn tài liệu"
              >
                <ReplaceAll className="size-3.5 text-primary" />
                <span>
                  Tìm &amp; thay thế
                  {extraReplaceEdits.size > 0
                    ? ` (${extraReplaceEdits.size})`
                    : ""}
                </span>
              </Button>
            )}

            {filter === "withheld" &&
              openForeignCjkSuggestions.length > 0 &&
              !isReviewed && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={handleDeleteAllForeignCjk}
                  disabled={isSaving}
                  className="h-8 shrink-0 gap-1.5 border-destructive/30 bg-card text-xs whitespace-nowrap text-destructive hover:bg-destructive/10 hover:text-destructive"
                  title="Đánh dấu xóa toàn bộ ký tự chữ Hán/CJK ngoại lai chưa xử lý"
                >
                  <Trash2 className="size-3.5" />
                  <span>
                    Xóa chữ Hán rác ({openForeignCjkSuggestions.length})
                  </span>
                </Button>
              )}

            {filter === "pending" &&
              pendingApprovableSuggestions.length > 0 &&
              !isReviewed && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setIsApplyAllDialogOpen(true)}
                  disabled={isSaving}
                  className="h-8 shrink-0 gap-1.5 bg-card text-xs whitespace-nowrap"
                  title="Áp dụng nhanh toàn bộ đề xuất đang chờ duyệt (không gồm mục Cần dò)"
                >
                  <CheckCheck className="size-3.5 text-primary" />
                  <span>
                    Áp dụng nhanh ({pendingApprovableSuggestions.length})
                  </span>
                </Button>
              )}

            {remaining > 0 && !isReviewed && (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="size-8 shrink-0 bg-card p-0"
                    aria-label="Thao tác hàng loạt"
                    title="Thao tác khác"
                  >
                    <MoreHorizontal className="size-4" />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  {pendingApprovableSuggestions.length > 0 && (
                    <DropdownMenuItem
                      onClick={() => setIsApplyAllDialogOpen(true)}
                      disabled={isSaving}
                    >
                      <CheckCheck className="size-4 text-primary" />
                      <span>
                        Áp dụng tất cả chờ duyệt (
                        {pendingApprovableSuggestions.length})
                      </span>
                    </DropdownMenuItem>
                  )}
                  {openForeignCjkSuggestions.length > 0 && (
                    <DropdownMenuItem
                      onClick={handleDeleteAllForeignCjk}
                      disabled={isSaving}
                    >
                      <Trash2 className="size-4 text-destructive" />
                      <span>
                        Xóa tất cả chữ Hán rác (
                        {openForeignCjkSuggestions.length})
                      </span>
                    </DropdownMenuItem>
                  )}
                  <DropdownMenuItem
                    onClick={() => setIsIgnoreAllDialogOpen(true)}
                    disabled={bulkIgnoreMutation.isPending}
                  >
                    <X className="size-4 text-muted-foreground" />
                    <span>Bỏ qua tất cả còn lại ({remaining})</span>
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            )}
          </div>
        </div>
      )}

      {/* 4. Two-Column Editorial Proofreading Layout inside max-w-[1600px] */}
      <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-[minmax(0,1fr)_310px]">
        <div className="min-w-0">
          <SpellingReviewStream
            hasLoadError={hasLoadError}
            hasReviewError={hasReviewError}
            isChecksUnsupported={isChecksUnsupported}
            isFetchingErrorState={isReviewFetching || isChecksFetching}
            onRetryLoad={() => {
              if (hasReviewError) void refetchReview();
              if (checksError) void refetchChecks();
            }}
            isLoadingReview={isLoadingReview}
            latestCheck={latestCheck ?? null}
            units={reviewDoc?.units ?? []}
            suggestions={filteredSuggestions}
            totalInTab={tabSuggestions.length}
            searchQuery={searchQuery}
            onClearSearch={() => {
              setSearchQuery("");
              setSelectedIndex(0);
            }}
            selectedIndex={selectedIndex}
            onSelectIndex={setSelectedIndex}
            decisions={viewDecisions}
            filter={filter}
            matchingPendingCount={matchingPendingSuggestions.length}
            matchingIgnorableCount={matchingIgnorableSuggestions.length}
            matchingEditableCount={matchingEditableSuggestions.length}
            onOpenOriginalFile={openOriginalFileAtPage}
            isEditingManually={isEditingManually}
            manualEditText={manualEditText}
            onManualEditTextChange={setManualEditText}
            onStartManualEdit={startManualEdit}
            onCancelManualEdit={() => setIsEditingManually(false)}
            onSubmitManualEdit={handleCustomSubmit}
            onSubmitManualEditMatching={handleCustomSubmitMatching}
            onDeleteManualEdit={handleDeleteManualEdit}
            onApply={handleApply}
            onApplyMatching={handleApplyMatching}
            onIgnore={handleIgnore}
            onIgnoreMatching={handleIgnoreMatching}
            onUndo={handleUndo}
            isSaving={isSaving}
            isReviewed={isReviewed}
            isDispositionPending={
              dispositionMutation.isPending || bulkIgnoreMutation.isPending
            }
            isRecheckPending={isRecheckPending}
            isRerunPending={rerunReviewMutation.isPending}
            isCancelPending={cancelReviewMutation.isPending}
            onCancelCheck={() => void handleCancelCheck()}
            isFailed={isFailed}
            remaining={remaining}
            counts={counts}
            canComplete={canComplete}
            onOpenRecheckDialog={openRecheckDialog}
            onOpenCompleteDialog={openCompleteDialog}
          />
        </div>

        <div className="min-w-0">
          <SpellingSummaryRail
            counts={counts}
            remaining={remaining}
            selectedIndex={selectedIndex}
            totalDisplayed={filteredSuggestions.length}
            onOpenOriginalFile={() =>
              openOriginalFileAtPage(activeUnit?.page ?? null)
            }
          />
        </div>
      </div>

      {/* Wide Right Drawer for Original Document Comparison */}
      <SpellingOriginalPane
        open={showOriginalFile}
        onOpenChange={setShowOriginalFile}
        fileName={source?.file_name}
        activePage={originalTargetPage ?? activeUnit?.page ?? null}
        jumpNonce={originalJumpNonce}
        blobLoading={blobLoading}
        isPdf={isPdf}
        isDocx={isDocx}
        blobUrl={blobUrl ?? null}
        docBlob={docBlob ?? null}
      />

      <SpellingFindReplaceDialog
        open={isFindReplaceOpen}
        onOpenChange={setIsFindReplaceOpen}
        initialFindText={activeSuggestion?.original ?? ""}
        units={reviewDoc?.units ?? []}
        suggestions={[...allSuggestions, ...withheldSuggestions]}
        decisions={decisions}
        extraReplaceEdits={extraReplaceEdits}
        replaceHistory={replaceHistory}
        isDisabled={isSaving || isReviewed}
        onApplyBatch={handleApplyFindReplaceBatch}
        onUndoLastBatch={handleUndoFindReplaceBatch}
      />

      <SpellingReviewDialogs
        pendingApprovableCount={pendingApprovableSuggestions.length}
        withheldCount={counts.withheld}
        appliedCount={counts.applied}
        ignoredCount={counts.ignored}
        remaining={remaining}
        unitCount={reviewDoc?.units.length ?? 0}
        isCheckRunning={latestCheck?.status === "running"}
        isReviewed={isReviewed}
        isSaving={isSaving}
        isBulkIgnorePending={bulkIgnoreMutation.isPending}
        isRerunPending={rerunReviewMutation.isPending}
        isAckPending={ackWarningsMutation.isPending}
        isApplyAllOpen={isApplyAllDialogOpen}
        onApplyAllOpenChange={setIsApplyAllDialogOpen}
        onConfirmApplyAll={handleApplyAllPending}
        isIgnoreAllOpen={isIgnoreAllDialogOpen}
        onIgnoreAllOpenChange={setIsIgnoreAllDialogOpen}
        onConfirmIgnoreAll={() => void handleIgnoreAll()}
        isCompleteOpen={isCompleteDialogOpen}
        onCompleteOpenChange={setIsCompleteDialogOpen}
        onConfirmComplete={() => void handleComplete()}
        recheckMode={recheckMode}
        onCloseRecheck={() => setRecheckMode(null)}
        onConfirmRecheck={() => void handleConfirmRecheck()}
        isAckOpen={isAckDialogOpen}
        onAckOpenChange={setIsAckDialogOpen}
        ackReason={ackReason}
        onAckReasonChange={setAckReason}
        onConfirmAck={() => void handleAcknowledgeWarnings()}
      />
    </section>
  );
}
