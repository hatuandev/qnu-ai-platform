/**
 * TanStack Query hooks for OCR & Text Review domain.
 */

import {
  type QueryClient,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { knowledgeKeys } from "../knowledge/queries";
import {
  acknowledgeOcrWarnings,
  bulkIgnoreTextReviewSuggestions,
  type CancelReviewRequest,
  cancelTextReview,
  type DetectionResponse,
  getSpellingStatus,
  getTextReview,
  importOcrBundle,
  listTextReviewChecks,
  type RerunReviewRequest,
  rerunTextReview,
  type SaveReview,
  type SpellingDisposition,
  type SpellingDispositionBatch,
  saveTextReview,
  setTextReviewDisposition,
} from "./requests";

type OcrScope = {
  workspaceId: string;
  collectionId: string;
  sourceId: string;
  revisionId: string;
  runId: string;
};

function requireOcrScope(
  workspaceId: string | null | undefined,
  collectionId: string | null | undefined,
  sourceId: string | null | undefined,
  revisionId: string | null | undefined,
  runId: string | null | undefined,
  context: string,
): OcrScope {
  if (!workspaceId || !collectionId || !sourceId || !revisionId || !runId) {
    throw new Error(`Missing required parameters ${context}`);
  }
  return { workspaceId, collectionId, sourceId, revisionId, runId };
}

export const ocrReviewKeys = {
  all: ["v1", "ocr-review"] as const,

  review: (
    workspaceId: string,
    collectionId: string,
    sourceId: string,
    revisionId: string,
    runId: string,
    version?: number,
  ) =>
    [
      ...ocrReviewKeys.all,
      "review",
      workspaceId,
      collectionId,
      sourceId,
      revisionId,
      runId,
      version ?? "latest",
    ] as const,

  checks: (
    workspaceId: string,
    collectionId: string,
    sourceId: string,
    revisionId: string,
    runId: string,
    version?: number,
  ) =>
    [
      ...ocrReviewKeys.all,
      "checks",
      workspaceId,
      collectionId,
      sourceId,
      revisionId,
      runId,
      version ?? "latest",
    ] as const,

  checksAll: (
    workspaceId: string,
    collectionId: string,
    sourceId: string,
    revisionId: string,
    runId: string,
  ) =>
    [
      ...ocrReviewKeys.all,
      "checks",
      workspaceId,
      collectionId,
      sourceId,
      revisionId,
      runId,
    ] as const,

  spellingSummary: (
    workspaceId: string | null | undefined,
    collectionId: string,
    sourceId: string,
    revisionId: string,
    runId: string,
    version?: number,
  ) =>
    version === undefined
      ? ([
          ...ocrReviewKeys.all,
          "spelling-summary",
          workspaceId,
          collectionId,
          sourceId,
          revisionId,
          runId,
        ] as const)
      : ([
          ...ocrReviewKeys.all,
          "spelling-summary",
          workspaceId,
          collectionId,
          sourceId,
          revisionId,
          runId,
          version,
        ] as const),
};

export function useTextReviewQuery(
  workspaceId?: string | null,
  collectionId?: string | null,
  sourceId?: string | null,
  revisionId?: string | null,
  runId?: string | null,
  version?: number,
) {
  const enabled = Boolean(
    workspaceId && collectionId && sourceId && revisionId && runId,
  );
  return useQuery({
    queryKey: enabled
      ? ocrReviewKeys.review(
          workspaceId as string,
          collectionId as string,
          sourceId as string,
          revisionId as string,
          runId as string,
          version,
        )
      : [...ocrReviewKeys.all, "review", "empty"],
    queryFn: ({ signal }) => {
      const s = requireOcrScope(
        workspaceId,
        collectionId,
        sourceId,
        revisionId,
        runId,
        "for text review",
      );
      return getTextReview(
        s.workspaceId,
        s.collectionId,
        s.sourceId,
        s.revisionId,
        s.runId,
        version,
        { signal },
      );
    },
    enabled,
    staleTime: 30_000,
  });
}

export function useTextReviewChecksQuery(
  workspaceId?: string | null,
  collectionId?: string | null,
  sourceId?: string | null,
  revisionId?: string | null,
  runId?: string | null,
  version?: number,
  options?: {
    shouldPoll?: (checks: DetectionResponse[] | undefined) => boolean | number;
  },
) {
  const enabled = Boolean(
    workspaceId && collectionId && sourceId && revisionId && runId,
  );
  return useQuery({
    queryKey: enabled
      ? ocrReviewKeys.checks(
          workspaceId as string,
          collectionId as string,
          sourceId as string,
          revisionId as string,
          runId as string,
          version,
        )
      : [...ocrReviewKeys.all, "checks", "empty"],
    queryFn: ({ signal }) => {
      const s = requireOcrScope(
        workspaceId,
        collectionId,
        sourceId,
        revisionId,
        runId,
        "for text review checks",
      );
      return listTextReviewChecks(
        s.workspaceId,
        s.collectionId,
        s.sourceId,
        s.revisionId,
        s.runId,
        version,
        { signal },
      );
    },
    enabled,
    staleTime: 2_000,
    refetchInterval: (query) => {
      const next = options?.shouldPoll?.(query.state.data);
      if (typeof next === "number") return next;
      return next ? 2500 : false;
    },
  });
}

export function useSpellingStatusQuery(
  workspaceId: string | null | undefined,
  collectionId: string,
  sourceId: string,
  revisionId: string,
  runId: string,
  version: number,
  isPreparing: boolean,
  awaitingStart = false,
) {
  return useQuery({
    queryKey: ocrReviewKeys.spellingSummary(
      workspaceId,
      collectionId,
      sourceId,
      revisionId,
      runId,
      version,
    ),
    queryFn: ({ signal }) => {
      if (!workspaceId)
        throw new Error("Missing workspace for spelling status");
      return getSpellingStatus(
        workspaceId,
        collectionId,
        sourceId,
        revisionId,
        runId,
        version,
        { signal },
      );
    },
    enabled: Boolean(
      workspaceId && collectionId && sourceId && revisionId && runId,
    ),
    staleTime: 2_000,
    refetchInterval: (query) => {
      if (awaitingStart) return 1000;
      const status = query.state.data;
      if (status?.running) return 2500;
      if (isPreparing && !status?.check) return 2000;
      return false;
    },
  });
}

export function useSaveTextReviewMutation(
  workspaceId?: string | null,
  collectionId?: string | null,
  sourceId?: string | null,
  revisionId?: string | null,
  runId?: string | null,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      body,
      idempotencyKey,
    }: {
      body: SaveReview;
      idempotencyKey: string;
    }) => {
      const s = requireOcrScope(
        workspaceId,
        collectionId,
        sourceId,
        revisionId,
        runId,
        "to save text review",
      );
      return saveTextReview(
        s.workspaceId,
        s.collectionId,
        s.sourceId,
        s.revisionId,
        s.runId,
        body,
        idempotencyKey,
      );
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ocrReviewKeys.all });
    },
  });
}

export function useCancelTextReviewMutation(
  workspaceId?: string | null,
  collectionId?: string | null,
  sourceId?: string | null,
  revisionId?: string | null,
  runId?: string | null,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: CancelReviewRequest) => {
      const s = requireOcrScope(
        workspaceId,
        collectionId,
        sourceId,
        revisionId,
        runId,
        "to cancel text review",
      );
      return cancelTextReview(
        s.workspaceId,
        s.collectionId,
        s.sourceId,
        s.revisionId,
        s.runId,
        body,
      );
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ocrReviewKeys.all });
      void queryClient.invalidateQueries({ queryKey: knowledgeKeys.all });
    },
  });
}

export function useRerunTextReviewMutation(
  workspaceId?: string | null,
  collectionId?: string | null,
  sourceId?: string | null,
  revisionId?: string | null,
  runId?: string | null,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: RerunReviewRequest) => {
      const s = requireOcrScope(
        workspaceId,
        collectionId,
        sourceId,
        revisionId,
        runId,
        "to rerun text review",
      );
      return rerunTextReview(
        s.workspaceId,
        s.collectionId,
        s.sourceId,
        s.revisionId,
        s.runId,
        body,
      );
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ocrReviewKeys.all });
      void queryClient.invalidateQueries({ queryKey: knowledgeKeys.all });
    },
  });
}

function storeUpdatedCheck(
  queryClient: QueryClient,
  scope: OcrScope,
  updated: DetectionResponse,
) {
  queryClient.setQueriesData<DetectionResponse[]>(
    {
      queryKey: ocrReviewKeys.checksAll(
        scope.workspaceId,
        scope.collectionId,
        scope.sourceId,
        scope.revisionId,
        scope.runId,
      ),
    },
    (checks) =>
      checks?.map((check) => (check.id === updated.id ? updated : check)),
  );
  void queryClient.invalidateQueries({
    queryKey: ocrReviewKeys.spellingSummary(
      scope.workspaceId,
      scope.collectionId,
      scope.sourceId,
      scope.revisionId,
      scope.runId,
    ),
  });
}

export function useSetTextReviewDispositionMutation(
  workspaceId?: string | null,
  collectionId?: string | null,
  sourceId?: string | null,
  revisionId?: string | null,
  runId?: string | null,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      checkId,
      body,
    }: {
      checkId: string;
      body: SpellingDisposition;
    }) => {
      const s = requireOcrScope(
        workspaceId,
        collectionId,
        sourceId,
        revisionId,
        runId,
        "to set a spelling disposition",
      );
      return setTextReviewDisposition(
        s.workspaceId,
        s.collectionId,
        s.sourceId,
        s.revisionId,
        s.runId,
        checkId,
        body,
      );
    },
    onSuccess: (updated) => {
      if (!workspaceId || !collectionId || !sourceId || !revisionId || !runId) {
        return;
      }
      storeUpdatedCheck(
        queryClient,
        { workspaceId, collectionId, sourceId, revisionId, runId },
        updated,
      );
    },
  });
}

export function useBulkIgnoreTextReviewSuggestionsMutation(
  workspaceId?: string | null,
  collectionId?: string | null,
  sourceId?: string | null,
  revisionId?: string | null,
  runId?: string | null,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      checkId,
      body,
    }: {
      checkId: string;
      body: SpellingDispositionBatch;
    }) => {
      const s = requireOcrScope(
        workspaceId,
        collectionId,
        sourceId,
        revisionId,
        runId,
        "to ignore spelling suggestions",
      );
      return bulkIgnoreTextReviewSuggestions(
        s.workspaceId,
        s.collectionId,
        s.sourceId,
        s.revisionId,
        s.runId,
        checkId,
        body,
      );
    },
    onSuccess: (updated) => {
      if (!workspaceId || !collectionId || !sourceId || !revisionId || !runId) {
        return;
      }
      storeUpdatedCheck(
        queryClient,
        { workspaceId, collectionId, sourceId, revisionId, runId },
        updated,
      );
    },
  });
}

export function useAcknowledgeOcrWarningsMutation(
  workspaceId?: string | null,
  collectionId?: string | null,
  sourceId?: string | null,
  revisionId?: string | null,
  runId?: string | null,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: { reason: string }) => {
      const s = requireOcrScope(
        workspaceId,
        collectionId,
        sourceId,
        revisionId,
        runId,
        "to acknowledge OCR warnings",
      );
      return acknowledgeOcrWarnings(
        s.workspaceId,
        s.collectionId,
        s.sourceId,
        s.revisionId,
        s.runId,
        body,
      );
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ocrReviewKeys.all });
    },
  });
}

export function useImportOcrBundleMutation(
  workspaceId?: string | null,
  collectionId?: string | null,
  sourceId?: string | null,
  revisionId?: string | null,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (params: { file: File; idempotencyKey?: string }) => {
      if (!workspaceId || !collectionId || !sourceId || !revisionId) {
        throw new Error("Thiếu thông tin tài liệu để nhập gói OCR.");
      }
      return importOcrBundle(
        workspaceId,
        collectionId,
        sourceId,
        revisionId,
        params.file,
        params.idempotencyKey,
      );
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ocrReviewKeys.all });
      if (workspaceId && collectionId && sourceId) {
        void queryClient.invalidateQueries({
          queryKey: knowledgeKeys.sourceSummary(
            workspaceId,
            collectionId,
            sourceId,
          ),
        });
        void queryClient.invalidateQueries({
          queryKey: knowledgeKeys.source(workspaceId, collectionId, sourceId),
        });
      }
    },
  });
}
