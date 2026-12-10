import { useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  CheckCircle2,
  Eye,
  Loader2,
  Save,
  ShieldCheck,
  Undo2,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import {
  type AssistantResponse,
  assistantKeys,
  useUpdateAssistantMutation,
} from "@/api/assistants";
import { ApiProblemError } from "@/api/client";
import {
  useConnectionsQuery,
  useModelDefaultsQuery,
  useProvidersQuery,
} from "@/api/modelops";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { formatProviderLabel } from "@/lib/default-models";
import { buildAssistantPayload, initialState } from "./assistant-form-state";

function normalizeIds(ids: string[] | null | undefined): string[] | null {
  if (ids == null) return null;
  const cleaned = Array.from(
    new Set(ids.map((id) => id.trim()).filter(Boolean)),
  );
  return cleaned;
}

export function AssistantVisibleModelsTab({
  workspaceId,
  assistant,
}: {
  workspaceId: string;
  assistant: AssistantResponse;
}) {
  const queryClient = useQueryClient();
  const updateMutation = useUpdateAssistantMutation(workspaceId);
  const { data: providers = [], isLoading: loadingProviders } =
    useProvidersQuery(true);
  const { data: connections = [], isLoading: loadingConnections } =
    useConnectionsQuery(true);
  const { data: systemDefaults } = useModelDefaultsQuery(true);

  const connectionActiveMap = useMemo(() => {
    const map = new Map<string, boolean>();
    for (const conn of connections) {
      map.set(conn.id, Boolean(conn.is_active));
    }
    return map;
  }, [connections]);

  const activeChatModels = useMemo(() => {
    return providers.filter((p) => {
      if (p.is_connection) return false;
      if (!p.is_active) return false;
      if (p.parent_id && !connectionActiveMap.get(p.parent_id)) return false;
      return (p.capabilities as string[] | undefined)?.includes("chat");
    });
  }, [providers, connectionActiveMap]);

  const serverVisibleIds = useMemo(
    () => normalizeIds(assistant.rag_policy?.visible_chat_provider_ids),
    [assistant.rag_policy?.visible_chat_provider_ids],
  );
  const serverFallbackIds = useMemo(
    () => normalizeIds(assistant.rag_policy?.fallback_chat_provider_ids) ?? [],
    [assistant.rag_policy?.fallback_chat_provider_ids],
  );
  const [draftState, setDraftState] = useState<{
    revision: number;
    ids: string[] | null;
  } | null>(null);
  const [fallbackDraftState, setFallbackDraftState] = useState<{
    revision: number;
    ids: string[];
  } | null>(null);
  const editedIds =
    draftState?.revision === assistant.revision ? draftState.ids : undefined;
  const editedFallbackIds =
    fallbackDraftState?.revision === assistant.revision
      ? fallbackDraftState.ids
      : undefined;

  const effectiveVisibleIds =
    editedIds !== undefined ? editedIds : serverVisibleIds;
  const effectiveFallbackIds =
    editedFallbackIds !== undefined ? editedFallbackIds : serverFallbackIds;

  const modelById = useMemo(
    () => new Map(activeChatModels.map((m) => [m.id, m])),
    [activeChatModels],
  );
  const availableFallbackOptions = useMemo(
    () => activeChatModels.filter((m) => !effectiveFallbackIds.includes(m.id)),
    [activeChatModels, effectiveFallbackIds],
  );

  const visibleIdSet = useMemo(() => {
    if (effectiveVisibleIds === null) {
      return new Set(activeChatModels.map((m) => m.id));
    }
    return new Set(effectiveVisibleIds);
  }, [effectiveVisibleIds, activeChatModels]);

  const selectedCount = useMemo(
    () => activeChatModels.filter((m) => visibleIdSet.has(m.id)).length,
    [activeChatModels, visibleIdSet],
  );
  const isEmptySelection = effectiveVisibleIds !== null && selectedCount === 0;

  const defaultProviderId =
    assistant.chat_provider_id ?? systemDefaults?.chat_provider_id ?? null;

  const isVisibleDirty = useMemo(() => {
    if (editedIds === undefined) return false;
    if (editedIds === null && serverVisibleIds === null) return false;
    if (editedIds === null || serverVisibleIds === null) return true;
    if (editedIds.length !== serverVisibleIds.length) return true;
    return editedIds.some((id, idx) => id !== serverVisibleIds[idx]);
  }, [editedIds, serverVisibleIds]);

  const isFallbackDirty = useMemo(() => {
    if (editedFallbackIds === undefined) return false;
    if (editedFallbackIds.length !== serverFallbackIds.length) return true;
    return editedFallbackIds.some((id, idx) => id !== serverFallbackIds[idx]);
  }, [editedFallbackIds, serverFallbackIds]);

  const isDirty = isVisibleDirty || isFallbackDirty;

  const handleToggleModel = (providerId: string, checked: boolean) => {
    const activeIds = activeChatModels.map((m) => m.id);
    const nextSet = new Set(
      effectiveVisibleIds === null
        ? activeIds
        : effectiveVisibleIds.filter((id) => activeIds.includes(id)),
    );
    if (checked) {
      nextSet.add(providerId);
    } else {
      nextSet.delete(providerId);
    }
    const ordered = activeIds.filter((id) => nextSet.has(id));
    setDraftState({
      revision: assistant.revision,
      ids: ordered.length === activeIds.length ? null : ordered,
    });
  };

  const handleSelectAll = () => {
    setDraftState({ revision: assistant.revision, ids: null });
  };

  const handleKeepDefaultOnly = () => {
    const targetId = defaultProviderId ?? activeChatModels[0]?.id ?? null;
    if (!targetId) return;
    setDraftState({ revision: assistant.revision, ids: [targetId] });
  };

  const handleReset = () => {
    setDraftState(null);
    setFallbackDraftState(null);
  };

  const handleAddFallback = (providerId: string) => {
    if (!providerId || effectiveFallbackIds.includes(providerId)) return;
    if (effectiveFallbackIds.length >= 5) return;
    setFallbackDraftState({
      revision: assistant.revision,
      ids: [...effectiveFallbackIds, providerId],
    });
  };

  const handleRemoveFallback = (providerId: string) => {
    setFallbackDraftState({
      revision: assistant.revision,
      ids: effectiveFallbackIds.filter((id) => id !== providerId),
    });
  };

  const handleMoveFallback = (index: number, delta: -1 | 1) => {
    const target = index + delta;
    if (target < 0 || target >= effectiveFallbackIds.length) return;
    const next = [...effectiveFallbackIds];
    const [moved] = next.splice(index, 1);
    if (!moved) return;
    next.splice(target, 0, moved);
    setFallbackDraftState({ revision: assistant.revision, ids: next });
  };

  const handleSave = async () => {
    if (!isDirty || isEmptySelection || updateMutation.isPending) return;
    const basePayload = buildAssistantPayload(
      initialState(assistant),
      assistant.rag_policy,
    );
    try {
      const updated = await updateMutation.mutateAsync({
        assistantId: assistant.id,
        data: {
          ...basePayload,
          rag_policy: {
            ...basePayload.rag_policy,
            visible_chat_provider_ids: effectiveVisibleIds,
            fallback_chat_provider_ids: effectiveFallbackIds,
          },
          expected_revision: assistant.revision,
        },
      });
      setDraftState(null);
      setFallbackDraftState(null);
      toast.success(`Đã lưu cấu hình mô hình cho "${updated.name}".`);
    } catch (err: unknown) {
      if (
        err instanceof ApiProblemError &&
        err.code === "assistant_revision_conflict"
      ) {
        await queryClient.invalidateQueries({
          queryKey: assistantKeys.detail(workspaceId, assistant.id),
        });
        toast.error(
          "Cấu hình trợ lý vừa thay đổi ở nơi khác. Hãy tải lại và lưu lại.",
        );
        return;
      }
      toast.error(
        err instanceof Error
          ? err.message
          : "Không lưu được danh sách mô hình hiển thị.",
      );
    }
  };

  const isLoading = loadingProviders || loadingConnections;

  return (
    <div className="space-y-4">
      <Card className="shadow-2xs">
        <CardHeader className="pb-4 border-b border-border/60">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <Eye className="size-4 text-primary" />
              <CardTitle className="text-sm font-semibold">
                Mô hình hiển thị khi hỏi đáp
              </CardTitle>
              <Badge
                variant={effectiveVisibleIds === null ? "secondary" : "outline"}
                className="h-5 px-1.5 text-xs font-normal"
              >
                {effectiveVisibleIds === null
                  ? `Tất cả (${activeChatModels.length})`
                  : `${selectedCount}/${activeChatModels.length}`}
              </Badge>
              {isDirty ? (
                <Badge
                  variant="outline"
                  className="h-5 px-1.5 text-xs font-normal text-amber-600 border-amber-300 bg-amber-50 dark:bg-amber-950/40"
                >
                  Chưa lưu
                </Badge>
              ) : null}
            </div>

            {!isLoading && activeChatModels.length > 1 ? (
              <div className="flex items-center gap-1.5">
                {effectiveVisibleIds !== null ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="h-7 px-2 text-xs text-muted-foreground hover:text-foreground cursor-pointer"
                    onClick={handleSelectAll}
                    disabled={updateMutation.isPending}
                  >
                    Hiện tất cả
                  </Button>
                ) : null}
                {defaultProviderId &&
                !(
                  effectiveVisibleIds?.length === 1 &&
                  effectiveVisibleIds[0] === defaultProviderId
                ) ? (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="h-7 px-2 text-xs cursor-pointer"
                    onClick={handleKeepDefaultOnly}
                    disabled={updateMutation.isPending}
                  >
                    Chỉ giữ mặc định
                  </Button>
                ) : null}
              </div>
            ) : null}
          </div>
          <CardDescription className="text-xs mt-1">
            Chọn những mô hình Trò chuyện được phép xuất hiện trong danh sách
            chọn model của trợ lý <strong>{assistant.name}</strong> (áp dụng cho
            cả trang Hội thoại nội bộ và chatbot công khai).
          </CardDescription>
        </CardHeader>

        <CardContent className="p-0 divide-y divide-border/60">
          {isLoading ? (
            <div className="p-5 space-y-3">
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
            </div>
          ) : activeChatModels.length === 0 ? (
            <p className="p-5 text-xs text-muted-foreground">
              Chưa có mô hình Trò chuyện nào đang hoạt động.
            </p>
          ) : (
            activeChatModels.map((model) => {
              const checked = visibleIdSet.has(model.id);
              const primaryTitle =
                model.display_name?.trim() || model.model_name;
              const showModelId =
                Boolean(model.display_name?.trim()) &&
                model.display_name?.trim() !== model.model_name;
              const providerText = formatProviderLabel(model);
              const isDefaultModel = defaultProviderId === model.id;

              return (
                <div
                  key={model.id}
                  className="px-4 py-3 sm:px-5 flex items-center justify-between gap-4 hover:bg-muted/25 transition-colors"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="truncate text-sm font-medium text-foreground">
                        {primaryTitle}
                      </span>
                      {isDefaultModel ? (
                        <Badge
                          variant="secondary"
                          className="h-5 px-1.5 text-xs font-normal bg-primary/10 text-primary border-primary/20 shrink-0"
                        >
                          Mặc định
                        </Badge>
                      ) : null}
                    </div>
                    <p className="truncate text-xs text-muted-foreground mt-0.5">
                      {showModelId
                        ? `${model.model_name} · ${providerText}`
                        : providerText}
                    </p>
                  </div>
                  <Switch
                    checked={checked}
                    disabled={updateMutation.isPending}
                    onCheckedChange={(next) =>
                      handleToggleModel(model.id, next)
                    }
                    aria-label={`Hiển thị mô hình ${primaryTitle}`}
                  />
                </div>
              );
            })
          )}
        </CardContent>
      </Card>

      <Card className="shadow-2xs">
        <CardHeader className="pb-4 border-b border-border/60">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <ShieldCheck className="size-4 text-primary" />
              <CardTitle className="text-sm font-semibold">
                Mô hình dự phòng khi gặp sự cố
              </CardTitle>
              <Badge
                variant={
                  effectiveFallbackIds.length > 0 ? "secondary" : "outline"
                }
                className="h-5 px-1.5 text-xs font-normal"
              >
                {effectiveFallbackIds.length > 0
                  ? `${effectiveFallbackIds.length} dự phòng`
                  : "Chưa bật"}
              </Badge>
            </div>
          </div>
          <CardDescription className="text-xs mt-1">
            Khi mô hình đang chọn gặp sự cố kết nối, quá tải (503/429) hoặc hết
            hạn mức, trợ lý tự động chuyển lần lượt theo thứ tự bên dưới (tối đa
            5 mô hình).
          </CardDescription>
        </CardHeader>

        <CardContent className="p-4 sm:p-5 space-y-3">
          {isLoading ? (
            <Skeleton className="h-10 w-full" />
          ) : (
            <>
              {effectiveFallbackIds.length === 0 ? (
                <p className="text-xs text-muted-foreground">
                  Chưa chọn mô hình dự phòng. Nếu mô hình chính gặp lỗi tạm thời
                  từ nhà cung cấp, người dùng sẽ nhận thông báo thử lại.
                </p>
              ) : (
                <div className="divide-y divide-border/60 rounded-lg border border-border/70">
                  {effectiveFallbackIds.map((pid, idx) => {
                    const model = modelById.get(pid);
                    const primaryTitle = model
                      ? model.display_name?.trim() || model.model_name
                      : "Mô hình không còn hoạt động";
                    const providerText = model
                      ? formatProviderLabel(model)
                      : "Nên gỡ bỏ khỏi danh sách dự phòng";

                    return (
                      <div
                        key={pid}
                        className="px-3.5 py-2.5 flex items-center justify-between gap-3"
                      >
                        <div className="flex items-center gap-2.5 min-w-0">
                          <Badge
                            variant="outline"
                            className="h-5 px-1.5 text-xs font-medium tabular-nums shrink-0"
                          >
                            #{idx + 1}
                          </Badge>
                          <div className="min-w-0">
                            <p className="truncate text-sm font-medium text-foreground">
                              {primaryTitle}
                            </p>
                            <p className="truncate text-xs text-muted-foreground">
                              {providerText}
                            </p>
                          </div>
                        </div>

                        <div className="flex items-center gap-1 shrink-0">
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            className="size-7 p-0 text-muted-foreground hover:text-foreground"
                            disabled={idx === 0 || updateMutation.isPending}
                            onClick={() => handleMoveFallback(idx, -1)}
                            title="Ưu tiên cao hơn"
                          >
                            <ArrowUp className="size-3.5" />
                          </Button>
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            className="size-7 p-0 text-muted-foreground hover:text-foreground"
                            disabled={
                              idx === effectiveFallbackIds.length - 1 ||
                              updateMutation.isPending
                            }
                            onClick={() => handleMoveFallback(idx, 1)}
                            title="Ưu tiên thấp hơn"
                          >
                            <ArrowDown className="size-3.5" />
                          </Button>
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            className="size-7 p-0 text-muted-foreground hover:text-destructive"
                            disabled={updateMutation.isPending}
                            onClick={() => handleRemoveFallback(pid)}
                            title="Gỡ khỏi dự phòng"
                          >
                            <X className="size-3.5" />
                          </Button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}

              {effectiveFallbackIds.length < 5 &&
              availableFallbackOptions.length > 0 ? (
                <Select
                  value=""
                  onValueChange={handleAddFallback}
                  disabled={updateMutation.isPending}
                >
                  <SelectTrigger className="w-full sm:w-80 h-9 text-sm">
                    <SelectValue placeholder="Thêm mô hình dự phòng..." />
                  </SelectTrigger>
                  <SelectContent>
                    {availableFallbackOptions.map((model) => {
                      const title =
                        model.display_name?.trim() || model.model_name;
                      const providerText = formatProviderLabel(model);
                      return (
                        <SelectItem key={model.id} value={model.id}>
                          {title} · {providerText}
                        </SelectItem>
                      );
                    })}
                  </SelectContent>
                </Select>
              ) : null}
            </>
          )}
        </CardContent>
      </Card>

      {!isLoading ? (
        <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-3 pt-1">
          <div className="flex items-center gap-2 text-xs">
            {isEmptySelection ? (
              <span className="text-destructive font-medium flex items-center gap-1.5">
                <AlertTriangle className="size-3.5" />
                Cần bật ít nhất một mô hình hiển thị khi hỏi đáp
              </span>
            ) : isDirty ? (
              <span className="text-amber-600 font-medium flex items-center gap-1.5">
                <AlertTriangle className="size-3.5" />
                Có thay đổi chưa lưu
              </span>
            ) : (
              <span className="text-muted-foreground flex items-center gap-1.5">
                <CheckCircle2 className="size-3.5 text-primary" />
                Đã lưu theo cấu hình trợ lý
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            {isDirty ? (
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-8 text-xs gap-1.5 cursor-pointer"
                disabled={updateMutation.isPending}
                onClick={handleReset}
              >
                <Undo2 className="size-3.5" />
                <span>Hủy thay đổi</span>
              </Button>
            ) : null}
            <Button
              type="button"
              size="sm"
              className="h-8 text-xs gap-1.5 cursor-pointer"
              disabled={
                !isDirty || isEmptySelection || updateMutation.isPending
              }
              onClick={() => void handleSave()}
            >
              {updateMutation.isPending ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Save className="size-3.5" />
              )}
              <span>
                {updateMutation.isPending ? "Đang lưu..." : "Lưu thay đổi"}
              </span>
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
