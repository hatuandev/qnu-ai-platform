export const operationsPaths = {
  backups: (workspaceId: string) =>
    `/workspaces/${workspaceId}/operations/backups`,
  backup: (workspaceId: string, id: string) =>
    `/workspaces/${workspaceId}/operations/backups/${id}`,
  backupVerify: (workspaceId: string, id: string) =>
    `/workspaces/${workspaceId}/operations/backups/${id}/verify`,
  backupDownload: (workspaceId: string, id: string) =>
    `/workspaces/${workspaceId}/operations/backups/${id}/download`,
  backupDeletePreview: (workspaceId: string, id: string) =>
    `/workspaces/${workspaceId}/operations/backups/${id}/delete-preview`,
  retention: (workspaceId: string) =>
    `/workspaces/${workspaceId}/operations/retention`,
  cleanupPreviews: (workspaceId: string) =>
    `/workspaces/${workspaceId}/operations/storage-cleanups/previews`,
  cleanupActions: (workspaceId: string) =>
    `/workspaces/${workspaceId}/operations/storage-cleanups/actions`,
  cleanupAction: (workspaceId: string, id: string) =>
    `/workspaces/${workspaceId}/operations/storage-cleanups/actions/${id}`,
  jobs: (workspaceId: string) => `/workspaces/${workspaceId}/operations/jobs`,
  jobsGrouped: (workspaceId: string) =>
    `/workspaces/${workspaceId}/operations/jobs/grouped`,
  jobsExport: (workspaceId: string) =>
    `/workspaces/${workspaceId}/operations/jobs/export`,
  jobsClear: (workspaceId: string) =>
    `/workspaces/${workspaceId}/operations/jobs/clear`,
  job: (workspaceId: string, kind: string, id: string) =>
    `/workspaces/${workspaceId}/operations/jobs/${kind}/${id}`,
  jobLog: (workspaceId: string, kind: string, id: string) =>
    `/workspaces/${workspaceId}/operations/jobs/${kind}/${id}/log`,
  jobLogs: (workspaceId: string, kind: string, id: string) =>
    `/workspaces/${workspaceId}/operations/jobs/${kind}/${id}/logs`,
  jobLogsStream: (workspaceId: string, kind: string, id: string) =>
    `/workspaces/${workspaceId}/operations/jobs/${kind}/${id}/logs/stream`,
  recoveryPreview: (workspaceId: string, kind: string, id: string) =>
    `/workspaces/${workspaceId}/operations/jobs/${kind}/${id}/recovery-preview`,
  summary: (workspaceId: string) =>
    `/workspaces/${workspaceId}/operations/summary`,
  readiness: (workspaceId: string) =>
    `/workspaces/${workspaceId}/operations/readiness`,
  actions: (workspaceId: string) =>
    `/workspaces/${workspaceId}/operations/actions`,
  action: (workspaceId: string, id: string) =>
    `/workspaces/${workspaceId}/operations/actions/${id}`,
  systemResetAndSeed: () => "/operations/system-reset-and-seed",
  systemBackupExport: () => "/operations/system-backups/export",
  systemBackupExportJobs: () => "/operations/system-backups/export-jobs",
  systemBackupExportJob: (jobId: string) =>
    `/operations/system-backups/export-jobs/${encodeURIComponent(jobId)}`,
  systemBackupExportJobDownload: (jobId: string) =>
    `/operations/system-backups/export-jobs/${encodeURIComponent(jobId)}/download`,
  systemBackupRestore: () => "/operations/system-backups/restore",
  systemBackupRestoreJobs: () => "/operations/system-backups/restore-jobs",
  systemBackupRestoreJob: (jobId: string) =>
    `/operations/system-backups/restore-jobs/${encodeURIComponent(jobId)}`,
} as const;
