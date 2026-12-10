export interface SystemResetRequest {
  confirm_phrase: string;
  seed_workspace?: boolean;
  seed_modelops?: boolean;
  seed_assistant?: boolean;
}

export interface SystemResetResponse {
  success: boolean;
  message: string;
  workspace_id?: string | null;
  assistant_id?: string | null;
  stats: {
    tables_truncated?: number;
    qdrant_collections_deleted?: number;
    blob_objects_purged?: number;
    redis_keys_cleared?: number;
    workspace_code?: string;
    workspace_name?: string;
    collection_id?: string;
    assistant_id?: string;
    publication_slug?: string;
    modelops_defaults?: Record<string, string>;
    [key: string]: unknown;
  };
}

export interface OperationJobDiagnosticsUsage {
  id?: string;
  provider_id?: string;
  model_name?: string;
  capability?: string;
  status?: string;
  reserved_tokens?: number | null;
  total_tokens?: number | null;
  created_at?: string | null;
}

export interface OperationJobDiagnostics {
  provider_id?: string;
  provider_name?: string;
  provider_type?: string;
  model_name?: string;
  model?: string;
  engine?: string;
  worker_id?: string;
  error_detail?: string;
  warning_code?: string;
  ocr_run_id?: string;
  text_version?: number;
  pass_number?: number;
  total_passes?: number;
  pass_name?: string;
  scope?: string;
  automatic_document?: boolean;
  batch_group_id?: string;
  parent_run_id?: string;
  checked_units?: number;
  total_units?: number;
  suggestions_count?: number;
  withheld_count?: number;
  rejected_count?: number;
  latency_ms?: number;
  pages_failed?: number;
  failed_pages?: Array<{
    page: number;
    status: string;
    error_code?: string | null;
  }>;
  segments_by_status?: Record<string, number>;
  failed_segments?: Array<{
    segment_index: number;
    status: string;
    error_code?: string | null;
    attempts?: number;
  }>;
  batches_total?: number;
  batches_by_status?: Record<string, number>;
  failed_batches?: Array<{
    id: string;
    status: string;
    error_code?: string | null;
    model_name?: string | null;
    units?: number;
  }>;
  model_usage?: OperationJobDiagnosticsUsage;
  [key: string]: unknown;
}

export interface OperationHealthSummary {
  queued: number;
  running: number;
  failed_24h: number;
  uncertain_24h: number;
  stuck_leases: number;
  observed_at: string;
}

export interface OperationsSummaryResponse {
  jobs?: Array<{ kind: string; status: string; count: number }>;
  health?: OperationHealthSummary;
  usage?: Array<Record<string, unknown>>;
}

export interface ClearOperationsLogsResponse {
  cleared_at: string;
  cleared_jobs: number;
  cleared_streams: number;
}

export type JobLogLevel = "info" | "success" | "warn" | "error";

export interface JobLogEntry {
  id: string;
  ts: string;
  level: JobLogLevel;
  step?: string | null;
  message: string;
  meta?: Record<string, unknown>;
}

export interface JobLogsSnapshotResponse {
  job_id: string;
  kind: string;
  status: string;
  raw_status?: string;
  progress_done?: number | null;
  progress_total?: number | null;
  error_code?: string | null;
  live: boolean;
  source: "redis" | "fallback";
  entries: JobLogEntry[];
  last_id?: string | null;
}

export interface OperationJobItem {
  id: string;
  kind: "ocr" | "index" | "compiler" | "spelling" | "backup" | string;
  workspace_id: string;
  collection_id?: string | null;
  source_id?: string | null;
  revision_id?: string | null;
  compilation_run_id?: string | null;
  status: "queued" | "running" | "completed" | "failed" | string;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  lease_expires_at?: string | null;
  progress_done?: number | null;
  progress_total?: number | null;
  usage_tokens?: number | null;
  attempts?: number | null;
  provider_id?: string | null;
  error_code?: string | null;
  target_name?: string | null;
  collection_name?: string | null;
  turn_no?: number | null;
  question?: string | null;
  answer_text?: string | null;
  answer_status?: string | null;
  sources_count?: number | null;
  recovery_allowed?: boolean;
  recovery_reason?: string;
  detail_summary?: string | null;
  group_key?: string | null;
  spelling_group_id?: string | null;
  pass_number?: number | null;
  total_passes?: number | null;
  suggestions_count?: number | null;
  passes?: OperationJobItem[] | null;
  diagnostics?: OperationJobDiagnostics | null;
}

export interface OperationJobGroup {
  group_key: string;
  group_kind: "source" | "collection" | "conversation" | "backup" | "other";
  title: string;
  collection_id?: string | null;
  collection_name?: string | null;
  source_id?: string | null;
  status: string;
  latest_kind: OperationJobItem["kind"];
  latest_error_code?: string | null;
  latest_at: string;
  step_count: number;
  raw_job_count: number;
  active_count: number;
  failed_count: number;
  steps: OperationJobItem[];
}

export interface OperationJobGroupListResponse {
  items: OperationJobGroup[];
  total: number;
  total_jobs: number;
  limit: number;
  offset: number;
}

export interface OperationActionView {
  id: string;
  workspace_id: string;
  kind: string;
  job_id: string;
  action: string;
  reason: string;
  preview_sha256: string;
  status: string;
  expires_at: string;
  dispatched_at?: string | null;
}

export interface OperationJobListResponse {
  items: OperationJobItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface WorkspaceBackupItem {
  id: string;
  workspace_id: string;
  status: "queued" | "running" | "completed" | "failed" | string;
  created_at: string;
  finished_at?: string | null;
  retain_until?: string | null;
  sha256?: string | null;
  size_bytes?: number | null;
  error_code?: string | null;
}

export interface WorkspaceBackupListResponse {
  items: WorkspaceBackupItem[];
  total: number;
  limit: number;
  offset: number;
}

export type SystemBackupTarget = "all" | "postgres" | "qdrant" | "storage";

export interface SystemBackupExportJobStatus {
  job_id: string;
  target: SystemBackupTarget;
  status: "running" | "completed" | "failed";
  percent: number;
  stage: string;
  message: string;
  detail?: Record<string, unknown>;
  filename?: string | null;
  bundle_size_bytes?: number | null;
  bundle_sha256?: string | null;
  error?: string | null;
  created_at: string;
  finished_at?: string | null;
}

export interface SystemBackupRestoreJobStatus {
  job_id: string;
  target: SystemBackupTarget;
  confirm: boolean;
  status: "running" | "completed" | "failed";
  percent: number;
  stage: string;
  message: string;
  detail?: Record<string, unknown>;
  report?: SystemBackupRestoreReport | null;
  error?: string | null;
  created_at: string;
  finished_at?: string | null;
}

export interface SystemBackupRestoreReport {
  status: "verified" | "restored";
  format:
    | "system_bundle_tar_gz"
    | "postgres_native_tar_gz"
    | "pg_dump_custom"
    | string;
  backup_id: string;
  created_at?: string | null;
  alembic_head?: string | null;
  postgres_tables?: number | null;
  postgres_rows?: number | null;
  qdrant_collections: string[];
  storage_objects?: number | null;
  storage_bytes?: number | null;
  total_bytes: number;
  sha256: string;
  targets?: {
    postgres?: {
      status?: string;
      tool?: string;
      table_count?: number;
      total_rows_restored?: number;
      size_bytes?: number;
    };
    qdrant?: Array<{
      collection: string;
      status: string;
      points_count?: number | null;
    }>;
    storage?: {
      status?: string;
      tool?: string;
      object_count?: number;
      total_bytes?: number;
    };
  };
}
