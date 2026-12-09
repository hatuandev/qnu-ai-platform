import { createFileRoute, useNavigate } from "@tanstack/react-router";
import {
  Activity,
  AlertCircle,
  Brain,
  CheckCircle2,
  Clock,
  Cpu,
  ExternalLink,
  FlaskConical,
  Info,
  Key,
  Loader2,
  MoreHorizontal,
  Pencil,
  Plus,
  RefreshCw,
  RotateCcw,
  Server,
  Sliders,
  Trash2,
  XCircle,
} from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import {
  useAddModelMutation,
  useConnectionKeysQuery,
  useConnectionModelsQuery,
  useConnectionQuery,
  useConnectionUsageQuery,
  useDeleteConnectionMutation,
  useDeleteKeyMutation,
  useDeleteModelMutation,
  usePlaygroundMutation,
  useResetConnectionKeyCooldownMutation,
  useResiliencePolicyQuery,
  useTestConnectionMutation,
  useUpdateConnectionMutation,
  useUpdateResiliencePolicyMutation,
} from "@/api/modelops/queries";
import type {
  Capability,
  ConnectionTestResult,
  KeyUsageStats,
  ModelProvider,
  ModelUsageStats,
  ProviderKey,
  ResiliencePolicy,
} from "@/api/modelops/types";
import { ConfirmDialog } from "@/components/admin/confirm-dialog";
import { CopyButton } from "@/components/admin/copy-button";
import { DetailBackNav } from "@/components/admin/detail-back-nav";
import { EmptyState } from "@/components/admin/empty-state";
import { AddApiKeyDialog } from "@/components/modelops/add-api-key-dialog";
import { AddModelDialog } from "@/components/modelops/add-model-dialog";
import { ConnectionFormDialog } from "@/components/modelops/connection-form-dialog";
import {
  CAPABILITY_LABELS,
  CAPABILITY_SECTION_ROUTES,
  ENGINE_PROTOCOLS,
  filterModelsBySection,
  isValidCapability,
  normalizeEngineProtocol,
} from "@/components/modelops/constants";
import { ModelCapacityDialog } from "@/components/modelops/model-capacity-dialog";
import { ModelDisplayNameDialog } from "@/components/modelops/model-display-name-dialog";
import { ModelProbeDialog } from "@/components/modelops/model-probe-dialog";
import {
  detectProviderBrand,
  getBuiltInSuggestedModels,
  matchBuiltInPreset,
  matchesModelCapability,
  ProviderBrandIcon,
} from "@/components/modelops/provider-brand";
import { QuotaPolicyDialog } from "@/components/modelops/quota-policy-dialog";
import { ReasoningPolicyDialog } from "@/components/modelops/reasoning-policy-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";

type ModelPingStatus = {
  ok: boolean;
  latencyMs: number;
  detail: string;
  observedModel?: string | null;
  dimension?: number | null;
};

function buildQuickPingPayload(capability: Capability) {
  if (capability === "chat") {
    return {
      capability: "chat" as const,
      prompt: "Reply with OK.",
      test_json_schema: false,
      max_output_tokens: 256,
    };
  }
  if (capability === "embedding") {
    return { capability: "embedding" as const, texts: ["ping"] };
  }
  if (capability === "rerank") {
    return {
      capability: "rerank" as const,
      query: "ping",
      documents: ["ping"],
    };
  }
  return { capability: "ocr" as const };
}

type UsageRangeOption = {
  label: string;
  days: number | null;
};

const USAGE_RANGE_OPTIONS: readonly UsageRangeOption[] = [
  { label: "24 giờ", days: 1 },
  { label: "7 ngày", days: 7 },
  { label: "30 ngày", days: 30 },
  { label: "Tất cả", days: null },
];

function formatCompactCount(value: number): string {
  if (value >= 1_000_000) {
    return `${(value / 1_000_000).toFixed(value >= 10_000_000 ? 1 : 2).replace(".", ",")}M`;
  }
  if (value >= 1_000) {
    return `${(value / 1_000).toFixed(value >= 100_000 ? 0 : 1).replace(".", ",")}k`;
  }
  return value.toLocaleString("vi-VN");
}

function formatLatencyMs(ms: number | null | undefined): string {
  if (ms == null || ms < 0) return "—";
  if (ms >= 1000) return `${(ms / 1000).toFixed(1).replace(".", ",")}s`;
  return `${ms}ms`;
}

function formatRelativeTimeVi(iso: string | null | undefined): string {
  if (!iso) return "Chưa dùng";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return "—";
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 60) return "Vừa xong";
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)} phút trước`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} giờ trước`;
  return `${Math.floor(diffSec / 86400)} ngày trước`;
}

function formatResetClockVi(iso?: string | null): string {
  if (!iso) return "";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "";
  return dt.toLocaleTimeString("vi-VN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

function getKeyRuntimeState(
  key: ProviderKey,
  nowMs: number,
  keyStats?: KeyUsageStats,
) {
  if (key.status !== "active") {
    return {
      label: key.status === "revoked" ? "Đã thu hồi" : key.status,
      tone: "muted" as const,
      isReady: false,
      isCooling: false,
    };
  }
  const cooldownMs = key.cooldown_until ? Date.parse(key.cooldown_until) : NaN;
  if (!Number.isNaN(cooldownMs) && cooldownMs > nowMs) {
    if (keyStats?.quota_state === "exhausted") {
      const clock = formatResetClockVi(key.cooldown_until);
      return {
        label: clock ? `Hết hạn mức · mở ${clock}` : "Hết hạn mức",
        tone: "destructive" as const,
        isReady: false,
        isCooling: true,
      };
    }
    const remainMin = Math.max(1, Math.ceil((cooldownMs - nowMs) / 60_000));
    const remainText =
      remainMin >= 60
        ? `${Math.floor(remainMin / 60)}g${remainMin % 60 ? `${remainMin % 60}p` : ""}`
        : `${remainMin}p`;
    return {
      label: `Tạm nghỉ · ${remainText}`,
      tone: "amber" as const,
      isReady: false,
      isCooling: true,
    };
  }
  if (keyStats?.quota_state === "warning") {
    return {
      label:
        keyStats.quota_percent != null
          ? `Gần hết · ${keyStats.quota_percent}%`
          : "Gần hết hạn mức",
      tone: "amber" as const,
      isReady: true,
      isCooling: false,
    };
  }
  const leaseMs = key.lease_until ? Date.parse(key.lease_until) : NaN;
  if (!Number.isNaN(leaseMs) && leaseMs > nowMs) {
    return {
      label: "Đang chạy",
      tone: "sky" as const,
      isReady: true,
      isCooling: false,
    };
  }
  return {
    label: "Sẵn sàng",
    tone: "emerald" as const,
    isReady: true,
    isCooling: false,
  };
}

export const Route = createFileRoute("/modelops/$connectionId")({
  component: ConnectionDetailPage,
  validateSearch: (
    search: Record<string, unknown>,
  ): { section?: Capability } => ({
    section: isValidCapability(search.section) ? search.section : undefined,
  }),
});

function ConnectionDetailPage() {
  const { connectionId } = Route.useParams();
  const { section: routeSection } = Route.useSearch();
  const navigate = useNavigate();

  const [usageDays, setUsageDays] = useState<number | null>(1);
  const [usageScope, setUsageScope] = useState<"connection" | "pool">(
    "connection",
  );
  const [quotaDialogOpen, setQuotaDialogOpen] = useState(false);

  const connectionQuery = useConnectionQuery(connectionId);
  const modelsQuery = useConnectionModelsQuery(connectionId);
  const keysQuery = useConnectionKeysQuery(connectionId);
  const effectivePolicyOwnerId =
    connectionQuery.data?.shared_key_owner_id || connectionId;
  const resilienceQuery = useResiliencePolicyQuery(effectivePolicyOwnerId);
  const usageQuery = useConnectionUsageQuery(
    connectionId,
    usageDays,
    usageScope,
  );

  const updateConnectionMutation = useUpdateConnectionMutation();
  const deleteConnectionMutation = useDeleteConnectionMutation();
  const testConnectionMutation = useTestConnectionMutation(connectionId);
  const deleteKeyMutation = useDeleteKeyMutation(connectionId);
  const addModelMutation = useAddModelMutation(connectionId);
  const deleteModelMutation = useDeleteModelMutation(connectionId);
  const updateResilienceMutation = useUpdateResiliencePolicyMutation(
    effectivePolicyOwnerId,
  );
  const resetCooldownMutation = useResetConnectionKeyCooldownMutation();
  const playgroundMutation = usePlaygroundMutation();

  const connection = connectionQuery.data ?? null;
  const models = useMemo(
    () => (Array.isArray(modelsQuery.data) ? modelsQuery.data : []),
    [modelsQuery.data],
  );
  const keys = useMemo(
    () => (Array.isArray(keysQuery.data) ? keysQuery.data : []),
    [keysQuery.data],
  );
  const usageByKey = useMemo(() => {
    const map = new Map<string, KeyUsageStats>();
    for (const item of usageQuery.data?.by_key ?? []) {
      map.set(item.key_id, item);
    }
    return map;
  }, [usageQuery.data]);
  const usageByModel = useMemo(() => {
    const map = new Map<string, ModelUsageStats>();
    for (const item of usageQuery.data?.by_model ?? []) {
      map.set(item.provider_id, item);
    }
    return map;
  }, [usageQuery.data]);
  const nowMs = Date.now();
  const activeKeyCount = keys.filter((k) => k.status === "active").length;
  const readyKeyCount = keys.filter(
    (k) => getKeyRuntimeState(k, nowMs, usageByKey.get(k.id)).isReady,
  ).length;
  const coolingKeyCount = Math.max(0, activeKeyCount - readyKeyCount);

  const handleSaveQuotaPolicy = async (next: ResiliencePolicy) => {
    try {
      await updateResilienceMutation.mutateAsync(next);
      setQuotaDialogOpen(false);
      void usageQuery.refetch();
      toast.success("Đã lưu cấu hình hạn mức ngày & tự động nghỉ");
    } catch (err: unknown) {
      toast.error(
        err instanceof Error ? err.message : "Không thể lưu cấu hình hạn mức",
      );
    }
  };

  const handleResetKeyCooldown = async (keyId?: string) => {
    if (!connection) return;
    try {
      const res = await resetCooldownMutation.mutateAsync({
        connectionId: connection.id,
        keyId,
      });
      void keysQuery.refetch();
      void usageQuery.refetch();
      toast.success(
        keyId
          ? "Đã mở khóa sớm và xóa trạng thái tạm nghỉ"
          : `Đã mở nghỉ sớm cho ${res.reset_count} khóa`,
      );
    } catch (err: unknown) {
      toast.error(
        err instanceof Error ? err.message : "Không thể mở nghỉ sớm cho khóa",
      );
    }
  };

  const [editOpen, setEditOpen] = useState(false);
  const [deleteConnOpen, setDeleteConnOpen] = useState(false);
  const [addModelOpen, setAddModelOpen] = useState(false);
  const [prefillModelName, setPrefillModelName] = useState("");
  const [showAddKeyForm, setShowAddKeyForm] = useState(false);

  const [discoveryResult, setDiscoveryResult] =
    useState<ConnectionTestResult | null>(null);
  const [importingModelId, setImportingModelId] = useState<string | null>(null);

  const [modelToDelete, setModelToDelete] = useState<ModelProvider | null>(
    null,
  );
  const [capacityModel, setCapacityModel] = useState<ModelProvider | null>(
    null,
  );
  const [renamingModel, setRenamingModel] = useState<ModelProvider | null>(
    null,
  );
  const [reasoningModel, setReasoningModel] = useState<ModelProvider | null>(
    null,
  );
  const [probingModel, setProbingModel] = useState<ModelProvider | null>(null);
  const [testingModelIds, setTestingModelIds] = useState<
    Record<string, boolean>
  >({});
  const [modelTestResults, setModelTestResults] = useState<
    Record<string, ModelPingStatus>
  >({});
  const [testingKeyId, setTestingKeyId] = useState<string | null>(null);
  const [testingAllKeys, setTestingAllKeys] = useState(false);
  const [keyTestResults, setKeyTestResults] = useState<
    Record<string, { ok: boolean; latencyMs?: number | null; detail: string }>
  >({});

  const activeSection = useMemo<Capability | undefined>(() => {
    if (routeSection) return routeSection;
    const caps = connection?.capabilities ?? [];
    return caps.length === 1 ? (caps[0] as Capability) : undefined;
  }, [routeSection, connection?.capabilities]);

  const effectiveCapability: Capability =
    activeSection ??
    (connection?.capabilities?.[0] as Capability | undefined) ??
    "chat";

  const visibleModels = useMemo(
    () => filterModelsBySection(models, activeSection),
    [models, activeSection],
  );

  const backRoute = activeSection
    ? CAPABILITY_SECTION_ROUTES[activeSection]
    : "/modelops";

  const registeredNames = useMemo(
    () =>
      new Set(
        visibleModels.flatMap((m) => {
          const bare = m.model_name.replace(/^models\//, "");
          return bare !== m.model_name ? [m.model_name, bare] : [m.model_name];
        }),
      ),
    [visibleModels],
  );

  const isGeminiEndpoint = Boolean(
    connection?.base_url
      ?.toLowerCase()
      .includes("generativelanguage.googleapis.com"),
  );

  const discoveredUnregistered = useMemo(() => {
    const list = discoveryResult?.models ?? [];
    const seen = new Set<string>();
    const out: string[] = [];
    for (const rawId of list) {
      const normalized = isGeminiEndpoint
        ? rawId.replace(/^models\//, "")
        : rawId;
      if (!normalized || seen.has(normalized)) continue;
      if (registeredNames.has(normalized) || registeredNames.has(rawId)) {
        continue;
      }
      if (!matchesModelCapability(normalized, effectiveCapability)) continue;
      seen.add(normalized);
      out.push(normalized);
    }
    return out;
  }, [discoveryResult, registeredNames, effectiveCapability, isGeminiEndpoint]);

  if (connectionQuery.isLoading) {
    return (
      <div className="px-4 py-6 sm:px-6 sm:py-7 lg:px-8 max-w-[1600px] mx-auto space-y-5 sm:space-y-6 w-full min-w-0 overflow-x-hidden">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-36 w-full" />
        <Skeleton className="h-56 w-full" />
      </div>
    );
  }

  if (!connection) {
    return (
      <div className="p-4 sm:p-6 max-w-4xl mx-auto w-full min-w-0 overflow-x-hidden">
        <Card>
          <CardContent className="py-12">
            <EmptyState
              icon={Server}
              title="Không tìm thấy nhà cung cấp"
              description="Kết nối này có thể đã bị xóa hoặc bạn không có quyền truy cập."
              action={{
                label: "Quay lại danh sách",
                onClick: () => void navigate({ to: "/modelops" }),
              }}
            />
          </CardContent>
        </Card>
      </div>
    );
  }

  const builtInPreset = matchBuiltInPreset(connection);
  const protoId = normalizeEngineProtocol(
    connection.api_type,
    connection.provider_type,
  );
  const proto = ENGINE_PROTOCOLS[protoId];

  const handleToggleConnection = async (nextActive: boolean) => {
    try {
      await updateConnectionMutation.mutateAsync({
        connectionId: connection.id,
        input: { is_active: nextActive },
      });
      toast.success(
        nextActive
          ? `Đã bật "${connection.name}"`
          : `Đã tắt "${connection.name}"`,
      );
    } catch (err: unknown) {
      toast.error(
        err instanceof Error ? err.message : "Không thể đổi trạng thái",
      );
    }
  };

  const handleTestAndDiscover = async () => {
    try {
      const res = await testConnectionMutation.mutateAsync({});
      setDiscoveryResult(res);
      if (res.ok) {
        toast.success(
          `Kết nối thành công (${res.latency_ms ?? 0}ms) · Tìm thấy ${res.models?.length ?? 0} model`,
        );
      } else {
        toast.error(res.detail || "Kiểm tra kết nối thất bại");
      }
    } catch (err: unknown) {
      toast.error(
        err instanceof Error ? err.message : "Lỗi khi kiểm tra kết nối",
      );
    }
  };

  const handleTestSingleKey = async (keyId: string) => {
    setTestingKeyId(keyId);
    try {
      const res = await testConnectionMutation.mutateAsync({ key_id: keyId });
      setKeyTestResults((prev) => ({
        ...prev,
        [keyId]: {
          ok: res.ok,
          latencyMs: res.latency_ms,
          detail: res.detail || (res.ok ? "OK" : "Lỗi kết nối"),
        },
      }));
      if (res.models && res.models.length > 0) {
        setDiscoveryResult(res);
      }
      if (res.ok) {
        toast.success(`Khóa hợp lệ (${res.latency_ms ?? 0}ms)`);
      } else {
        toast.error(res.detail || "Khóa kiểm tra thất bại");
      }
    } catch (err: unknown) {
      const detail = err instanceof Error ? err.message : "Lỗi kiểm tra khóa";
      setKeyTestResults((prev) => ({
        ...prev,
        [keyId]: { ok: false, detail },
      }));
      toast.error(detail);
    } finally {
      setTestingKeyId(null);
    }
  };

  const handleTestKeysOneByOne = async () => {
    const activeKeys = keys.filter((k) => k.status === "active");
    if (activeKeys.length === 0) {
      toast.error("Chưa có khóa hoạt động để kiểm tra.");
      return;
    }
    setTestingAllKeys(true);
    let okCount = 0;
    try {
      for (const k of activeKeys) {
        setTestingKeyId(k.id);
        try {
          const res = await testConnectionMutation.mutateAsync({
            key_id: k.id,
          });
          if (res.ok) okCount += 1;
          if (res.models && res.models.length > 0) {
            setDiscoveryResult(res);
          }
          setKeyTestResults((prev) => ({
            ...prev,
            [k.id]: {
              ok: res.ok,
              latencyMs: res.latency_ms,
              detail: res.detail || (res.ok ? "OK" : "Lỗi kết nối"),
            },
          }));
        } catch (err: unknown) {
          setKeyTestResults((prev) => ({
            ...prev,
            [k.id]: {
              ok: false,
              detail: err instanceof Error ? err.message : "Lỗi kiểm tra khóa",
            },
          }));
        }
      }
      toast.success(`Kiểm tra xong: ${okCount}/${activeKeys.length} khóa OK`);
    } finally {
      setTestingKeyId(null);
      setTestingAllKeys(false);
    }
  };

  const handleToggleKeyPool = async (enabled: boolean) => {
    const current = resilienceQuery.data?.policy;
    if (!current) return;
    const activeCount = keys.filter((k) => k.status === "active").length;
    const nextAttempts = enabled
      ? current.retry_owner === "qnu"
        ? Math.min(25, Math.max(2, activeCount, current.max_key_attempts))
        : 1
      : 1;
    try {
      await updateResilienceMutation.mutateAsync({
        ...current,
        key_pool_enabled: enabled,
        max_key_attempts: nextAttempts,
      });
      toast.success(
        enabled
          ? `Đã bật xoay vòng thông minh (tự thử tối đa ${nextAttempts} khóa khi lỗi 429/401)`
          : "Đã tắt xoay vòng khóa",
      );
    } catch (err: unknown) {
      toast.error(
        err instanceof Error ? err.message : "Không thể cập nhật chính sách",
      );
    }
  };

  const handleQuickImportModel = async (modelName: string) => {
    setImportingModelId(modelName);
    const defaultCap: Capability =
      protoId === "mineru" || protoId === "mistral"
        ? "ocr"
        : (activeSection ??
          (connection.capabilities?.[0] as Capability | undefined) ??
          "chat");
    try {
      await addModelMutation.mutateAsync({
        model_name: modelName,
        capabilities: [defaultCap],
        discovery_check_id: discoveryResult?.check_id ?? undefined,
      });
      toast.success(`Đã import model "${modelName}"`);
    } catch (err: unknown) {
      toast.error(
        err instanceof Error ? err.message : `Không thể import "${modelName}"`,
      );
    } finally {
      setImportingModelId(null);
    }
  };

  const handleDeleteConnection = async () => {
    try {
      await deleteConnectionMutation.mutateAsync(connection.id);
      toast.success(`Đã xóa nhà cung cấp "${connection.name}"`);
      void navigate({ to: backRoute });
    } catch (err: unknown) {
      toast.error(
        err instanceof Error ? err.message : "Không thể xóa nhà cung cấp",
      );
    }
  };

  const handleDeleteModel = async () => {
    if (!modelToDelete) return;
    try {
      await deleteModelMutation.mutateAsync(modelToDelete.id);
      toast.success(`Đã xóa model "${modelToDelete.model_name}"`);
      setModelToDelete(null);
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Không thể xóa model");
    }
  };

  const handleTestModel = async (model: ModelProvider) => {
    const capability: Capability =
      activeSection && model.capabilities.includes(activeSection)
        ? activeSection
        : (model.capabilities[0] ?? "chat");

    setTestingModelIds((prev) => ({ ...prev, [model.id]: true }));
    const started = performance.now();
    try {
      const res = await playgroundMutation.mutateAsync({
        providerId: model.id,
        body: buildQuickPingPayload(capability),
      });
      const latencyMs =
        res.latency_ms ?? Math.round(performance.now() - started);
      const status: ModelPingStatus = {
        ok: res.ok,
        latencyMs,
        detail:
          res.detail || (res.ok ? "Phản hồi hợp lệ" : "Kiểm tra thất bại"),
        observedModel: res.observed_model,
        dimension: res.observed_dimension,
      };
      setModelTestResults((prev) => ({ ...prev, [model.id]: status }));
      if (res.ok) {
        toast.success(`${model.model_name}: OK (${latencyMs}ms)`);
      } else {
        toast.error(`${model.model_name}: ${status.detail}`);
      }
    } catch (err: unknown) {
      const detail =
        err instanceof Error ? err.message : "Không thể kết nối tới model";
      const latencyMs = Math.round(performance.now() - started);
      setModelTestResults((prev) => ({
        ...prev,
        [model.id]: { ok: false, latencyMs, detail },
      }));
      toast.error(`${model.model_name}: ${detail}`);
    } finally {
      setTestingModelIds((prev) => ({ ...prev, [model.id]: false }));
    }
  };

  const quickAddModels = Array.from(
    new Set([
      ...getBuiltInSuggestedModels(builtInPreset, effectiveCapability),
      ...discoveredUnregistered,
    ]),
  ).filter((id) => !registeredNames.has(id));

  const backLabel =
    activeSection === "embedding"
      ? "Embedding"
      : activeSection === "rerank"
        ? "Reranker"
        : activeSection === "ocr"
          ? "OCR"
          : "Nhà cung cấp";

  return (
    <div className="px-4 py-6 sm:px-6 sm:py-7 lg:px-8 max-w-[1600px] mx-auto space-y-5 sm:space-y-6 w-full min-w-0 overflow-x-hidden">
      <DetailBackNav
        backLabel={backLabel}
        to={backRoute}
        currentLabel={connection.name}
      />

      {/* Top Bar: Brand Icon + Title + Get API Key + Controls */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 pb-4 border-b border-border/60">
        <div className="space-y-2 min-w-0">
          <div className="flex items-center gap-3 min-w-0">
            <div className="size-11 rounded-xl border border-border/70 bg-card flex items-center justify-center shrink-0 shadow-2xs">
              <ProviderBrandIcon
                brand={detectProviderBrand(connection)}
                size={24}
              />
            </div>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-foreground break-words">
                  {connection.name}
                </h1>
                {builtInPreset ? (
                  <a
                    href={builtInPreset.getKeyUrl}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline whitespace-nowrap"
                  >
                    <ExternalLink className="size-3.5" />
                    Lấy API Key
                  </a>
                ) : (
                  <Badge
                    variant="outline"
                    className="text-xs font-medium whitespace-nowrap"
                  >
                    {proto.label}
                  </Badge>
                )}
              </div>
              <p className="text-xs text-muted-foreground mt-0.5">
                {keys.length} khóa · {visibleModels.length} model
                {!builtInPreset && ` · ${proto.structuredOutput}`}
              </p>
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <div className="flex items-center gap-2 rounded-md border border-border/60 bg-card px-3 h-9">
            <span className="text-xs font-medium text-muted-foreground whitespace-nowrap">
              {connection.is_active ? "Đang bật" : "Đang tắt"}
            </span>
            <Switch
              checked={connection.is_active}
              onCheckedChange={(v) => void handleToggleConnection(v)}
              aria-label="Bật tắt nhà cung cấp"
            />
          </div>
          <Button
            variant="outline"
            size="sm"
            className="h-9 gap-1.5 text-sm whitespace-nowrap"
            onClick={() => setEditOpen(true)}
          >
            <Pencil className="size-3.5" />
            Sửa
          </Button>
          <Button
            variant="outline"
            size="sm"
            className="h-9 gap-1.5 text-sm text-destructive hover:text-destructive whitespace-nowrap"
            onClick={() => setDeleteConnOpen(true)}
          >
            <Trash2 className="size-3.5" />
            Xóa
          </Button>
        </div>
      </div>

      {/* Info Banner (Built-in) OR Compact Endpoint Card (Custom/Internal) */}
      {builtInPreset ? (
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-lg border border-info/25 bg-info/10 px-4 py-3 text-sm">
          <div className="flex items-start sm:items-center gap-2.5 min-w-0 text-foreground">
            <Info className="size-4 text-info shrink-0 mt-0.5 sm:mt-0" />
            <span className="text-xs sm:text-sm leading-snug">
              {builtInPreset.bannerText}
            </span>
          </div>
          <Button
            asChild
            size="sm"
            className="h-8 gap-1.5 text-xs shrink-0 whitespace-nowrap"
          >
            <a href={builtInPreset.getKeyUrl} target="_blank" rel="noreferrer">
              <span>Lấy API Key</span>
              <ExternalLink className="size-3" />
            </a>
          </Button>
        </div>
      ) : (
        <Card className="border-border/70 shadow-2xs min-w-0 overflow-hidden">
          <CardContent className="p-4 sm:p-5 flex flex-col md:flex-row md:items-center justify-between gap-4 min-w-0">
            <div className="space-y-1.5 min-w-0 flex-1">
              <div className="text-xs font-medium text-muted-foreground">
                Endpoint
              </div>
              <div className="flex items-center gap-2 min-w-0">
                <code className="text-sm font-mono text-foreground break-all min-w-0">
                  {connection.base_url}
                </code>
                <CopyButton value={connection.base_url} label="URL" />
              </div>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                <span>Timeout: {connection.timeout_seconds}s</span>
                <span>·</span>
                <span className="inline-flex items-center gap-1">
                  {connection.last_probe_status === "success" ? (
                    <CheckCircle2 className="size-3.5 text-emerald-600" />
                  ) : connection.last_probe_status === "failed" ? (
                    <AlertCircle className="size-3.5 text-destructive" />
                  ) : (
                    <Activity className="size-3.5" />
                  )}
                  {connection.last_probe_status}
                </span>
              </div>
            </div>

            <Button
              size="sm"
              className="h-9 w-full md:w-auto gap-1.5 text-sm shrink-0 whitespace-nowrap"
              onClick={() => void handleTestAndDiscover()}
              disabled={testConnectionMutation.isPending}
            >
              {testConnectionMutation.isPending ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <RefreshCw className="size-3.5" />
              )}
              <span>Quét /models</span>
            </Button>
          </CardContent>
        </Card>
      )}

      {/* Usage Summary Strip (flat, high data-to-ink) */}
      <div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2 text-sm font-medium text-foreground">
            <Activity className="size-4 text-primary" />
            <span>Thống kê sử dụng (Usage)</span>
            {usageQuery.data?.last_used_at && (
              <span className="text-xs font-normal text-muted-foreground">
                · Lần cuối: {formatRelativeTimeVi(usageQuery.data.last_used_at)}
              </span>
            )}
            {usageQuery.data?.quota_cycle?.next_reset_at && (
              <span className="text-xs font-normal text-muted-foreground">
                · Reset lúc{" "}
                {formatResetClockVi(usageQuery.data.quota_cycle.next_reset_at)}
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {(usageQuery.data?.shared_connection_count ?? 1) > 1 && (
              <fieldset
                className="inline-flex items-center rounded-lg border border-border/70 bg-muted/30 p-0.5"
                aria-label="Phạm vi thống kê"
              >
                <button
                  type="button"
                  onClick={() => setUsageScope("connection")}
                  className={cn(
                    "px-2.5 py-1 text-xs font-medium rounded-md transition-colors whitespace-nowrap",
                    usageScope === "connection"
                      ? "bg-background text-foreground shadow-2xs"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  Kết nối này
                </button>
                <button
                  type="button"
                  onClick={() => setUsageScope("pool")}
                  className={cn(
                    "px-2.5 py-1 text-xs font-medium rounded-md transition-colors whitespace-nowrap",
                    usageScope === "pool"
                      ? "bg-background text-foreground shadow-2xs"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  Toàn kho ({usageQuery.data?.shared_connection_count})
                </button>
              </fieldset>
            )}
            <fieldset
              className="inline-flex items-center rounded-lg border border-border/70 bg-muted/30 p-0.5"
              aria-label="Khoảng thời gian thống kê"
            >
              {USAGE_RANGE_OPTIONS.map((opt) => {
                const selected = usageDays === opt.days;
                return (
                  <button
                    key={opt.label}
                    type="button"
                    onClick={() => setUsageDays(opt.days)}
                    className={cn(
                      "px-2.5 py-1 text-xs font-medium rounded-md transition-colors whitespace-nowrap",
                      selected
                        ? "bg-background text-foreground shadow-2xs"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </fieldset>
          </div>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3">
          <div className="rounded-xl border border-border/70 bg-card px-3.5 py-3">
            <div className="text-xs text-muted-foreground">Khóa sẵn sàng</div>
            <div className="mt-1 flex items-baseline gap-1.5 tabular-nums">
              <span className="text-lg font-semibold text-foreground">
                {readyKeyCount}/{activeKeyCount}
              </span>
              {coolingKeyCount > 0 && (
                <span className="text-xs font-medium text-amber-600 dark:text-amber-400">
                  {coolingKeyCount} tạm nghỉ
                </span>
              )}
            </div>
          </div>

          <div className="rounded-xl border border-border/70 bg-card px-3.5 py-3">
            <div className="text-xs text-muted-foreground">Lượt gọi</div>
            <div className="mt-1 flex items-baseline gap-1.5 tabular-nums">
              <span className="text-lg font-semibold text-foreground">
                {usageQuery.isLoading
                  ? "…"
                  : formatCompactCount(usageQuery.data?.total_requests ?? 0)}
              </span>
              {usageQuery.data && usageQuery.data.total_requests > 0 && (
                <span className="text-xs font-medium text-emerald-700 dark:text-emerald-400">
                  {Math.round(
                    (usageQuery.data.success_requests /
                      usageQuery.data.total_requests) *
                      100,
                  )}
                  % OK
                </span>
              )}
            </div>
          </div>

          <div className="rounded-xl border border-border/70 bg-card px-3.5 py-3">
            <div className="text-xs text-muted-foreground">Token đã dùng</div>
            <div className="mt-1 text-lg font-semibold text-foreground tabular-nums">
              {usageQuery.isLoading
                ? "…"
                : (usageQuery.data?.total_tokens ?? 0) > 0
                  ? formatCompactCount(usageQuery.data?.total_tokens ?? 0)
                  : "—"}
            </div>
          </div>

          <div className="rounded-xl border border-border/70 bg-card px-3.5 py-3">
            <div className="text-xs text-muted-foreground">
              Giới hạn tần suất (429)
            </div>
            <div className="mt-1 flex items-baseline gap-1.5 tabular-nums">
              <span
                className={cn(
                  "text-lg font-semibold",
                  (usageQuery.data?.rate_limited_requests ?? 0) > 0
                    ? "text-amber-600 dark:text-amber-400"
                    : "text-foreground",
                )}
              >
                {usageQuery.isLoading
                  ? "…"
                  : formatCompactCount(
                      usageQuery.data?.rate_limited_requests ?? 0,
                    )}
              </span>
              {usageQuery.data &&
                usageQuery.data.error_requests >
                  usageQuery.data.rate_limited_requests && (
                  <span className="text-xs text-destructive">
                    +
                    {usageQuery.data.error_requests -
                      usageQuery.data.rate_limited_requests}{" "}
                    lỗi khác
                  </span>
                )}
            </div>
          </div>

          <div className="rounded-xl border border-border/70 bg-card px-3.5 py-3 col-span-2 sm:col-span-1">
            <div className="text-xs text-muted-foreground">
              Độ trễ trung bình
            </div>
            <div className="mt-1 text-lg font-semibold text-foreground tabular-nums">
              {usageQuery.isLoading
                ? "…"
                : formatLatencyMs(usageQuery.data?.avg_latency_ms)}
            </div>
          </div>
        </div>
      </div>

      {/* Section 1: Connections / Multi-API Keys (9Router style) */}
      <Card className="border-border/70 shadow-2xs min-w-0 overflow-hidden">
        <CardHeader className="pb-3 border-b border-border/50">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <CardTitle className="text-base flex flex-wrap items-center gap-2">
              <Key className="size-4 text-primary" />
              <span>Kết nối & API Keys</span>
              <Badge variant="outline" className="text-xs font-normal">
                {keys.length}
              </Badge>
            </CardTitle>
            <div className="flex flex-wrap items-center gap-2.5 sm:gap-3">
              {coolingKeyCount > 0 && (
                <Button
                  variant="outline"
                  size="sm"
                  className="h-8 gap-1.5 text-xs whitespace-nowrap"
                  disabled={resetCooldownMutation.isPending}
                  onClick={() => void handleResetKeyCooldown()}
                >
                  <RotateCcw className="size-3.5" />
                  <span>Mở nghỉ ({coolingKeyCount})</span>
                </Button>
              )}
              {resilienceQuery.data?.policy && (
                <Button
                  variant="outline"
                  size="sm"
                  className="h-8 gap-1.5 text-xs whitespace-nowrap"
                  onClick={() => setQuotaDialogOpen(true)}
                >
                  <Clock className="size-3.5" />
                  <span>Hạn mức ngày</span>
                </Button>
              )}
              {keys.length > 0 && (
                <Button
                  variant="outline"
                  size="sm"
                  className="h-8 gap-1.5 text-xs whitespace-nowrap"
                  disabled={testingAllKeys || testConnectionMutation.isPending}
                  onClick={() => void handleTestKeysOneByOne()}
                >
                  {testingAllKeys ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <RefreshCw className="size-3.5" />
                  )}
                  <span>Test từng khóa</span>
                </Button>
              )}
              {resilienceQuery.data?.policy && (
                <div
                  className="flex items-center gap-2 text-xs font-medium text-muted-foreground"
                  title="Xoay vòng đều theo khóa rảnh & khỏe mạnh, tự né khóa lỗi (429/401)"
                >
                  <span className="whitespace-nowrap">Xoay vòng</span>
                  <Switch
                    checked={resilienceQuery.data.policy.key_pool_enabled}
                    disabled={updateResilienceMutation.isPending}
                    onCheckedChange={(v) => void handleToggleKeyPool(v)}
                    aria-label="Xoay vòng khóa"
                  />
                </div>
              )}
            </div>
          </div>
        </CardHeader>

        <CardContent className="p-4 sm:p-5 space-y-4 min-w-0">
          {keys.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              {builtInPreset
                ? `Chưa có khóa ${builtInPreset.shortLabel}. Dán 1 hoặc nhiều khóa bên dưới để bắt đầu.`
                : "Chưa có API key. Máy chủ nội bộ không yêu cầu auth có thể bỏ qua."}
            </p>
          ) : (
            <div className="divide-y divide-border/50 rounded-lg border border-border/60 overflow-hidden">
              {keys.map((k, idx) => {
                const keyResult = keyTestResults[k.id];
                const isTestingThis = testingKeyId === k.id;
                const keyStats = usageByKey.get(k.id);
                const runtimeState = getKeyRuntimeState(k, nowMs, keyStats);
                const fails = k.consecutive_failures ?? 0;
                const quotaPct = keyStats?.quota_percent;
                const quotaState = keyStats?.quota_state ?? "ok";
                return (
                  <div
                    key={k.id}
                    className="flex flex-col sm:flex-row sm:items-center justify-between gap-2.5 sm:gap-3 px-3.5 sm:px-4 py-3 text-sm min-w-0 hover:bg-muted/20 transition-colors"
                  >
                    <div className="flex items-start gap-3 min-w-0 flex-1">
                      <Key className="size-4 text-muted-foreground shrink-0 mt-1" />
                      <div className="min-w-0 flex-1">
                        <div className="font-medium text-foreground truncate">
                          {k.name}
                        </div>
                        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 mt-1 text-xs">
                          <span
                            className={cn(
                              "inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-medium whitespace-nowrap",
                              runtimeState.tone === "emerald" &&
                                "bg-emerald-500/10 text-emerald-700 dark:text-emerald-400",
                              runtimeState.tone === "amber" &&
                                "bg-amber-500/15 text-amber-700 dark:text-amber-400",
                              runtimeState.tone === "destructive" &&
                                "bg-destructive/15 text-destructive",
                              runtimeState.tone === "sky" &&
                                "bg-sky-500/15 text-sky-700 dark:text-sky-400",
                              runtimeState.tone === "muted" &&
                                "bg-muted text-muted-foreground",
                            )}
                          >
                            <span
                              className={cn(
                                "size-1.5 rounded-full",
                                runtimeState.tone === "emerald" &&
                                  "bg-emerald-500",
                                runtimeState.tone === "amber" && "bg-amber-500",
                                runtimeState.tone === "destructive" &&
                                  "bg-destructive",
                                runtimeState.tone === "sky" && "bg-sky-500",
                                runtimeState.tone === "muted" &&
                                  "bg-muted-foreground/60",
                              )}
                            />
                            {runtimeState.label}
                          </span>
                          {quotaPct != null && (
                            <span
                              className="inline-flex items-center gap-1.5"
                              title={`Chu kỳ hiện tại: ${keyStats?.cycle_requests ?? 0} lượt · ${formatCompactCount(keyStats?.cycle_tokens ?? 0)} token`}
                            >
                              <span className="h-1.5 w-14 rounded-full bg-muted overflow-hidden">
                                <span
                                  className={cn(
                                    "block h-full rounded-full transition-all",
                                    quotaState === "exhausted"
                                      ? "bg-destructive"
                                      : quotaState === "warning"
                                        ? "bg-amber-500"
                                        : "bg-emerald-500",
                                  )}
                                  style={{
                                    width: `${Math.min(100, quotaPct)}%`,
                                  }}
                                />
                              </span>
                              <span className="text-muted-foreground tabular-nums">
                                {quotaPct}%
                              </span>
                            </span>
                          )}
                          <code className="text-muted-foreground font-mono truncate max-w-[180px] sm:max-w-none">
                            {k.masked_hint}
                          </code>
                          <span className="text-muted-foreground font-mono">
                            #{idx + 1}
                          </span>
                          {fails > 0 && (
                            <span className="text-amber-600 dark:text-amber-400 font-medium tabular-nums whitespace-nowrap">
                              · {fails} lỗi liên tiếp
                            </span>
                          )}
                          {keyResult && (
                            <span
                              className={cn(
                                "inline-flex items-center gap-1 font-medium",
                                keyResult.ok
                                  ? "text-emerald-700 dark:text-emerald-400"
                                  : "text-destructive",
                              )}
                              title={keyResult.detail}
                            >
                              {keyResult.ok ? (
                                <>
                                  <CheckCircle2 className="size-3" />
                                  OK{" "}
                                  {keyResult.latencyMs != null
                                    ? `${keyResult.latencyMs}ms`
                                    : ""}
                                </>
                              ) : (
                                <>
                                  <XCircle className="size-3" />
                                  Lỗi
                                </>
                              )}
                            </span>
                          )}
                        </div>
                      </div>
                    </div>

                    <div className="flex items-center justify-between sm:justify-end gap-3 shrink-0 pl-7 sm:pl-0">
                      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-xs tabular-nums text-muted-foreground">
                        {keyStats && keyStats.request_count > 0 ? (
                          <>
                            <span className="font-medium text-foreground">
                              {formatCompactCount(keyStats.request_count)} lượt
                            </span>
                            {keyStats.total_tokens > 0 && (
                              <span>
                                {formatCompactCount(keyStats.total_tokens)} tok
                              </span>
                            )}
                            {keyStats.rate_limited_count > 0 && (
                              <span className="text-amber-600 dark:text-amber-400 font-medium">
                                {keyStats.rate_limited_count}× 429
                              </span>
                            )}
                            {keyStats.error_count >
                              keyStats.rate_limited_count && (
                              <span className="text-destructive font-medium">
                                {keyStats.error_count -
                                  keyStats.rate_limited_count}{" "}
                                lỗi
                              </span>
                            )}
                            {keyStats.avg_latency_ms != null && (
                              <span>
                                {formatLatencyMs(keyStats.avg_latency_ms)}
                              </span>
                            )}
                            <span>
                              {formatRelativeTimeVi(keyStats.last_used_at)}
                            </span>
                          </>
                        ) : (
                          <span>Chưa có lượt gọi</span>
                        )}
                      </div>

                      <div className="flex items-center gap-1 shrink-0">
                        {runtimeState.isCooling && (
                          <Button
                            variant="ghost"
                            size="sm"
                            className="size-8 p-0 text-amber-600 hover:text-foreground dark:text-amber-400"
                            disabled={resetCooldownMutation.isPending}
                            onClick={() => void handleResetKeyCooldown(k.id)}
                            title="Mở nghỉ sớm"
                            aria-label={`Mở nghỉ sớm cho khóa ${k.name}`}
                          >
                            <RotateCcw className="size-3.5" />
                          </Button>
                        )}
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-8 px-2 text-xs text-muted-foreground hover:text-foreground"
                          disabled={isTestingThis || testingAllKeys}
                          onClick={() => void handleTestSingleKey(k.id)}
                          title="Kiểm tra khóa này"
                        >
                          {isTestingThis ? (
                            <Loader2 className="size-3.5 animate-spin" />
                          ) : (
                            <FlaskConical className="size-3.5" />
                          )}
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          className="size-8 p-0 text-muted-foreground hover:text-destructive"
                          onClick={() =>
                            void deleteKeyMutation.mutateAsync(k.id)
                          }
                          aria-label={`Xóa khóa ${k.name}`}
                        >
                          <Trash2 className="size-3.5" />
                        </Button>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          <div>
            <Button
              size="sm"
              className="h-9 gap-1.5 text-sm"
              onClick={() => setShowAddKeyForm(true)}
            >
              <Plus className="size-4" />
              <span>Thêm khóa</span>
            </Button>
          </div>
        </CardContent>
      </Card>

      {/* Section 2: Available Models (9Router style) */}
      <Card className="border-border/70 shadow-2xs min-w-0 overflow-hidden">
        <CardHeader className="pb-3 border-b border-border/50">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <CardTitle className="text-base flex flex-wrap items-center gap-2">
              <Cpu className="size-4 text-primary" />
              <span>Models khả dụng</span>
              <Badge variant="outline" className="text-xs font-normal">
                {visibleModels.length}
              </Badge>
              {activeSection && (
                <Badge
                  variant="outline"
                  className={cn(
                    "text-xs font-medium",
                    CAPABILITY_LABELS[activeSection]?.badgeColor,
                  )}
                >
                  {CAPABILITY_LABELS[activeSection]?.label}
                </Badge>
              )}
            </CardTitle>
            <div className="flex flex-wrap items-center gap-2">
              {builtInPreset && keys.length > 0 && (
                <Button
                  variant="outline"
                  size="sm"
                  className="h-8 gap-1.5 text-xs whitespace-nowrap"
                  onClick={() => void handleTestAndDiscover()}
                  disabled={testConnectionMutation.isPending}
                >
                  {testConnectionMutation.isPending ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <RefreshCw className="size-3.5" />
                  )}
                  <span>Quét /models</span>
                </Button>
              )}
              <Button
                variant="outline"
                size="sm"
                className="h-8 gap-1.5 text-xs whitespace-nowrap"
                onClick={() => {
                  setPrefillModelName("");
                  setAddModelOpen(true);
                }}
              >
                <Plus className="size-3.5" />
                Thêm model
              </Button>
            </div>
          </div>
        </CardHeader>

        <CardContent className="p-4 sm:p-5 space-y-5 min-w-0">
          {visibleModels.length === 0 ? (
            <div className="py-4 text-center text-sm text-muted-foreground">
              Chưa kích hoạt model nào. Bấm vào các model gợi ý bên dưới hoặc
              nhấn <strong>Thêm model</strong>.
            </div>
          ) : (
            <div className="grid gap-3 grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 items-stretch">
              {visibleModels.map((model) => {
                const isTesting = Boolean(testingModelIds[model.id]);
                const testResult = modelTestResults[model.id];
                const customDisplayName = model.display_name?.trim() || null;
                const modelStats = usageByModel.get(model.id);
                return (
                  <Card
                    key={model.id}
                    className={cn(
                      "h-full min-w-0 overflow-hidden flex flex-col justify-between border border-border/70 bg-card transition-all hover:border-primary/40",
                      testResult?.ok === true && "border-emerald-500/40",
                      testResult?.ok === false && "border-destructive/40",
                    )}
                  >
                    <CardContent className="p-4 flex-1 min-w-0 flex flex-col justify-between gap-3">
                      <div className="space-y-3 min-w-0">
                        <div className="flex items-start justify-between gap-2 min-w-0">
                          <div className="min-w-0 flex-1">
                            {customDisplayName ? (
                              <>
                                <div className="text-sm font-semibold text-foreground truncate">
                                  {customDisplayName}
                                </div>
                                <div className="font-mono text-xs text-muted-foreground truncate mt-0.5">
                                  {model.model_name}
                                </div>
                              </>
                            ) : (
                              <div className="font-mono text-sm font-semibold text-foreground truncate">
                                {model.model_name}
                              </div>
                            )}
                          </div>

                          <DropdownMenu>
                            <DropdownMenuTrigger asChild>
                              <Button
                                variant="ghost"
                                size="sm"
                                className="size-7 p-0 shrink-0 text-muted-foreground"
                                aria-label="Cấu hình model"
                              >
                                <MoreHorizontal className="size-4" />
                              </Button>
                            </DropdownMenuTrigger>
                            <DropdownMenuContent align="end" className="w-48">
                              <DropdownMenuItem
                                onClick={() => setRenamingModel(model)}
                              >
                                <Pencil className="size-3.5 mr-2" />
                                Đổi tên hiển thị
                              </DropdownMenuItem>
                              <DropdownMenuItem
                                onClick={() => setCapacityModel(model)}
                              >
                                <Sliders className="size-3.5 mr-2" />
                                {model.capabilities.includes("ocr") &&
                                model.provider_type !== "mineru" &&
                                model.provider_type !== "mistral"
                                  ? "Giới hạn token / chuẩn A4"
                                  : "Giới hạn token / chiều"}
                              </DropdownMenuItem>
                              {model.capabilities.includes("chat") && (
                                <DropdownMenuItem
                                  onClick={() => setReasoningModel(model)}
                                >
                                  <Brain className="size-3.5 mr-2" />
                                  Chính sách suy luận
                                </DropdownMenuItem>
                              )}
                              <DropdownMenuItem
                                onClick={() => setProbingModel(model)}
                              >
                                <Activity className="size-3.5 mr-2" />
                                Chẩn đoán hệ thống
                              </DropdownMenuItem>
                              <DropdownMenuSeparator />
                              <DropdownMenuItem
                                className="text-destructive focus:text-destructive"
                                onClick={() => setModelToDelete(model)}
                              >
                                <Trash2 className="size-3.5 mr-2" />
                                Xóa model
                              </DropdownMenuItem>
                            </DropdownMenuContent>
                          </DropdownMenu>
                        </div>

                        <div className="flex flex-wrap items-center gap-1.5">
                          {model.capabilities.map((cap) => (
                            <Badge
                              key={cap}
                              variant="outline"
                              className={cn(
                                "text-xs whitespace-nowrap",
                                CAPABILITY_LABELS[cap]?.badgeColor,
                              )}
                            >
                              {cap.toUpperCase()}
                            </Badge>
                          ))}
                          {model.token_limits?.ocr_page_input && (
                            <Badge
                              variant="outline"
                              className="text-xs font-mono whitespace-nowrap border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
                              title={`Ngân sách trang ảnh OCR: ${model.token_limits.ocr_page_input.max_image_width}×${model.token_limits.ocr_page_input.max_image_height}px`}
                            >
                              A4
                            </Badge>
                          )}
                          {model.embedding_dimension && (
                            <Badge
                              variant="outline"
                              className="text-xs font-mono whitespace-nowrap"
                            >
                              {model.embedding_dimension}d
                            </Badge>
                          )}
                          {model.token_limits?.context_window_tokens && (
                            <Badge
                              variant="outline"
                              className="text-xs font-mono whitespace-nowrap"
                            >
                              {Math.round(
                                model.token_limits.context_window_tokens / 1000,
                              )}
                              k ctx
                            </Badge>
                          )}
                        </div>

                        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs tabular-nums text-muted-foreground">
                          {modelStats && modelStats.request_count > 0 ? (
                            <>
                              <span className="font-medium text-foreground">
                                {formatCompactCount(modelStats.request_count)}{" "}
                                lượt
                              </span>
                              <span>
                                ·{" "}
                                {Math.round(
                                  (modelStats.success_count /
                                    modelStats.request_count) *
                                    100,
                                )}
                                % OK
                              </span>
                              {modelStats.total_tokens > 0 && (
                                <span>
                                  ·{" "}
                                  {formatCompactCount(modelStats.total_tokens)}{" "}
                                  tok
                                </span>
                              )}
                              {modelStats.avg_latency_ms != null && (
                                <span>
                                  · {formatLatencyMs(modelStats.avg_latency_ms)}
                                </span>
                              )}
                            </>
                          ) : (
                            <span>Chưa có lượt gọi</span>
                          )}
                        </div>

                        {testResult && (
                          <div
                            className={cn(
                              "rounded-md border px-2.5 py-1.5 text-xs flex items-start gap-1.5 min-w-0",
                              testResult.ok
                                ? "border-emerald-500/25 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
                                : "border-destructive/25 bg-destructive/10 text-destructive",
                            )}
                            title={testResult.detail}
                          >
                            {testResult.ok ? (
                              <CheckCircle2 className="size-3.5 shrink-0 mt-0.5" />
                            ) : (
                              <XCircle className="size-3.5 shrink-0 mt-0.5" />
                            )}
                            <div className="min-w-0 flex-1 leading-snug">
                              <div className="font-medium flex flex-wrap items-center gap-x-1.5">
                                <span>{testResult.ok ? "OK" : "Lỗi"}</span>
                                <span className="font-mono">
                                  {testResult.latencyMs}ms
                                </span>
                                {testResult.dimension ? (
                                  <span className="font-mono">
                                    · {testResult.dimension}d
                                  </span>
                                ) : null}
                              </div>
                              {!testResult.ok && (
                                <p className="text-xs opacity-90 line-clamp-2 break-words mt-0.5">
                                  {testResult.detail}
                                </p>
                              )}
                            </div>
                          </div>
                        )}
                      </div>

                      <div className="pt-2 border-t border-border/50 flex items-center justify-between gap-2">
                        <Button
                          variant="outline"
                          size="sm"
                          className="h-8 gap-1.5 text-xs whitespace-nowrap"
                          disabled={isTesting}
                          onClick={() => void handleTestModel(model)}
                        >
                          {isTesting ? (
                            <Loader2 className="size-3 animate-spin" />
                          ) : (
                            <FlaskConical className="size-3" />
                          )}
                          <span>{isTesting ? "Đang test..." : "Test"}</span>
                        </Button>
                        <div className="flex items-center gap-1">
                          <CopyButton
                            value={model.model_name}
                            label="Model ID"
                          />
                          <Button
                            variant="ghost"
                            size="sm"
                            className="size-7 p-0 text-muted-foreground hover:text-destructive"
                            onClick={() => setModelToDelete(model)}
                            aria-label={`Xóa ${model.model_name}`}
                          >
                            <Trash2 className="size-3.5" />
                          </Button>
                        </div>
                      </div>
                    </CardContent>
                  </Card>
                );
              })}
            </div>
          )}

          {quickAddModels.length > 0 && (
            <div className="pt-3 border-t border-border/50 space-y-2.5">
              <div className="text-xs font-medium text-muted-foreground">
                Chưa thêm ({quickAddModels.length}):
              </div>
              <div className="flex flex-wrap gap-2">
                {quickAddModels.slice(0, 18).map((modelId) => (
                  <Button
                    key={modelId}
                    variant="outline"
                    size="sm"
                    className="h-8 max-w-full gap-1.5 text-xs font-mono bg-muted/20 hover:bg-muted/50"
                    disabled={importingModelId === modelId}
                    onClick={() => {
                      if (keys.length === 0) {
                        setShowAddKeyForm(true);
                        toast.error(
                          "Thêm ít nhất 1 API Key ở phía trên trước khi kích hoạt model.",
                        );
                        return;
                      }
                      void handleQuickImportModel(modelId);
                    }}
                  >
                    {importingModelId === modelId ? (
                      <Loader2 className="size-3 shrink-0 animate-spin" />
                    ) : (
                      <Plus className="size-3 shrink-0 text-primary" />
                    )}
                    <span className="truncate">{modelId}</span>
                  </Button>
                ))}
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Modals */}
      <AddApiKeyDialog
        open={showAddKeyForm}
        onOpenChange={setShowAddKeyForm}
        connectionId={connection.id}
        providerLabel={
          builtInPreset ? builtInPreset.shortLabel : connection.name
        }
        existingKeyCount={keys.length}
        builtInPreset={builtInPreset}
        resiliencePolicy={resilienceQuery.data?.policy}
      />

      <ConnectionFormDialog
        open={editOpen}
        onOpenChange={setEditOpen}
        connection={connection}
      />

      <AddModelDialog
        open={addModelOpen}
        onOpenChange={setAddModelOpen}
        connection={connection}
        prefillModelName={prefillModelName}
        defaultCapability={effectiveCapability}
      />

      {capacityModel && (
        <ModelCapacityDialog
          open={Boolean(capacityModel)}
          onOpenChange={(open) => {
            if (!open) setCapacityModel(null);
          }}
          connectionId={connection.id}
          model={capacityModel}
        />
      )}

      {renamingModel && (
        <ModelDisplayNameDialog
          open={Boolean(renamingModel)}
          onOpenChange={(open) => {
            if (!open) setRenamingModel(null);
          }}
          connectionId={connection.id}
          model={renamingModel}
        />
      )}

      {reasoningModel && (
        <ReasoningPolicyDialog
          open={Boolean(reasoningModel)}
          onOpenChange={(open) => {
            if (!open) setReasoningModel(null);
          }}
          connectionId={connection.id}
          model={reasoningModel}
        />
      )}

      {probingModel && (
        <ModelProbeDialog
          open={Boolean(probingModel)}
          onOpenChange={(open) => {
            if (!open) setProbingModel(null);
          }}
          model={probingModel}
        />
      )}

      <QuotaPolicyDialog
        open={quotaDialogOpen}
        onOpenChange={setQuotaDialogOpen}
        policy={resilienceQuery.data?.policy}
        ownerName={connection.shared_key_owner_name}
        saving={updateResilienceMutation.isPending}
        onSave={handleSaveQuotaPolicy}
      />

      <ConfirmDialog
        open={deleteConnOpen}
        onOpenChange={setDeleteConnOpen}
        title="Xóa nhà cung cấp AI?"
        description={`Bạn có chắc muốn xóa "${connection.name}"? Hành động này không thể hoàn tác.`}
        confirmLabel="Xóa"
        confirmVariant="destructive"
        onConfirm={handleDeleteConnection}
      />

      <ConfirmDialog
        open={Boolean(modelToDelete)}
        onOpenChange={(open) => {
          if (!open) setModelToDelete(null);
        }}
        title="Xóa model khỏi nhà cung cấp?"
        description={
          modelToDelete
            ? `Bạn có chắc muốn xóa model "${modelToDelete.model_name}"?`
            : ""
        }
        confirmLabel="Xóa"
        confirmVariant="destructive"
        onConfirm={handleDeleteModel}
      />
    </div>
  );
}
