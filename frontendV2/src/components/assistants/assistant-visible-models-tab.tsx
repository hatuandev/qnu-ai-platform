import { useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  Eye,
  Loader2,
  Save,
  Undo2,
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
  const [draftState, setDraftState] = useState<{
    revision: number;
    ids: string[] | null;
  } | null>(null);
  const editedIds =
    draftState?.revision === assistant.revision ? draftState.ids : undefined;

  const effectiveVisibleIds =
    editedIds !== undefined ? editedIds : serverVisibleIds;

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

  const isDirty = useMemo(() => {
    if (editedIds === undefined) return false;
    if (editedIds === null && serverVisibleIds === null) return false;
    if (editedIds === null || serverVisibleIds === null) return true;
    if (editedIds.length !== serverVisibleIds.length) return true;
    return editedIds.some((id, idx) => id !== serverVisibleIds[idx]);
  }, [editedIds, serverVisibleIds]);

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
            visible_chat_provider_ids:
              editedIds === undefined ? null : editedIds,
          },
          expected_revision: assistant.revision,
        },
      });
      setDraftState(null);
      toast.success(`Đã lưu danh sách mô hình hiển thị cho "${updated.name}".`);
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
