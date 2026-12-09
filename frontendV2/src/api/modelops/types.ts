/**
 * Type definitions for ModelOps & AI Provider domain.
 */

export type ConnectionFamily =
  | "openai"
  | "gemini"
  | "qnu"
  | "custom"
  | "anthropic";

export type Capability = "chat" | "embedding" | "rerank" | "ocr";

export type CapacityBasis = "operator_configured" | "server_reported";
export type CapacitySource = CapacityBasis | "application_default";

export type OcrPageInputBudget = {
  max_image_width: number;
  max_image_height: number;
  input_tokens_upper_bound: number;
  prompt_sha256: string;
};

export type TokenLimits = {
  context_window_tokens?: number | null;
  max_input_tokens?: number | null;
  max_output_tokens?: number | null;
  ocr_page_input?: OcrPageInputBudget | null;
};

export type Connection = {
  id: string;
  name: string;
  family: ConnectionFamily;
  provider_type?: string;
  base_url: string;
  timeout_seconds: number;
  is_active: boolean;
  is_connection: boolean;
  prefix?: string | null;
  api_type?: string | null;
  capabilities?: Capability[];
  model_count: number;
  active_model_count: number;
  active_keys_count: number;
  total_keys_count: number;
  shared_key_owner_id?: string | null;
  shared_key_owner_name?: string | null;
  last_probe_status:
    | "success"
    | "failed"
    | "unsupported"
    | "untested"
    | "stale";
  last_probe_at?: string | null;
  created_at: string;
  updated_at: string;
};

export type ConnectionInput = {
  name: string;
  family: ConnectionFamily;
  base_url: string;
  timeout_seconds: number;
  prefix?: string | null;
  api_type?: string | null;
  capabilities?: Capability[] | null;
  is_active?: boolean;
};

export type PlaygroundRequest = {
  capability: Capability;
  prompt?: string;
  test_json_schema?: boolean;
  texts?: string[];
  query?: string;
  documents?: string[];
  max_output_tokens?: number;
};

export type RerankPreviewItem = {
  index: number;
  score: number;
  document: string;
};

export type PlaygroundResponse = {
  ok: boolean;
  capability: Capability;
  protocol: string;
  requested_model: string;
  observed_model?: string | null;
  latency_ms: number;
  detail: string;
  content?: string | null;
  json_schema_tested: boolean;
  json_schema_valid?: boolean | null;
  json_schema_error?: string | null;
  parsed_json?: Record<string, unknown> | null;
  observed_dimension?: number | null;
  vector_preview: number[];
  rerank_results: RerankPreviewItem[];
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  total_tokens?: number | null;
};

export type ResetSchedule =
  | "none"
  | "daily_utc_00"
  | "daily_pt_00"
  | "daily_vn_00";

export type ResiliencePolicy = {
  retry_owner: "qnu" | "gateway";
  key_pool_enabled: boolean;
  max_key_attempts: number;
  rate_cooldown_seconds: number;
  auth_cooldown_seconds: number;
  daily_reset_schedule?: ResetSchedule;
  daily_token_limit?: number | null;
  daily_request_limit?: number | null;
  warning_threshold_percent?: number;
  daily_exhausted_after_429s?: number;
  wait_for_completion: boolean;
  fallbacks: Record<string, string[]>;
};

export type PolicyResponse = {
  provider_id: string;
  policy: ResiliencePolicy;
};

export type ConnectionUpdateInput = Partial<ConnectionInput> & {
  shared_key_owner_id?: string | null;
};

export type ConnectionTestRequest = {
  key_id?: string;
  api_key?: string;
  model_name?: string;
};

export type DiscoveredModel = {
  id: string;
  context_window_tokens: number | null;
  max_output_tokens: number | null;
  embedding_dimension: number | null;
};

export type ConnectionTestResult = {
  ok: boolean;
  key_id?: string | null;
  check_id?: string | null;
  code?: string;
  http_status?: number | null;
  tested_at?: string | null;
  latency_ms?: number | null;
  detail: string;
  models?: string[];
  model_metadata?: DiscoveredModel[];
};

export type ModelProvider = {
  id: string;
  parent_id?: string | null;
  name: string;
  provider_type: string;
  model_name: string;
  display_name?: string | null;
  capabilities: Capability[];
  base_url: string;
  timeout_seconds: number;
  is_active: boolean;
  is_connection?: boolean;
  token_limits?: TokenLimits | null;
  embedding_dimension?: number | null;
  ocr_prompt_sha256?: string | null;
  capacity_status?: string;
  capacity_basis?: CapacityBasis | null;
  field_sources?: Record<string, CapacitySource>;
  created_at: string;
  updated_at: string;
};

export type ConnectionModelCreateInput = {
  model_name: string;
  display_name?: string | null;
  capabilities: Capability[];
  token_limits?: TokenLimits | null;
  embedding_dimension?: number | null;
  discovery_check_id?: string | null;
};

export type ProviderKey = {
  id: string;
  provider_id: string;
  name: string;
  masked_hint: string;
  status: "active" | "revoked" | "cooldown";
  priority: number;
  lease_until?: string | null;
  cooldown_until?: string | null;
  consecutive_failures?: number;
  created_at: string;
  updated_at: string;
};

export type KeyCreateRequest = {
  name: string;
  secret: string;
  priority?: number;
};

export type DiagnosticCheck = {
  id: string;
  key_id?: string | null;
  kind: "discovery" | Capability;
  outcome: "ok" | "failed" | "unsupported";
  configuration_status: "current" | "stale";
  tested_at: string;
  latency_ms: number | null;
  code: string;
  detail: string;
  http_status?: number | null;
  retry_after?: string | null;
  requested_model?: string;
  observed_model?: string | null;
  observed_dimension?: number | null;
  total_tokens?: number | null;
  models?: string[];
  model_metadata?: DiscoveredModel[];
};

export type ProviderDiagnostics = {
  provider_id: string;
  configured_active: boolean;
  checks: DiagnosticCheck[];
  observed_output_limits: ObservedOutputLimit[];
};

export type ObservedOutputLimit = {
  endpoint: string;
  model_name: string;
  max_output_tokens: number;
  observed_at: string;
  expires_at: string;
  source: "observed";
  configuration_status: "current" | "stale";
};

export type ModelDefaults = {
  chat_provider_id: string | null;
  chat_model: string | null;
  embedding_provider_id: string | null;
  embedding_model: string | null;
  rerank_provider_id: string | null;
  rerank_model: string | null;
  ocr_provider_id: string | null;
  ocr_model: string | null;
  chat_visible_provider_ids?: string[] | null;
  updated_by?: string | null;
  updated_at?: string | null;
  extra?: Record<string, unknown>;
};

export type DefaultsUpdateRequest = {
  chat_provider_id?: string | null;
  chat_model?: string | null;
  embedding_provider_id?: string | null;
  embedding_model?: string | null;
  rerank_provider_id?: string | null;
  rerank_model?: string | null;
  ocr_provider_id?: string | null;
  ocr_model?: string | null;
  chat_visible_provider_ids?: string[] | null;
};

export type CatalogItem = {
  id: string;
  name: string;
  model_name: string;
  display_name?: string | null;
  provider_type?: string | null;
  capabilities: Capability[];
  default_capabilities: Capability[];
  chat_visible?: boolean;
  token_limits?: Record<string, unknown> | null;
  capacity_status?: "unknown" | "configured" | "stale";
  capacity_basis?: "operator_configured" | "server_reported" | null;
  embedding_dimension?: number | null;
  embedding_dimension_status?: "unknown" | "configured" | "stale";
};

export type ReasoningMode =
  | "server_default"
  | "effort"
  | "toggle"
  | "chat_template_kwarg";

export type ReasoningLevel = "off" | "low";

export type ReasoningScalar = boolean | number | string | null;

export type ReasoningPolicy = {
  mode: ReasoningMode;
  parameter: string | null;
  low_value: ReasoningScalar;
  off_value: ReasoningScalar;
  level: ReasoningLevel | null;
  verified: boolean;
  note: string | null;
};

export type ReasoningStatus =
  | "not_configured"
  | "server_default"
  | "unverified"
  | "active";

export type ReasoningTrace = {
  applied: boolean;
  status?: string;
  mode?: string;
  parameter?: string | null;
  reason?: string;
  level?: ReasoningLevel;
  value?: ReasoningScalar;
  policy_sha256?: string;
};

export type ProviderReasoning = {
  provider_id: string;
  status: ReasoningStatus;
  policy: ReasoningPolicy | null;
  effective: ReasoningTrace;
};

export type ModelUsageSummaryItem = {
  provider_id: string;
  model_name: string;
  display_name?: string | null;
  connection_name?: string | null;
  capability: Capability | string;
  total_tokens: number;
  request_count: number;
  completed_count: number;
  failed_count: number;
  unknown_count: number;
  last_used_at?: string | null;
};

export type ModelUsageSummaryResponse = {
  days: number | null;
  total_tokens: number;
  total_requests: number;
  completed_requests: number;
  failed_requests: number;
  unknown_requests: number;
  active_models_count: number;
  items: ModelUsageSummaryItem[];
};

export type KeyUsageStats = {
  key_id: string;
  request_count: number;
  success_count: number;
  error_count: number;
  rate_limited_count: number;
  total_tokens: number;
  avg_latency_ms?: number | null;
  last_used_at?: string | null;
  cycle_requests?: number;
  cycle_tokens?: number;
  quota_percent?: number | null;
  quota_state?: "ok" | "warning" | "exhausted";
  exhausted_reason?: string | null;
};

export type QuotaCycleSummary = {
  reset_schedule: ResetSchedule | string;
  cycle_start?: string | null;
  next_reset_at?: string | null;
  daily_token_limit?: number | null;
  daily_request_limit?: number | null;
  warning_threshold_percent: number;
  daily_exhausted_after_429s: number;
};

export type ModelUsageStats = {
  provider_id: string;
  model_name: string;
  request_count: number;
  success_count: number;
  error_count: number;
  rate_limited_count: number;
  total_tokens: number;
  avg_latency_ms?: number | null;
  last_used_at?: string | null;
};

export type ConnectionUsageResponse = {
  connection_id: string;
  days: number | null;
  scope?: "connection" | "pool";
  shared_connection_count?: number;
  total_requests: number;
  success_requests: number;
  error_requests: number;
  rate_limited_requests: number;
  total_tokens: number;
  avg_latency_ms?: number | null;
  last_used_at?: string | null;
  quota_cycle?: QuotaCycleSummary | null;
  by_key: KeyUsageStats[];
  by_model: ModelUsageStats[];
};

export type ResetCooldownResponse = {
  connection_id: string;
  reset_count: number;
};
