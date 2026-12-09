const runsBase = (
  workspaceId: string,
  collectionId: string,
  sourceId: string,
  revisionId: string,
) =>
  `/workspaces/${workspaceId}/collections/${collectionId}/sources/${sourceId}/revisions/${revisionId}/processing-runs`;

const runBase = (
  workspaceId: string,
  collectionId: string,
  sourceId: string,
  revisionId: string,
  runId: string,
) => `${runsBase(workspaceId, collectionId, sourceId, revisionId)}/${runId}`;

export const ocrPaths = {
  bundle: (
    workspaceId: string,
    collectionId: string,
    sourceId: string,
    revisionId: string,
    runId: string,
    includeImages = false,
  ) =>
    `${runBase(workspaceId, collectionId, sourceId, revisionId, runId)}/bundle?include_images=${includeImages ? "true" : "false"}`,
  importBundle: (
    workspaceId: string,
    collectionId: string,
    sourceId: string,
    revisionId: string,
  ) =>
    `${runsBase(workspaceId, collectionId, sourceId, revisionId)}/import-bundle`,
  acknowledgeWarnings: (
    workspaceId: string,
    collectionId: string,
    sourceId: string,
    revisionId: string,
    runId: string,
  ) =>
    `${runBase(workspaceId, collectionId, sourceId, revisionId, runId)}/warnings/acknowledge`,
  textReview: (
    workspaceId: string,
    collectionId: string,
    sourceId: string,
    revisionId: string,
    runId: string,
  ) =>
    `${runBase(workspaceId, collectionId, sourceId, revisionId, runId)}/text-review`,
  textReviewChecks: (
    workspaceId: string,
    collectionId: string,
    sourceId: string,
    revisionId: string,
    runId: string,
  ) =>
    `${runBase(workspaceId, collectionId, sourceId, revisionId, runId)}/text-review/checks`,
  textReviewChecksCancel: (
    workspaceId: string,
    collectionId: string,
    sourceId: string,
    revisionId: string,
    runId: string,
  ) =>
    `${runBase(workspaceId, collectionId, sourceId, revisionId, runId)}/text-review/checks/cancel`,
  textReviewChecksRerun: (
    workspaceId: string,
    collectionId: string,
    sourceId: string,
    revisionId: string,
    runId: string,
  ) =>
    `${runBase(workspaceId, collectionId, sourceId, revisionId, runId)}/text-review/checks/rerun`,
  textReviewCheckDispositions: (
    workspaceId: string,
    collectionId: string,
    sourceId: string,
    revisionId: string,
    runId: string,
    checkId: string,
  ) =>
    `${runBase(workspaceId, collectionId, sourceId, revisionId, runId)}/text-review/checks/${checkId}/dispositions`,
  textReviewCheckDispositionsBulk: (
    workspaceId: string,
    collectionId: string,
    sourceId: string,
    revisionId: string,
    runId: string,
    checkId: string,
  ) =>
    `${runBase(workspaceId, collectionId, sourceId, revisionId, runId)}/text-review/checks/${checkId}/dispositions/bulk`,
} as const;
