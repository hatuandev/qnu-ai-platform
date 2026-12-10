import type { BlobResponse } from "../client";
import { v1Client } from "../v1-client";
import { operationsPaths } from "./endpoints";
import type {
  ClearOperationsLogsResponse,
  JobLogsSnapshotResponse,
  OperationActionView,
  OperationJobGroupListResponse,
  OperationJobItem,
  OperationJobListResponse,
  OperationsSummaryResponse,
  SystemBackupExportJobStatus,
  SystemBackupRestoreJobStatus,
  SystemBackupRestoreReport,
  SystemBackupTarget,
  SystemResetRequest,
  SystemResetResponse,
  WorkspaceBackupItem,
  WorkspaceBackupListResponse,
} from "./types";

export function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function createWorkspaceBackup(
  workspaceId: string,
  options?: { retention_days?: number | null; idempotencyKey?: string },
): Promise<WorkspaceBackupItem> {
  const key =
    options?.idempotencyKey ??
    `bak-ui-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  return v1Client.post<WorkspaceBackupItem>(
    operationsPaths.backups(workspaceId),
    { retention_days: options?.retention_days ?? 30 },
    { idempotencyKey: key },
  );
}

export async function getWorkspaceBackup(
  workspaceId: string,
  backupId: string,
): Promise<WorkspaceBackupItem> {
  return v1Client.get<WorkspaceBackupItem>(
    operationsPaths.backup(workspaceId, backupId),
  );
}

export async function downloadWorkspaceBackup(
  workspaceId: string,
  backupId: string,
): Promise<BlobResponse> {
  const result = await v1Client.requestBlob(
    operationsPaths.backupDownload(workspaceId, backupId),
    { timeoutMs: 180_000 },
  );
  triggerBlobDownload(result.blob, result.fileName || `${backupId}.zip`);
  return result;
}

export async function startSystemBackupExportJob(
  target: SystemBackupTarget = "all",
): Promise<SystemBackupExportJobStatus> {
  return v1Client.request<SystemBackupExportJobStatus>(
    operationsPaths.systemBackupExportJobs(),
    {
      method: "POST",
      searchParams: { target },
      timeoutMs: 30_000,
    },
  );
}

export async function getSystemBackupExportJob(
  jobId: string,
  options?: { signal?: AbortSignal },
): Promise<SystemBackupExportJobStatus> {
  return v1Client.get<SystemBackupExportJobStatus>(
    operationsPaths.systemBackupExportJob(jobId),
    { signal: options?.signal },
  );
}

export async function downloadSystemBackupExportJob(
  jobId: string,
  fallbackFilename?: string | null,
): Promise<BlobResponse> {
  const result = await v1Client.request<BlobResponse>(
    operationsPaths.systemBackupExportJobDownload(jobId),
    {
      method: "GET",
      responseType: "blob",
      timeoutMs: 600_000,
    },
  );
  triggerBlobDownload(
    result.blob,
    result.fileName ||
      fallbackFilename ||
      `qnu-system-backup-${Date.now()}.tar.gz`,
  );
  return result;
}

export async function exportSystemBackup(
  target: SystemBackupTarget = "all",
): Promise<BlobResponse> {
  const result = await v1Client.request<BlobResponse>(
    operationsPaths.systemBackupExport(),
    {
      method: "POST",
      searchParams: { target },
      responseType: "blob",
      timeoutMs: 600_000,
    },
  );
  triggerBlobDownload(
    result.blob,
    result.fileName || `qnu-system-backup-${Date.now()}.tar.gz`,
  );
  return result;
}

export async function startSystemBackupRestoreJob(
  file: File,
  options: { target?: SystemBackupTarget; confirm?: boolean } = {},
): Promise<SystemBackupRestoreJobStatus> {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("target", options.target ?? "all");
  formData.append("confirm", options.confirm ? "true" : "false");
  return v1Client.upload<SystemBackupRestoreJobStatus>(
    operationsPaths.systemBackupRestoreJobs(),
    formData,
    { timeoutMs: 600_000 },
  );
}

export async function getSystemBackupRestoreJob(
  jobId: string,
  options?: { signal?: AbortSignal },
): Promise<SystemBackupRestoreJobStatus> {
  return v1Client.get<SystemBackupRestoreJobStatus>(
    operationsPaths.systemBackupRestoreJob(jobId),
    { signal: options?.signal },
  );
}

export async function restoreSystemBackup(
  file: File,
  options?: { target?: SystemBackupTarget; confirm?: boolean },
): Promise<SystemBackupRestoreReport> {
  const formData = new FormData();
  formData.append("file", file, file.name);
  formData.append("target", options?.target ?? "all");
  formData.append("confirm", options?.confirm ? "true" : "false");
  return v1Client.upload<SystemBackupRestoreReport>(
    operationsPaths.systemBackupRestore(),
    formData,
    { timeoutMs: 600_000 },
  );
}

export async function systemResetAndSeed(
  payload: SystemResetRequest,
): Promise<SystemResetResponse> {
  return v1Client.post<SystemResetResponse>(
    operationsPaths.systemResetAndSeed(),
    payload,
    { timeoutMs: 120_000 },
  );
}

export async function listOperationsJobs(
  workspaceId: string,
  params?: {
    kind?: string;
    status?: string;
    collection_id?: string;
    q?: string;
    created_from?: string;
    created_to?: string;
    limit?: number;
    offset?: number;
  },
  options?: { signal?: AbortSignal },
): Promise<OperationJobListResponse> {
  const queryParams = new URLSearchParams();
  if (params?.kind) queryParams.set("kind", params.kind);
  if (params?.status) queryParams.set("status", params.status);
  if (params?.collection_id)
    queryParams.set("collection_id", params.collection_id);
  if (params?.q) queryParams.set("q", params.q);
  if (params?.created_from)
    queryParams.set("created_from", params.created_from);
  if (params?.created_to) queryParams.set("created_to", params.created_to);
  if (params?.limit !== undefined)
    queryParams.set("limit", String(params.limit));
  if (params?.offset !== undefined)
    queryParams.set("offset", String(params.offset));

  const qs = queryParams.toString();
  const url = `${operationsPaths.jobs(workspaceId)}${qs ? `?${qs}` : ""}`;
  return v1Client.get<OperationJobListResponse>(url, {
    signal: options?.signal,
  });
}

export async function listOperationsGroupedJobs(
  workspaceId: string,
  params?: {
    kind?: string;
    status?: string;
    collection_id?: string;
    q?: string;
    created_from?: string;
    created_to?: string;
    limit?: number;
    offset?: number;
  },
  options?: { signal?: AbortSignal },
): Promise<OperationJobGroupListResponse> {
  const queryParams = new URLSearchParams();
  if (params?.kind) queryParams.set("kind", params.kind);
  if (params?.status) queryParams.set("status", params.status);
  if (params?.collection_id)
    queryParams.set("collection_id", params.collection_id);
  if (params?.q) queryParams.set("q", params.q);
  if (params?.created_from)
    queryParams.set("created_from", params.created_from);
  if (params?.created_to) queryParams.set("created_to", params.created_to);
  if (params?.limit !== undefined)
    queryParams.set("limit", String(params.limit));
  if (params?.offset !== undefined)
    queryParams.set("offset", String(params.offset));

  const qs = queryParams.toString();
  const url = `${operationsPaths.jobsGrouped(workspaceId)}${qs ? `?${qs}` : ""}`;
  return v1Client.get<OperationJobGroupListResponse>(url, {
    signal: options?.signal,
  });
}

export async function downloadOperationsJobsLog(
  workspaceId: string,
  params?: {
    format?: "log" | "csv" | "json";
    kind?: string;
    status?: string;
    collection_id?: string;
    q?: string;
    created_from?: string;
    created_to?: string;
    limit?: number;
  },
): Promise<BlobResponse> {
  const queryParams = new URLSearchParams();
  const fmt = params?.format ?? "log";
  queryParams.set("format", fmt);
  if (params?.kind) queryParams.set("kind", params.kind);
  if (params?.status) queryParams.set("status", params.status);
  if (params?.collection_id)
    queryParams.set("collection_id", params.collection_id);
  if (params?.q) queryParams.set("q", params.q);
  if (params?.created_from)
    queryParams.set("created_from", params.created_from);
  if (params?.created_to) queryParams.set("created_to", params.created_to);
  if (params?.limit !== undefined)
    queryParams.set("limit", String(params.limit));

  const url = `${operationsPaths.jobsExport(workspaceId)}?${queryParams.toString()}`;
  const result = await v1Client.requestBlob(url, { timeoutMs: 60_000 });
  triggerBlobDownload(
    result.blob,
    result.fileName || `qnu-operations-log.${fmt}`,
  );
  return result;
}

export async function downloadSingleJobLog(
  workspaceId: string,
  kind: string,
  jobId: string,
  format: "log" | "agent" = "log",
): Promise<BlobResponse> {
  const path = `${operationsPaths.jobLog(workspaceId, kind, jobId)}?format=${format}`;
  const result = await v1Client.requestBlob(path, { timeoutMs: 60_000 });
  const defaultName =
    format === "agent"
      ? `qnu-agent-log-${kind}-${jobId}.md`
      : `qnu-job-${kind}-${jobId}.log`;
  triggerBlobDownload(result.blob, result.fileName || defaultName);
  return result;
}

export async function getJobLogsSnapshot(
  workspaceId: string,
  kind: string,
  jobId: string,
  options?: { afterId?: string | null; signal?: AbortSignal },
): Promise<JobLogsSnapshotResponse> {
  const qs = options?.afterId
    ? `?after_id=${encodeURIComponent(options.afterId)}`
    : "";
  return v1Client.get<JobLogsSnapshotResponse>(
    `${operationsPaths.jobLogs(workspaceId, kind, jobId)}${qs}`,
    { signal: options?.signal },
  );
}

export function streamJobLogs(
  workspaceId: string,
  kind: string,
  jobId: string,
  options: {
    signal?: AbortSignal;
    onEvent: (event: string, data: unknown) => void;
  },
): Promise<void> {
  return v1Client.streamGet(
    operationsPaths.jobLogsStream(workspaceId, kind, jobId),
    options,
  );
}

export async function getOperationJobDetail(
  workspaceId: string,
  kind: string,
  jobId: string,
  options?: { signal?: AbortSignal },
): Promise<OperationJobItem> {
  return v1Client.get<OperationJobItem>(
    operationsPaths.job(workspaceId, kind, jobId),
    { signal: options?.signal },
  );
}

export async function previewJobRecovery(
  workspaceId: string,
  kind: string,
  jobId: string,
  reason: string,
): Promise<OperationActionView> {
  return v1Client.post<OperationActionView>(
    operationsPaths.recoveryPreview(workspaceId, kind, jobId),
    { reason },
  );
}

export async function acceptOperationAction(
  workspaceId: string,
  previewId: string,
  previewSha256: string,
): Promise<OperationActionView> {
  const idempotencyKey = `act-ui-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  return v1Client.post<OperationActionView>(
    operationsPaths.actions(workspaceId),
    { preview_id: previewId, preview_sha256: previewSha256 },
    { idempotencyKey },
  );
}

export async function getOperationsSummary(
  workspaceId: string,
  options?: { signal?: AbortSignal },
): Promise<OperationsSummaryResponse> {
  return v1Client.get<OperationsSummaryResponse>(
    operationsPaths.summary(workspaceId),
    {
      signal: options?.signal,
    },
  );
}

export async function listWorkspaceBackups(
  workspaceId: string,
  params?: { limit?: number; offset?: number },
  options?: { signal?: AbortSignal },
): Promise<WorkspaceBackupListResponse> {
  const queryParams = new URLSearchParams();
  if (params?.limit !== undefined)
    queryParams.set("limit", String(params.limit));
  if (params?.offset !== undefined)
    queryParams.set("offset", String(params.offset));

  const qs = queryParams.toString();
  const url = `${operationsPaths.backups(workspaceId)}${qs ? `?${qs}` : ""}`;
  return v1Client.get<WorkspaceBackupListResponse>(url, {
    signal: options?.signal,
  });
}

export type JobArtifactFormat = "markdown" | "json";

export interface JobArtifactPayload {
  text: string;
  sizeBytes: number;
  filename: string;
  blob: Blob;
}

export function canInspectJobArtifacts(job: OperationJobItem): boolean {
  if (job.kind === "ocr") {
    return Boolean(job.collection_id && job.source_id && job.revision_id);
  }
  if (job.kind === "compiler") {
    return Boolean(job.collection_id);
  }
  return false;
}

export async function fetchJobArtifact(
  workspaceId: string,
  job: OperationJobItem,
  format: JobArtifactFormat,
  options?: { signal?: AbortSignal },
): Promise<JobArtifactPayload> {
  let path: string;
  let fallbackName: string;
  if (job.kind === "ocr") {
    if (!job.collection_id || !job.source_id || !job.revision_id) {
      throw new Error(
        "Thiếu thông tin phiên bản tài liệu để đọc artifact OCR.",
      );
    }
    const base = `/workspaces/${workspaceId}/collections/${job.collection_id}/sources/${job.source_id}/revisions/${job.revision_id}/processing-runs/${job.id}`;
    path = format === "markdown" ? `${base}/markdown` : `${base}/document`;
    fallbackName = `${job.id}.${format === "markdown" ? "md" : "json"}`;
  } else if (job.kind === "compiler") {
    if (!job.collection_id) {
      throw new Error(
        "Thiếu thông tin kho tri thức để đọc artifact biên dịch.",
      );
    }
    const base = `/workspaces/${workspaceId}/collections/${job.collection_id}/compilation-runs/${job.id}`;
    path = format === "markdown" ? `${base}/markdown` : `${base}/draft.json`;
    fallbackName = `${job.id}.${format === "markdown" ? "md" : "json"}`;
  } else {
    throw new Error("Loại tác vụ này không có artifact Markdown/JSON.");
  }

  const res = await v1Client.requestBlob(path, {
    signal: options?.signal,
    timeoutMs: 60_000,
  });
  const text = await res.blob.text();
  return {
    text,
    sizeBytes: res.blob.size,
    filename: res.fileName || fallbackName,
    blob: res.blob,
  };
}

export async function clearOperationsJobsLog(
  workspaceId: string,
): Promise<ClearOperationsLogsResponse> {
  return v1Client.post<ClearOperationsLogsResponse>(
    operationsPaths.jobsClear(workspaceId),
    {},
  );
}
