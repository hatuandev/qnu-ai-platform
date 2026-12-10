/**
 * TypeScript types for Knowledge domain (Collections, Folders, Sources, Revisions).
 * Matches backend schemas in `backendV1/qnu/domains/knowledge/`.
 */

import type { PreparationIntent } from "../preparation/types";
import type { PageParams } from "../workspaces/types";

// ==========================================
// Collections
// ==========================================

export type CollectionResponse = {
  id: string;
  workspace_id: string;
  name: string;
  description: string | null;
  source_count: number;
  created_by: string | null;
  created_at: string;
  updated_at: string;
};

export type CollectionCreateRequest = {
  name: string;
  description?: string | null;
};

export type CollectionUpdateRequest = {
  name?: string;
  description?: string | null;
};

// ==========================================
// Folders
// ==========================================

export type FolderResponse = {
  id: string;
  workspace_id: string;
  collection_id: string;
  parent_id: string | null;
  name: string;
  source_count: number;
  subfolder_count: number;
  created_by: string;
  created_at: string;
  updated_at: string;
};

export type FolderBreadcrumbItem = {
  id: string;
  name: string;
};

export type FolderDetailResponse = FolderResponse & {
  breadcrumbs: FolderBreadcrumbItem[];
};

export type FolderImpactResponse = {
  folder_id: string;
  folder_name: string;
  subfolder_count: number;
  source_count: number;
  descendant_folder_ids: string[];
};

export type FolderCreateRequest = {
  name: string;
  parent_id?: string | null;
};

export type FolderUpdateRequest = {
  name: string;
};

export type FolderMoveRequest = {
  target_parent_id?: string | null;
};

// ==========================================
// Sources & Revisions
// ==========================================

export type SourceTextVersionRef = {
  id: string;
  version: number;
  canonical_sha256: string;
};

export type ProcessingRunResponse = {
  id: string;
  source_id: string;
  revision_id: string;
  generation: number;
  status:
    | "queued"
    | "running"
    | "completed"
    | "completed_with_warnings"
    | "failed";
  progress?: number | null;
  error_code?: string | null;
  created_at: string;
  finished_at?: string | null;
  latest_text_version?: SourceTextVersionRef | null;
};

export type RevisionResponse = {
  id: string;
  source_id: string;
  revision_no: number;
  file_name: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  created_by: string;
  created_at: string;
};

export type SourceReviewOverview = {
  spelling:
    | "waiting"
    | "running"
    | "failed"
    | "partial"
    | "pending"
    | "skipped"
    | "complete"
    | "selected";
  text_version: number;
  pending_count: number;
  preparation_status: string | null;
  compilation_run_id: string | null;
  compilation_review_status: string | null;
  version_status: string | null;
  can_approve: boolean;
};

export type EffectiveStatus = "active" | "superseded" | "expired";

export type SourceResponse = {
  id: string;
  workspace_id: string;
  collection_id: string;
  folder_id: string | null;
  title: string;
  document_number?: string | null;
  document_number_source?: "manual" | "auto" | null;
  effective_status?: EffectiveStatus;
  superseded_by_note?: string | null;
  status: string;
  revision_count: number;
  current_revision_no: number;
  serving_revision_no: number;
  file_name: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  created_by: string;
  created_at: string;
  updated_at: string;
  processing?: ProcessingRunResponse | null;
  review?: SourceReviewOverview | null;
};

export type SourceUploadResponse = {
  source: SourceResponse;
  revision: RevisionResponse;
  preparation?: PreparationIntent | null;
};

export type SourceMoveRequest = {
  target_folder_id: string | null;
};

export type SourceRenameRequest = {
  title: string;
  document_number?: string | null;
  effective_status?: EffectiveStatus;
  superseded_by_note?: string | null;
};

export type SourceListParams = PageParams & {
  folderId?: string | null;
  allFolders?: boolean;
  statusFilter?:
    | "all"
    | "ready_to_approve"
    | "approved"
    | "published"
    | "processing"
    | "failed";
  spellingFilter?:
    | "all"
    | "needs_review"
    | "incomplete"
    | "running"
    | "clean"
    | "failed";
};

// ==========================================
// Source Summary & Serving
// ==========================================

export type SourceServingState = {
  served_revision_no?: number | null;
  preparing_revision_no?: number | null;
  published_revision_no?: number | null;
  served_version_id?: string | null;
  served_document_id?: string | null;
};

export type SourceActionPermissions = {
  can_stop: boolean;
  can_withdraw: boolean;
  can_update: boolean;
  can_delete: boolean;
};

export type SourcePreparationSummary = {
  intent_id: string;
  status: string;
  step: string;
  error_code?: string | null;
};

export type SourceVersionRef = {
  version_id: string;
  version_no: number;
  state_version: number;
  status: string;
  bundle_sha256: string;
  document_id: string;
  document_title: string;
};

export type SourceDerivation = {
  compilation_run_id: string;
  compilation_generation: number;
  compilation_status: string;
  origin: string;
  ocr_run_id: string;
  ocr_generation: number;
  text_version?: SourceTextVersionRef | null;
  version?: SourceVersionRef | null;
  readiness?: {
    status: string;
    missing_items?: string[];
  } | null;
  is_serving: boolean;
};

export type SourceSummaryResponse = {
  capabilities: {
    can_prepare: boolean;
    can_register: boolean;
    can_approve: boolean;
    can_publish: boolean;
  };
  observed_at: string;
  source_id: string;
  title: string;
  latest_revision_no: number;
  serving_revision_no: number;
  revision: RevisionResponse;
  processing_runs: ProcessingRunResponse[];
  runs_truncated: boolean;
  active_run_id: string | null;
  derivations: SourceDerivation[];
  derivations_truncated: boolean;
  serving: SourceServingState;
  actions: SourceActionPermissions;
  preparation?: SourcePreparationSummary | null;
};
