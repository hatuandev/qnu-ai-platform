import { Link, useNavigate } from "@tanstack/react-router";
import {
  Activity,
  ArrowUpDown,
  Binary,
  ChevronRight,
  Cpu,
  Loader2,
  MoreHorizontal,
  Pencil,
  Plus,
  RefreshCw,
  ScanText,
  Server,
  Trash2,
} from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import {
  useConnectionsQuery,
  useCreateConnectionMutation,
  useDeleteConnectionMutation,
  useProvidersQuery,
  useUpdateConnectionMutation,
} from "@/api/modelops/queries";
import type { Capability, Connection } from "@/api/modelops/types";
import { ConfirmDialog } from "@/components/admin/confirm-dialog";
import { DataPagination } from "@/components/admin/data-pagination";
import { DebouncedSearchInput } from "@/components/admin/debounced-search-input";
import { EmptyState } from "@/components/admin/empty-state";
import { KpiMetric } from "@/components/admin/kpi-metric";
import { PageHeader } from "@/components/admin/page-header";
import { ConnectionFormDialog } from "@/components/modelops/connection-form-dialog";
import {
  ENGINE_PROTOCOLS,
  normalizeEngineProtocol,
} from "@/components/modelops/constants";
import {
  type BuiltInProviderPreset,
  detectProviderBrand,
  getBuiltInConnectionName,
  getBuiltInProvidersForSection,
  matchBuiltInPreset,
  ProviderBrandIcon,
} from "@/components/modelops/provider-brand";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";

type SectionMeta = {
  eyebrow: string;
  title: string;
  description: string;
  addLabel: string;
  emptyTitle: string;
  emptyDescription: string;
  icon: typeof Server;
};

const SECTION_META: Record<Capability, SectionMeta> = {
  chat: {
    eyebrow: "Hạ tầng AI",
    title: "Nhà cung cấp",
    description: "Quản lý endpoint và mô hình hội thoại LLM.",
    addLabel: "Thêm nhà cung cấp",
    emptyTitle: "Chưa có nhà cung cấp hội thoại",
    emptyDescription:
      "Thêm endpoint vLLM, SGLang, llama.cpp, Ollama hoặc OpenAI Compatible.",
    icon: Server,
  },
  embedding: {
    eyebrow: "Hạ tầng AI",
    title: "Embedding",
    description: "Quản lý dịch vụ tạo vector cho kho tri thức.",
    addLabel: "Thêm Embedding",
    emptyTitle: "Chưa có dịch vụ Embedding",
    emptyDescription: "Kết nối máy chủ phục vụ mô hình Embedding (VD: BGE-M3).",
    icon: Binary,
  },
  rerank: {
    eyebrow: "Hạ tầng AI",
    title: "Reranker",
    description: "Quản lý dịch vụ tái xếp hạng bằng chứng RAG.",
    addLabel: "Thêm Reranker",
    emptyTitle: "Chưa có dịch vụ Reranker",
    emptyDescription: "Kết nối endpoint Rerank để tăng độ chính xác truy hồi.",
    icon: ArrowUpDown,
  },
  ocr: {
    eyebrow: "Hạ tầng AI",
    title: "OCR",
    description: "Quản lý dịch vụ bóc tách tài liệu PDF và ảnh scan.",
    addLabel: "Thêm OCR",
    emptyTitle: "Chưa có dịch vụ OCR",
    emptyDescription: "Kết nối MinerU PDF OCR hoặc dịch vụ OCR tương thích.",
    icon: ScanText,
  },
};

function statusMeta(status: Connection["last_probe_status"]) {
  switch (status) {
    case "success":
      return {
        label: "Kết nối tốt",
        dot: "bg-emerald-500",
      };
    case "failed":
      return {
        label: "Lỗi kết nối",
        dot: "bg-destructive",
      };
    case "stale":
      return {
        label: "Cần kiểm tra lại",
        dot: "bg-amber-500",
      };
    default:
      return {
        label: "Chưa kiểm tra",
        dot: "bg-muted-foreground/50",
      };
  }
}

function matchesSection(conn: Connection, section: Capability): boolean {
  const caps = conn.capabilities ?? [];
  if (caps.length > 0) {
    return caps.includes(section);
  }
  const proto = normalizeEngineProtocol(conn.api_type, conn.provider_type);
  if (section === "ocr") {
    return proto === "mineru" || proto === "mistral";
  }
  if (section === "chat") {
    return proto !== "mineru" && proto !== "mistral";
  }
  return false;
}

const connectionGrid =
  "grid grid-cols-1 items-stretch gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4";

export function ProviderGridView({ section }: { section: Capability }) {
  const meta = SECTION_META[section];
  const navigate = useNavigate();
  const { data, isLoading, refetch, isFetching } = useConnectionsQuery();
  const { data: allModelsData } = useProvidersQuery();
  const createConnectionMutation = useCreateConnectionMutation();
  const updateConnectionMutation = useUpdateConnectionMutation();
  const deleteConnectionMutation = useDeleteConnectionMutation();

  const allConnections = useMemo(
    () => (Array.isArray(data) ? data : []),
    [data],
  );
  const sectionConnections = useMemo(
    () => allConnections.filter((conn) => matchesSection(conn, section)),
    [allConnections, section],
  );

  const sectionModelCounts = useMemo(() => {
    const counts = new Map<string, { total: number; active: number }>();
    if (!Array.isArray(allModelsData)) return counts;
    for (const m of allModelsData) {
      if (!m.parent_id || !m.capabilities.includes(section)) continue;
      const cur = counts.get(m.parent_id) ?? { total: 0, active: 0 };
      cur.total += 1;
      if (m.is_active) cur.active += 1;
      counts.set(m.parent_id, cur);
    }
    return counts;
  }, [allModelsData, section]);

  const [search, setSearch] = useState("");
  const [selectedProtocol, setSelectedProtocol] = useState<string>("all");
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [togglingId, setTogglingId] = useState<string | null>(null);
  const [openingPresetId, setOpeningPresetId] = useState<string | null>(null);

  const [formOpen, setFormOpen] = useState(false);
  const [editingConnection, setEditingConnection] = useState<Connection | null>(
    null,
  );
  const [connToDelete, setConnToDelete] = useState<Connection | null>(null);

  const sectionPresets = useMemo(
    () => getBuiltInProvidersForSection(section),
    [section],
  );

  const builtInConnectionMap = useMemo(() => {
    const map = new Map<BuiltInProviderPreset["id"], Connection>();
    for (const conn of sectionConnections) {
      const matched = matchBuiltInPreset(conn);
      if (matched && !map.has(matched.id)) {
        map.set(matched.id, conn);
      }
    }
    return map;
  }, [sectionConnections]);

  const builtInConnectionIds = useMemo(
    () => new Set(Array.from(builtInConnectionMap.values()).map((c) => c.id)),
    [builtInConnectionMap],
  );

  const filteredConnections = useMemo(() => {
    const q = search.trim().toLowerCase();
    return sectionConnections.filter((conn) => {
      if (sectionPresets.length > 0 && builtInConnectionIds.has(conn.id)) {
        return false;
      }
      const proto = normalizeEngineProtocol(conn.api_type, conn.provider_type);
      const matchSearch =
        !q ||
        conn.name.toLowerCase().includes(q) ||
        conn.base_url.toLowerCase().includes(q) ||
        proto.includes(q);
      const matchProto =
        selectedProtocol === "all" || proto === selectedProtocol;
      const matchStatus =
        statusFilter === "all" ||
        (statusFilter === "active" && conn.is_active) ||
        (statusFilter === "inactive" && !conn.is_active);
      return matchSearch && matchProto && matchStatus;
    });
  }, [
    sectionConnections,
    sectionPresets.length,
    builtInConnectionIds,
    search,
    selectedProtocol,
    statusFilter,
  ]);

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(12);
  const safePage = Math.min(
    page,
    Math.max(1, Math.ceil(filteredConnections.length / pageSize)),
  );
  const paginatedConnections = useMemo(
    () =>
      filteredConnections.slice((safePage - 1) * pageSize, safePage * pageSize),
    [filteredConnections, safePage, pageSize],
  );

  const handleOpenBuiltIn = async (preset: BuiltInProviderPreset) => {
    const existing = builtInConnectionMap.get(preset.id);
    if (existing) {
      void navigate({
        to: "/modelops/$connectionId",
        params: { connectionId: existing.id },
        search: { section },
      });
      return;
    }
    setOpeningPresetId(preset.id);
    try {
      const created = await createConnectionMutation.mutateAsync({
        name: getBuiltInConnectionName(preset, section),
        family: preset.family,
        api_type: preset.apiType,
        capabilities: [section],
        base_url: preset.defaultUrl,
        timeout_seconds: 60,
      });
      void navigate({
        to: "/modelops/$connectionId",
        params: { connectionId: created.id },
        search: { section },
      });
    } catch (err: unknown) {
      toast.error(
        err instanceof Error
          ? err.message
          : `Không thể khởi tạo ${preset.name}`,
      );
    } finally {
      setOpeningPresetId(null);
    }
  };

  const activeCount = useMemo(
    () => sectionConnections.filter((c) => c.is_active).length,
    [sectionConnections],
  );
  const totalModels = useMemo(
    () =>
      sectionConnections.reduce(
        (acc, c) =>
          acc +
          (Array.isArray(allModelsData)
            ? (sectionModelCounts.get(c.id)?.total ?? 0)
            : (c.model_count ?? 0)),
        0,
      ),
    [sectionConnections, sectionModelCounts, allModelsData],
  );
  const verifiedCount = useMemo(
    () =>
      sectionConnections.filter((c) => c.last_probe_status === "success")
        .length,
    [sectionConnections],
  );

  const handleToggleActive = async (conn: Connection, nextActive: boolean) => {
    setTogglingId(conn.id);
    try {
      await updateConnectionMutation.mutateAsync({
        connectionId: conn.id,
        input: { is_active: nextActive },
      });
      toast.success(
        nextActive
          ? `Đã bật "${conn.name}"`
          : `Đã tắt "${conn.name}" (đồng bộ ẩn khỏi Hội thoại)`,
      );
    } catch (err: unknown) {
      toast.error(
        err instanceof Error ? err.message : "Không thể cập nhật trạng thái",
      );
    } finally {
      setTogglingId(null);
    }
  };

  const handleDeleteConfirm = async () => {
    if (!connToDelete) return;
    try {
      await deleteConnectionMutation.mutateAsync(connToDelete.id);
      toast.success(`Đã xóa "${connToDelete.name}"`);
      setConnToDelete(null);
    } catch (err: unknown) {
      toast.error(
        err instanceof Error ? err.message : "Không thể xóa nhà cung cấp",
      );
    }
  };

  return (
    <div className="w-full max-w-[1600px] mx-auto px-4 py-6 sm:px-6 sm:py-7 lg:px-8 space-y-5 sm:space-y-6 min-w-0 overflow-x-hidden">
      <PageHeader
        eyebrow={meta.eyebrow}
        title={meta.title}
        description={meta.description}
        actions={
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              className="h-9 gap-1.5 text-sm"
              onClick={() => void refetch()}
              disabled={isFetching}
            >
              <RefreshCw
                className={cn("size-3.5", isFetching && "animate-spin")}
              />
              <span>Làm mới</span>
            </Button>
            <Button
              size="sm"
              className="h-9 gap-1.5 text-sm shadow-2xs"
              onClick={() => {
                setEditingConnection(null);
                setFormOpen(true);
              }}
            >
              <Plus className="size-3.5" />
              <span>{meta.addLabel}</span>
            </Button>
          </div>
        }
      />

      {/* Compact KPI bar */}
      <Card className="overflow-hidden border border-border/70 bg-card shadow-2xs">
        <CardContent className="grid p-0 sm:grid-cols-3 divide-y sm:divide-y-0 sm:divide-x divide-border/60">
          <KpiMetric
            icon={meta.icon}
            label="Tổng điểm kết nối"
            value={`${activeCount} / ${sectionConnections.length}`}
          />
          <KpiMetric
            icon={Cpu}
            label="Mô hình đã đăng ký"
            value={String(totalModels)}
          />
          <KpiMetric
            icon={Activity}
            label="Đã xác thực kết nối"
            value={`${verifiedCount} / ${sectionConnections.length}`}
          />
        </CardContent>
      </Card>

      {/* Built-in Free-Tier Providers (Cloudflare, Gemini, OpenRouter, NVIDIA) */}
      {sectionPresets.length > 0 && (
        <div className="space-y-3">
          <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between sm:gap-2">
            <h2 className="text-base font-semibold text-foreground">
              Nhà cung cấp tích hợp sẵn
            </h2>
            <span className="text-xs text-muted-foreground">
              1 bấm để mở · Quản lý nhiều API Key & xoay vòng
            </span>
          </div>
          <div className="grid grid-cols-1 items-stretch gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {sectionPresets.map((preset) => {
              const existing = builtInConnectionMap.get(preset.id);
              const isOpening = openingPresetId === preset.id;
              const activeKeys = existing?.active_keys_count ?? 0;
              const isConnected = Boolean(
                existing?.is_active && activeKeys > 0,
              );
              return (
                <Card
                  key={preset.id}
                  className={cn(
                    "group h-full min-w-0 overflow-hidden border border-border/70 bg-card transition-all hover:border-primary/40 hover:shadow-sm",
                    existing && !existing.is_active && "opacity-75 bg-muted/20",
                  )}
                >
                  <CardContent className="p-4 h-full flex items-center justify-between gap-2 min-w-0">
                    <button
                      type="button"
                      disabled={isOpening}
                      onClick={() => void handleOpenBuiltIn(preset)}
                      className="flex items-center gap-3 min-w-0 flex-1 text-left cursor-pointer disabled:opacity-60"
                    >
                      <div className="size-10 rounded-lg border border-border/70 bg-background flex items-center justify-center shrink-0">
                        {isOpening ? (
                          <Loader2 className="size-5 animate-spin text-primary" />
                        ) : (
                          <ProviderBrandIcon brand={preset.id} size={22} />
                        )}
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="font-semibold text-sm text-foreground group-hover:text-primary transition-colors truncate">
                          {preset.shortLabel}
                        </div>
                        <div className="mt-0.5 flex items-center gap-1.5 text-xs">
                          <span
                            className={cn(
                              "size-1.5 rounded-full shrink-0",
                              isConnected
                                ? "bg-emerald-500"
                                : existing
                                  ? "bg-amber-500"
                                  : "bg-muted-foreground/40",
                            )}
                          />
                          <span
                            className={cn(
                              "truncate",
                              isConnected
                                ? "text-emerald-700 dark:text-emerald-400 font-medium"
                                : "text-muted-foreground",
                            )}
                          >
                            {isConnected
                              ? `${activeKeys} khóa · ${
                                  existing && Array.isArray(allModelsData)
                                    ? (sectionModelCounts.get(existing.id)
                                        ?.total ?? 0)
                                    : (existing?.model_count ?? 0)
                                } model`
                              : existing
                                ? existing.is_active
                                  ? "0 khóa"
                                  : "Đang tắt"
                                : "Thêm khóa"}
                          </span>
                        </div>
                      </div>
                    </button>

                    {existing ? (
                      <Switch
                        checked={existing.is_active}
                        disabled={togglingId === existing.id}
                        aria-label={`Bật hoặc tắt ${existing.name}`}
                        onCheckedChange={(checked) =>
                          void handleToggleActive(existing, checked)
                        }
                      />
                    ) : (
                      <ChevronRight className="size-4 text-muted-foreground group-hover:text-primary shrink-0 transition-colors" />
                    )}
                  </CardContent>
                </Card>
              );
            })}
          </div>
        </div>
      )}

      {/* Flat Filter Bar */}
      <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-3 pb-3 border-b border-border/60">
        <DebouncedSearchInput
          value={search}
          onChange={setSearch}
          placeholder="Tìm tên, endpoint, giao thức..."
          containerClassName="w-full lg:flex-1 lg:max-w-md min-w-0"
          className="w-full h-9 text-base sm:text-sm"
        />
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:flex lg:flex-nowrap lg:items-center gap-2.5 shrink-0">
          <Select value={selectedProtocol} onValueChange={setSelectedProtocol}>
            <SelectTrigger className="h-9 w-full lg:w-auto lg:min-w-[195px] whitespace-nowrap text-sm">
              <SelectValue placeholder="Tất cả giao thức" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Tất cả giao thức</SelectItem>
              {Object.values(ENGINE_PROTOCOLS).map((proto) => (
                <SelectItem key={proto.id} value={proto.id}>
                  {proto.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          <Select value={statusFilter} onValueChange={setStatusFilter}>
            <SelectTrigger className="h-9 w-full lg:w-auto lg:min-w-[185px] whitespace-nowrap text-sm">
              <SelectValue placeholder="Tất cả trạng thái" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Tất cả trạng thái</SelectItem>
              <SelectItem value="active">Đang bật</SelectItem>
              <SelectItem value="inactive">Đang tắt</SelectItem>
            </SelectContent>
          </Select>
        </div>
      </div>

      {/* Grid Cards directly on page canvas (Zero Box-in-Box) */}
      {isLoading ? (
        <div className={connectionGrid}>
          {["sk-1", "sk-2", "sk-3"].map((id) => (
            <Card key={id} className="h-full min-w-0 border-border/60">
              <CardContent className="flex items-center gap-3 p-4">
                <Skeleton className="size-10 shrink-0" />
                <div className="flex-1 space-y-1.5">
                  <Skeleton className="h-4 w-2/3" />
                  <Skeleton className="h-3 w-1/2" />
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      ) : filteredConnections.length === 0 ? (
        <Card className="border-border/70">
          <CardContent className="py-12">
            <EmptyState
              icon={meta.icon}
              title={
                sectionConnections.length === 0
                  ? meta.emptyTitle
                  : "Không tìm thấy kết nối phù hợp"
              }
              description={
                sectionConnections.length === 0
                  ? meta.emptyDescription
                  : "Thử thay đổi từ khóa tìm kiếm hoặc bộ lọc giao thức."
              }
              action={
                sectionConnections.length === 0
                  ? {
                      label: meta.addLabel,
                      onClick: () => {
                        setEditingConnection(null);
                        setFormOpen(true);
                      },
                    }
                  : undefined
              }
            />
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-4">
          <div className={connectionGrid}>
            {paginatedConnections.map((conn) => {
              const brand = detectProviderBrand(conn);
              const probe = statusMeta(conn.last_probe_status);
              const modelCounts = sectionModelCounts.get(conn.id);
              const activeModels = Array.isArray(allModelsData)
                ? (modelCounts?.active ?? 0)
                : conn.active_model_count;
              const totalModels = Array.isArray(allModelsData)
                ? (modelCounts?.total ?? 0)
                : conn.model_count;

              return (
                <Card
                  key={conn.id}
                  className={cn(
                    "h-full min-w-0 overflow-hidden border-border/70 transition-all hover:border-primary/40 hover:shadow-sm",
                    !conn.is_active && "opacity-75 bg-muted/20",
                  )}
                >
                  <CardContent className="flex h-full min-w-0 items-center justify-between gap-2 p-4">
                    <div className="flex min-w-0 flex-1 items-center gap-3">
                      <div
                        className={cn(
                          "size-10 rounded-lg border flex items-center justify-center shrink-0",
                          conn.is_active
                            ? "bg-background text-primary border-border/70"
                            : "bg-muted text-muted-foreground border-border",
                        )}
                      >
                        <ProviderBrandIcon brand={brand} size={20} />
                      </div>
                      <div className="min-w-0 flex-1">
                        <Link
                          to="/modelops/$connectionId"
                          params={{ connectionId: conn.id }}
                          search={{ section }}
                          title={conn.name}
                          className="line-clamp-2 wrap-break-word text-sm font-semibold text-foreground transition-colors hover:text-primary"
                        >
                          {conn.name}
                        </Link>
                        <p
                          className="mt-0.5 flex items-center gap-1.5 text-xs text-muted-foreground"
                          title={probe.label}
                        >
                          <span
                            aria-hidden="true"
                            className={cn(
                              "size-1.5 shrink-0 rounded-full",
                              probe.dot,
                            )}
                          />
                          <span className="sr-only">{probe.label}</span>
                          <span className="truncate">
                            {conn.active_keys_count} khóa ·{" "}
                            {activeModels === totalModels
                              ? totalModels
                              : `${activeModels}/${totalModels}`}{" "}
                            model
                          </span>
                        </p>
                      </div>
                    </div>

                    <div className="flex items-center gap-1 shrink-0">
                      <Switch
                        checked={conn.is_active}
                        disabled={togglingId === conn.id}
                        aria-label={`Bật hoặc tắt ${conn.name}`}
                        onCheckedChange={(checked) =>
                          void handleToggleActive(conn, checked)
                        }
                      />
                      <DropdownMenu>
                        <DropdownMenuTrigger asChild>
                          <Button
                            variant="ghost"
                            size="sm"
                            className="size-7 p-0 text-muted-foreground"
                            aria-label={`Thao tác với ${conn.name}`}
                          >
                            <MoreHorizontal className="size-4" />
                          </Button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end" className="w-44">
                          <DropdownMenuItem asChild>
                            <Link
                              to="/modelops/$connectionId"
                              params={{ connectionId: conn.id }}
                              search={{ section }}
                            >
                              <Server className="size-3.5 mr-2" />
                              Mở trang chi tiết
                            </Link>
                          </DropdownMenuItem>
                          <DropdownMenuItem
                            onClick={() => {
                              setEditingConnection(conn);
                              setFormOpen(true);
                            }}
                          >
                            <Pencil className="size-3.5 mr-2" />
                            Chỉnh sửa
                          </DropdownMenuItem>
                          <DropdownMenuSeparator />
                          <DropdownMenuItem
                            className="text-destructive focus:text-destructive"
                            onClick={() => setConnToDelete(conn)}
                          >
                            <Trash2 className="size-3.5 mr-2" />
                            Xóa nhà cung cấp
                          </DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
                    </div>
                  </CardContent>
                </Card>
              );
            })}
          </div>
          <DataPagination
            page={safePage}
            pageSize={pageSize}
            total={filteredConnections.length}
            pageSizeOptions={[12, 24, 48]}
            itemLabel="nhà cung cấp"
            onPageChange={setPage}
            onPageSizeChange={(nextSize) => {
              setPageSize(nextSize);
              setPage(1);
            }}
          />
        </div>
      )}

      <ConnectionFormDialog
        open={formOpen}
        onOpenChange={setFormOpen}
        connection={editingConnection}
        defaultCapability={section}
      />

      <ConfirmDialog
        open={Boolean(connToDelete)}
        onOpenChange={(open) => {
          if (!open) setConnToDelete(null);
        }}
        title="Xóa nhà cung cấp AI?"
        description={
          connToDelete
            ? `Bạn có chắc muốn xóa "${connToDelete.name}"? Hành động này không thể hoàn tác.`
            : ""
        }
        confirmLabel="Xóa"
        confirmVariant="destructive"
        onConfirm={handleDeleteConfirm}
      />
    </div>
  );
}
