export const conversationPaths = {
  list: (workspaceId: string) => `/workspaces/${workspaceId}/conversations`,
  detail: (workspaceId: string, conversationId: string) =>
    `/workspaces/${workspaceId}/conversations/${conversationId}`,
  turns: (workspaceId: string, conversationId: string) =>
    `/workspaces/${workspaceId}/conversations/${conversationId}/turns`,
  turnsStream: (workspaceId: string, conversationId: string) =>
    `/workspaces/${workspaceId}/conversations/${conversationId}/turns/stream`,
  turn: (workspaceId: string, conversationId: string, turnId: string) =>
    `/workspaces/${workspaceId}/conversations/${conversationId}/turns/${turnId}`,
  feedback: (workspaceId: string, conversationId: string, turnId: string) =>
    `/workspaces/${workspaceId}/conversations/${conversationId}/turns/${turnId}/feedback`,
  promoteToBenchmark: (
    workspaceId: string,
    conversationId: string,
    turnId: string,
  ) =>
    `/workspaces/${workspaceId}/conversations/${conversationId}/turns/${turnId}/promote-to-benchmark`,
  exportTurn: (workspaceId: string, conversationId: string, turnId: string) =>
    `/workspaces/${workspaceId}/conversations/${conversationId}/turns/${turnId}/export`,
} as const;
