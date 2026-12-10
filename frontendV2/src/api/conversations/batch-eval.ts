import { triggerBlobDownload } from "@/api/operations/requests";
import { v1Client } from "../v1-client";

export interface BatchEvalPreviewItem {
  index: number;
  code: string;
  group: string;
  question: string;
  reference_answer: string;
}

export interface BatchEvalPreviewResponse {
  filename: string;
  files_count: number;
  total_questions: number;
  max_questions: number;
  detected_columns: Record<string, string>;
  has_reference_answers: boolean;
  preview: BatchEvalPreviewItem[];
}

export type BatchEvalJobStatus =
  | "running"
  | "completed"
  | "cancelled"
  | "failed";

export interface BatchEvalJobResponse {
  job_id: string;
  assistant_id: string;
  assistant_name: string;
  model_label: string;
  source_filename: string;
  status: BatchEvalJobStatus;
  stage: string;
  message: string;
  total: number;
  completed: number;
  percent: number;
  answered: number;
  insufficient: number;
  direct_reply: number;
  errors: number;
  current_question: string;
  include_docs: boolean;
  docs_count: number;
  qa_files_count: number;
  download_ready: boolean;
  zip_filename: string | null;
  error: string | null;
  created_at: string;
  finished_at: string | null;
}

function basePath(workspaceId: string) {
  return `/workspaces/${workspaceId}/conversations/batch-eval`;
}

export async function downloadBatchEvalTemplate(
  workspaceId: string,
): Promise<void> {
  const res = await v1Client.requestBlob(`${basePath(workspaceId)}/template`, {
    timeoutMs: 30_000,
  });
  triggerBlobDownload(res.blob, res.fileName || "mau-kiem-thu-qnu-ai.xlsx");
}

export async function previewBatchEvalFile(
  workspaceId: string,
  file: File,
): Promise<BatchEvalPreviewResponse> {
  const formData = new FormData();
  formData.append("file", file, file.name);
  return v1Client.upload<BatchEvalPreviewResponse>(
    `${basePath(workspaceId)}/preview`,
    formData,
    { timeoutMs: 60_000 },
  );
}

export async function startBatchEvalJob(
  workspaceId: string,
  params: {
    file: File;
    assistantId: string;
    model?: string | null;
    providerId?: string | null;
    includeDocs: boolean;
    questionsPerFile: number;
  },
): Promise<BatchEvalJobResponse> {
  const formData = new FormData();
  formData.append("file", params.file, params.file.name);
  formData.append("assistant_id", params.assistantId);
  if (params.model) formData.append("model", params.model);
  if (params.providerId) formData.append("provider_id", params.providerId);
  formData.append("include_docs", params.includeDocs ? "true" : "false");
  formData.append("questions_per_file", String(params.questionsPerFile));
  return v1Client.upload<BatchEvalJobResponse>(
    `${basePath(workspaceId)}/jobs`,
    formData,
    { timeoutMs: 60_000 },
  );
}

export async function getBatchEvalJobStatus(
  workspaceId: string,
  jobId: string,
  options?: { signal?: AbortSignal },
): Promise<BatchEvalJobResponse> {
  return v1Client.get<BatchEvalJobResponse>(
    `${basePath(workspaceId)}/jobs/${encodeURIComponent(jobId)}`,
    { signal: options?.signal },
  );
}

export async function cancelBatchEvalJob(
  workspaceId: string,
  jobId: string,
): Promise<BatchEvalJobResponse> {
  return v1Client.post<BatchEvalJobResponse>(
    `${basePath(workspaceId)}/jobs/${encodeURIComponent(jobId)}/cancel`,
    {},
  );
}

export async function downloadBatchEvalZip(
  workspaceId: string,
  jobId: string,
  fallbackFilename?: string | null,
): Promise<void> {
  const res = await v1Client.requestBlob(
    `${basePath(workspaceId)}/jobs/${encodeURIComponent(jobId)}/download`,
    { timeoutMs: 180_000 },
  );
  triggerBlobDownload(
    res.blob,
    res.fileName || fallbackFilename || `qnu-eval-${jobId}.zip`,
  );
}
