import type { BlobResponse } from "../client";
import { v1Client } from "../v1-client";
import { ocrPaths } from "./endpoints";

export type BundleImportResponse = {
  run: {
    id: string;
    generation: number;
    status: string;
    pages_total: number | null;
    pages_done: number;
  };
  imported_reviewed_text: boolean;
  text_version: number;
  spelling_reviewed: boolean;
  images_imported: number;
  bundle_sha256: string;
};

export function downloadOcrBundle(
  workspaceId: string,
  collectionId: string,
  sourceId: string,
  revisionId: string,
  runId: string,
  options?: { includeImages?: boolean; signal?: AbortSignal },
): Promise<BlobResponse> {
  return v1Client.requestBlob(
    ocrPaths.bundle(
      workspaceId,
      collectionId,
      sourceId,
      revisionId,
      runId,
      options?.includeImages ?? false,
    ),
    { signal: options?.signal },
  );
}

export function importOcrBundle(
  workspaceId: string,
  collectionId: string,
  sourceId: string,
  revisionId: string,
  file: File,
  idempotencyKey?: string,
  options?: { signal?: AbortSignal },
): Promise<BundleImportResponse> {
  const formData = new FormData();
  formData.append("file", file);
  return v1Client.upload<BundleImportResponse>(
    ocrPaths.importBundle(workspaceId, collectionId, sourceId, revisionId),
    formData,
    {
      idempotencyKey,
      signal: options?.signal,
      timeoutMs: 180_000,
    },
  );
}

export type ProcessingProgressResponse = {
  id: string;
  status: string;
  pages_total: number | null;
  pages_done: number;
  pagination: "page" | "document";
};

export type WarningsAcknowledgement = {
  fingerprint: string;
  by: string;
  at: string;
  reason: string;
  images_failed: number;
};

export type WarningsAckResponse = {
  run: ProcessingProgressResponse;
  acknowledged: WarningsAcknowledgement;
  created: boolean;
};

export function acknowledgeOcrWarnings(
  workspaceId: string,
  collectionId: string,
  sourceId: string,
  revisionId: string,
  runId: string,
  body: { reason: string },
  options?: { signal?: AbortSignal },
) {
  return v1Client.post<WarningsAckResponse>(
    ocrPaths.acknowledgeWarnings(
      workspaceId,
      collectionId,
      sourceId,
      revisionId,
      runId,
    ),
    body,
    options,
  );
}

// ---------------------------------------------------------------------------
// Text Review / Spelling Contracts
// ---------------------------------------------------------------------------

export type TextUnit = {
  evidence_id: string;
  page: number;
  kind: string;
  text: string;
  original_text: string;
  bbox: Record<string, unknown>;
  row?: number | null;
  column?: number | null;
};

export type ImageOcrFailure = {
  image_asset_no: number;
  page: number;
  bbox: number[] | null;
  error_code: string;
  attempts: number;
};

export type ReviewDocument = {
  run_id: string;
  version: number;
  version_id: string | null;
  canonical_sha256: string;
  original_sha256: string;
  markdown_sha256: string;
  units: TextUnit[];
  saved_at?: string | null;
  image_ocr_failures: ImageOcrFailure[];
  image_ocr_acknowledged: boolean;
};

export type TextChange = {
  evidence_id: string;
  before: string;
  after: string;
  spelling_edits?: { start: number; end: number; replacement: string }[];
  allow_delete?: boolean;
};

export type SaveReview = {
  expected_version: number;
  expected_sha256: string;
  changes: TextChange[];
  review_check_id?: string | null;
};

export type Suggestion = {
  evidence_id: string;
  start: number;
  end: number;
  original: string;
  replacement: string;
  reason: string;
  context_before?: string | null;
  context_after?: string | null;
  review_reason?: string | null;
  pass_number?: number;
};

export type IgnoredSuggestion = {
  evidence_id: string;
  start: number;
  end: number;
};

export type SpellingDisposition = IgnoredSuggestion & {
  ignored: boolean;
};

export type SpellingDispositionBatch = {
  suggestions: IgnoredSuggestion[];
};

export type VisualVerificationSummary = {
  status?: "running" | "completed" | "deferred" | "skipped" | string;
  reason?: string | null;
  stage?: "preparing" | "reading" | "deciding" | string | null;
  selected?: number | null;
  crops_total?: number | null;
  done_count?: number | null;
  read_count?: number | null;
  candidate_count?: number | null;
  promoted_count?: number | null;
  skipped_count?: number | null;
  remaining_count?: number | null;
  ocr_provider_id?: string | null;
  model_name?: string | null;
  fallback_trace?: {
    from_provider_id?: string | null;
    to_provider_id?: string | null;
    reason?: string | null;
    at_crop?: number | null;
  }[];
};

export type DetectionResponse = {
  id: string;
  status:
    | "running"
    | "completed"
    | "failed"
    | "uncertain"
    | "cancelled"
    | string;
  version: number;
  canonical_sha256: string;
  suggestions: Suggestion[];
  withheld_suggestions?: Suggestion[];
  rejected_suggestions?: {
    evidence_id: string | null;
    reason: string;
    start?: number | null;
    end?: number | null;
  }[];
  ignored_suggestions?: IgnoredSuggestion[];
  checked_evidence_ids: string[];
  total_evidence_count?: number | null;
  scope?: "full" | "selected" | "skipped";
  error_code?: string | null;
  usage_id?: string | null;
  created_at: string;
  reviewed_at?: string | null;
  reviewed_version?: number | null;
  reviewed_sha256?: string | null;
  reviewed_by?: string | null;
  pass_number?: number;
  total_passes?: number;
  pass_name?: string;
  parent_run_id?: string | null;
  batch_group_id?: string | null;
  visual_verification?: VisualVerificationSummary | null;
};

export type SpellingStatusSummary = {
  running: boolean;
  pass_number?: number | null;
  total_passes?: number | null;
  pass_name?: string | null;
  check: {
    status: string;
    reviewed_at: string | null;
    checked_count: number;
    total_evidence_count: number | null;
    pending_count: number;
    ignored_count: number;
    scope?: "full" | "selected" | "skipped";
    pass_number?: number;
    total_passes?: number;
    pass_name?: string;
    visual_verification?: VisualVerificationSummary | null;
  } | null;
};

export type CancelReviewRequest = {
  version: number;
};

export type RerunReviewRequest = {
  version: number;
  retry?: boolean;
  force?: boolean;
  cancel_running?: boolean;
};

export type RerunReviewResponse = {
  run_id: string;
  version: number;
  status: string;
};

export function getTextReview(
  workspaceId: string,
  collectionId: string,
  sourceId: string,
  revisionId: string,
  runId: string,
  version?: number,
  options?: { signal?: AbortSignal },
) {
  const query = version !== undefined ? `?version=${version}` : "";
  return v1Client.get<ReviewDocument>(
    `${ocrPaths.textReview(workspaceId, collectionId, sourceId, revisionId, runId)}${query}`,
    options,
  );
}

export function saveTextReview(
  workspaceId: string,
  collectionId: string,
  sourceId: string,
  revisionId: string,
  runId: string,
  body: SaveReview,
  idempotencyKey: string,
  options?: { signal?: AbortSignal },
) {
  return v1Client.post<ReviewDocument>(
    ocrPaths.textReview(workspaceId, collectionId, sourceId, revisionId, runId),
    body,
    {
      ...options,
      headers: {
        "idempotency-key": idempotencyKey,
      },
    },
  );
}

export function listTextReviewChecks(
  workspaceId: string,
  collectionId: string,
  sourceId: string,
  revisionId: string,
  runId: string,
  version?: number,
  options?: { signal?: AbortSignal },
) {
  const query = version !== undefined ? `?version=${version}` : "";
  return v1Client.get<DetectionResponse[]>(
    `${ocrPaths.textReviewChecks(workspaceId, collectionId, sourceId, revisionId, runId)}${query}`,
    options,
  );
}

export function getSpellingStatus(
  workspaceId: string,
  collectionId: string,
  sourceId: string,
  revisionId: string,
  runId: string,
  version: number,
  options?: { signal?: AbortSignal },
) {
  const checksPath = ocrPaths.textReviewChecks(
    workspaceId,
    collectionId,
    sourceId,
    revisionId,
    runId,
  );
  return v1Client.get<SpellingStatusSummary>(
    `${checksPath}/summary?version=${version}`,
    options,
  );
}

export function setTextReviewDisposition(
  workspaceId: string,
  collectionId: string,
  sourceId: string,
  revisionId: string,
  runId: string,
  checkId: string,
  body: SpellingDisposition,
  options?: { signal?: AbortSignal },
) {
  return v1Client.post<DetectionResponse>(
    ocrPaths.textReviewCheckDispositions(
      workspaceId,
      collectionId,
      sourceId,
      revisionId,
      runId,
      checkId,
    ),
    body,
    options,
  );
}

export function bulkIgnoreTextReviewSuggestions(
  workspaceId: string,
  collectionId: string,
  sourceId: string,
  revisionId: string,
  runId: string,
  checkId: string,
  body: SpellingDispositionBatch,
  options?: { signal?: AbortSignal },
) {
  return v1Client.post<DetectionResponse>(
    ocrPaths.textReviewCheckDispositionsBulk(
      workspaceId,
      collectionId,
      sourceId,
      revisionId,
      runId,
      checkId,
    ),
    body,
    options,
  );
}

export function cancelTextReview(
  workspaceId: string,
  collectionId: string,
  sourceId: string,
  revisionId: string,
  runId: string,
  body: CancelReviewRequest,
  options?: { signal?: AbortSignal },
) {
  return v1Client.post<RerunReviewResponse>(
    ocrPaths.textReviewChecksCancel(
      workspaceId,
      collectionId,
      sourceId,
      revisionId,
      runId,
    ),
    body,
    options,
  );
}

export function rerunTextReview(
  workspaceId: string,
  collectionId: string,
  sourceId: string,
  revisionId: string,
  runId: string,
  body: RerunReviewRequest,
  options?: { signal?: AbortSignal },
) {
  return v1Client.post<RerunReviewResponse>(
    ocrPaths.textReviewChecksRerun(
      workspaceId,
      collectionId,
      sourceId,
      revisionId,
      runId,
    ),
    body,
    options,
  );
}
