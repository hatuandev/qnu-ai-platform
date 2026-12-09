import { createFileRoute, Link } from "@tanstack/react-router";
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  BarChart3,
  BookOpen,
  Bot,
  Cpu,
  Database,
  FileText,
  MessagesSquare,
  RefreshCw,
  Server,
} from "lucide-react";
import { useMemo } from "react";
import { useAssistantsQuery } from "@/api/assistants";
import { useCollectionsQuery } from "@/api/knowledge";
import {
  useConnectionsQuery,
  useModelUsageSummaryQuery,
} from "@/api/modelops/queries";
import { useOperationsJobsQuery } from "@/api/operations";
import {
  ChartCard,
  ChartEmpty,
  ChartLoading,
} from "@/components/admin/chart-card";
import { KpiMetric } from "@/components/admin/kpi-metric";
import { PageHeader } from "@/components/admin/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { useUiStore } from "@/lib/ui-store";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/dashboard")({
  component: DashboardPage,
});

const numberFormatter = new Intl.NumberFormat("vi-VN");
const dateTimeFormatter = new Intl.DateTimeFormat("vi-VN", {
  day: "2-digit",
  month: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
});

function formatNumber(value: number): string {
  return numberFormatter.format(value);
}

function getJobKindLabel(kind: string): string {
  switch (kind) {
    case "ocr":
      return "Bóc tách tài liệu";
    case "spelling":
      return "Soát chính tả";
    case "compiler":
      return "Biên tập nội dung";
    case "index":
      return "Lập chỉ mục";
    case "turn":
      return "Hội thoại AI";
    case "backup":
      return "Sao lưu";
    default:
      return "Tác vụ hệ thống";
  }
}

function getJobBadge(status: string): {
  label: string;
  variant: "success" | "info" | "destructive" | "secondary" | "warning";
} {
  switch (status) {
    case "completed":
      return { label: "Hoàn tất", variant: "success" };
    case "running":
    case "queued":
    case "syncing":
      return { label: "Đang chạy", variant: "info" };
    case "failed":
      return { label: "Lỗi", variant: "destructive" };
    case "cancelled":
    case "superseded":
      return { label: "Đã thay thế", variant: "secondary" };
    default:
      return { label: status, variant: "warning" };
  }
}

function DashboardPage() {
  const activeWorkspaceId = useUiStore((s) => s.activeWorkspaceId);
  const activeWorkspace = useUiStore((s) => s.activeWorkspace);

  const collectionsQuery = useCollectionsQuery(activeWorkspaceId, {
    page: 1,
    pageSize: 50,
  });
  const assistantsQuery = useAssistantsQuery(activeWorkspaceId);
  const connectionsQuery = useConnectionsQuery();
  const usageQuery = useModelUsageSummaryQuery(30);
  const jobsQuery = useOperationsJobsQuery(activeWorkspaceId, { limit: 6 });

  const collections = collectionsQuery.data?.items ?? [];
  const totalCollections =
    collectionsQuery.data?.meta?.total ?? collections.length;
  const totalSources = useMemo(
    () => collections.reduce((sum, item) => sum + (item.source_count || 0), 0),
    [collections],
  );

  const assistants = assistantsQuery.data ?? [];
  const activeAssistants = useMemo(
    () => assistants.filter((item) => item.is_active).length,
    [assistants],
  );
  const boundAssistants = useMemo(
    () =>
      assistants.filter((item) => (item.collection_ids?.length ?? 0) > 0)
        .length,
    [assistants],
  );

  const connections = connectionsQuery.data ?? [];
  const activeConnections = useMemo(
    () => connections.filter((item) => item.is_active).length,
    [connections],
  );
  const activeModels = useMemo(
    () =>
      connections.reduce(
        (sum, item) => sum + (item.active_model_count || 0),
        0,
      ),
    [connections],
  );
  const totalModels = useMemo(
    () => connections.reduce((sum, item) => sum + (item.model_count || 0), 0),
    [connections],
  );

  const usageSummary = usageQuery.data;
  const topUsageModels = useMemo(
    () => (usageSummary?.items ?? []).slice(0, 5),
    [usageSummary?.items],
  );
  const maxUsageTokens = useMemo(
    () => Math.max(1, ...topUsageModels.map((item) => item.total_tokens)),
    [topUsageModels],
  );

  const jobs = jobsQuery.data?.items ?? [];
  const totalJobs = jobsQuery.data?.total ?? jobs.length;
  const runningJobs = useMemo(
    () =>
      jobs.filter((job) =>
        ["queued", "running", "syncing"].includes(job.status),
      ).length,
    [jobs],
  );

  const isFetching =
    collectionsQuery.isFetching ||
    assistantsQuery.isFetching ||
    connectionsQuery.isFetching ||
    usageQuery.isFetching ||
    jobsQuery.isFetching;

  const isInitialKpiLoading =
    Boolean(activeWorkspaceId) &&
    (collectionsQuery.isLoading ||
      assistantsQuery.isLoading ||
      connectionsQuery.isLoading ||
      usageQuery.isLoading);

  const refreshAll = () => {
    void collectionsQuery.refetch();
    void assistantsQuery.refetch();
    void connectionsQuery.refetch();
    void usageQuery.refetch();
    void jobsQuery.refetch();
  };

  const summaryRows = [
    {
      label: "Kho tri thức đơn vị",
      value: `${formatNumber(totalCollections)} kho`,
      detail: `${formatNumber(totalSources)} tài liệu đang lưu trữ`,
    },
    {
      label: "Trợ lý đang phục vụ",
      value: `${formatNumber(activeAssistants)} / ${formatNumber(assistants.length)}`,
      detail: `${formatNumber(boundAssistants)} trợ lý đã gắn kho tri thức`,
    },
    {
      label: "Kết nối & Mô hình AI",
      value: `${formatNumber(activeModels)} / ${formatNumber(totalModels)}`,
      detail: `${formatNumber(activeConnections)} nhà cung cấp đang bật`,
    },
    {
      label: "Lượng token (30 ngày)",
      value: usageSummary ? formatNumber(usageSummary.total_tokens) : "—",
      detail: usageSummary
        ? `${formatNumber(usageSummary.total_requests)} lượt gọi từ ${formatNumber(usageSummary.active_models_count)} mô hình`
        : "Đang tải thống kê sử dụng",
    },
  ];

  const workspaceLabel = activeWorkspace?.name || "Hệ thống AI";

  return (
    <div className="w-full max-w-[1600px] mx-auto px-4 py-6 sm:px-6 sm:py-7 lg:px-8 space-y-6">
      {/* 1. Page Header (KTX layout) */}
      <PageHeader
        eyebrow={`${workspaceLabel} / Tổng quan`}
        title="Tổng quan nền tảng"
        description="Theo dõi kho tri thức, trợ lý AI, hạ tầng mô hình và tiến trình xử lý trong một màn hình."
        actions={
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              onClick={refreshAll}
              disabled={isFetching}
              className="gap-1.5"
            >
              <RefreshCw
                className={cn("size-4", isFetching && "animate-spin")}
              />
              <span>Làm mới</span>
            </Button>
            <Button asChild className="gap-1.5">
              <Link to="/knowledge">
                <BookOpen className="size-4" />
                <span>Kho tri thức</span>
              </Link>
            </Button>
          </div>
        }
      />

      {/* 2. Top 6 KPI Metrics Card Strip with Vertical Dividers (KTX parity) */}
      <Card className="overflow-hidden border bg-card shadow-xs">
        {isInitialKpiLoading ? (
          <CardContent className="grid p-0 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 divide-y sm:divide-y-0 sm:divide-x">
            {["k1", "k2", "k3", "k4", "k5", "k6"].map((key) => (
              <div key={key} className="p-4 sm:p-5 space-y-2">
                <Skeleton className="h-4 w-24" />
                <Skeleton className="h-8 w-20" />
                <Skeleton className="h-3.5 w-28" />
              </div>
            ))}
          </CardContent>
        ) : (
          <CardContent className="grid p-0 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 divide-y sm:divide-y-0 sm:divide-x">
            <KpiMetric
              label="Kho tri thức"
              value={formatNumber(totalCollections)}
              helper="trong đơn vị hiện tại"
              icon={Database}
            />
            <KpiMetric
              label="Tài liệu tri thức"
              value={formatNumber(totalSources)}
              helper="tệp đã tiếp nhận"
              icon={FileText}
            />
            <KpiMetric
              label="Trợ lý AI"
              value={formatNumber(assistants.length)}
              delta={
                assistants.length > 0
                  ? `${formatNumber(activeAssistants)} bật`
                  : undefined
              }
              trend={activeAssistants > 0 ? "positive" : "neutral"}
              helper={`${formatNumber(boundAssistants)} đã gắn tri thức`}
              icon={Bot}
            />
            <KpiMetric
              label="Mô hình hoạt động"
              value={formatNumber(activeModels)}
              helper={`${formatNumber(activeConnections)} kết nối nhà cung cấp`}
              icon={Cpu}
            />
            <KpiMetric
              label="Token 30 ngày"
              value={
                usageSummary ? formatNumber(usageSummary.total_tokens) : "—"
              }
              helper={
                usageSummary
                  ? `${formatNumber(usageSummary.total_requests)} lượt gọi`
                  : "chưa có số liệu"
              }
              icon={BarChart3}
            />
            <KpiMetric
              label="Tác vụ gần đây"
              value={formatNumber(totalJobs)}
              delta={
                runningJobs > 0
                  ? `${formatNumber(runningJobs)} chạy`
                  : undefined
              }
              trend={runningJobs > 0 ? "positive" : "neutral"}
              helper={runningJobs > 0 ? "đang xử lý nền" : "đã ghi nhận"}
              icon={Activity}
            />
          </CardContent>
        )}
      </Card>

      {/* 3. Usage Distribution & Operational Summary */}
      <div className="grid gap-6 xl:grid-cols-[minmax(0,1.55fr)_minmax(300px,0.95fr)]">
        <ChartCard
          title="Mức sử dụng mô hình AI"
          description="Phân bổ lượng token theo các mô hình phát sinh lượt gọi trong 30 ngày gần nhất."
          action={
            <div className="flex items-center gap-2">
              <Badge
                variant="outline"
                className="font-mono font-normal whitespace-nowrap"
              >
                30 ngày qua
              </Badge>
              <Link
                to="/modelops/usage"
                className="inline-flex items-center gap-1 text-sm font-medium text-primary hover:underline"
              >
                <span>Chi tiết</span>
                <ArrowRight className="size-3.5" />
              </Link>
            </div>
          }
        >
          {usageQuery.isLoading ? (
            <ChartLoading />
          ) : usageQuery.isError ? (
            <ChartEmpty
              title="Không tải được thống kê token"
              description="Kiểm tra quyền ModelOps hoặc kết nối máy chủ."
              compact
            />
          ) : topUsageModels.length === 0 ? (
            <ChartEmpty
              title="Chưa phát sinh lượt gọi mô hình"
              description="Số liệu sẽ hiển thị sau khi hệ thống xử lý tài liệu hoặc hỏi đáp."
            />
          ) : (
            <div className="divide-y">
              {topUsageModels.map((item) => {
                const barWidth = Math.max(
                  4,
                  Math.round((item.total_tokens / maxUsageTokens) * 100),
                );
                return (
                  <div
                    key={`${item.provider_id}-${item.model_name}-${item.capability}`}
                    className="px-4 py-3.5 sm:px-5 space-y-2"
                  >
                    <div className="flex items-center justify-between gap-3">
                      <div className="min-w-0">
                        <p className="text-sm font-semibold text-foreground truncate">
                          {item.display_name || item.model_name}
                        </p>
                        <p className="type-supporting text-muted-foreground truncate">
                          {item.connection_name ||
                            item.capability.toUpperCase()}{" "}
                          · {formatNumber(item.request_count)} lượt gọi
                        </p>
                      </div>
                      <span className="shrink-0 text-sm font-bold font-mono tabular-nums text-foreground">
                        {formatNumber(item.total_tokens)}
                      </span>
                    </div>
                    <Progress value={barWidth} className="h-2" />
                  </div>
                );
              })}
            </div>
          )}
        </ChartCard>

        <ChartCard
          title="Tóm tắt vận hành"
          description="Các chỉ số tổng hợp của kho tri thức, trợ lý và hạ tầng AI."
        >
          <div className="divide-y">
            {summaryRows.map((row) => (
              <div
                key={row.label}
                className="flex items-center justify-between gap-4 px-4 py-3.5 sm:px-5 hover:bg-muted/30 transition-colors"
              >
                <div className="min-w-0">
                  <p className="font-semibold text-sm text-foreground">
                    {row.label}
                  </p>
                  <p className="type-supporting text-muted-foreground">
                    {row.detail}
                  </p>
                </div>
                <p className="shrink-0 text-right text-base sm:text-lg font-bold font-mono tabular-nums text-foreground">
                  {row.value}
                </p>
              </div>
            ))}
          </div>
        </ChartCard>
      </div>

      {/* 4. Collections Overview & Action / Recent Operations Center */}
      <div className="grid gap-6 xl:grid-cols-[1.05fr_0.95fr]">
        <ChartCard
          title="Kho tri thức đơn vị"
          description="Danh sách các kho tài liệu đang phục vụ bóc tách và tra cứu RAG."
          action={
            <Link
              to="/knowledge"
              className="inline-flex items-center gap-1 text-sm font-medium text-primary hover:underline"
            >
              <span>Xem tất cả</span>
              <ArrowRight className="size-3.5" />
            </Link>
          }
        >
          {collectionsQuery.isLoading ? (
            <ChartLoading height="h-[180px]" />
          ) : collections.length === 0 ? (
            <ChartEmpty
              compact
              title="Chưa có kho tri thức"
              description="Tạo kho đầu tiên để bắt đầu tải và bóc tách tài liệu."
            />
          ) : (
            <div className="divide-y">
              {collections.slice(0, 5).map((col) => (
                <Link
                  key={col.id}
                  to="/knowledge"
                  search={{ collectionId: col.id }}
                  className="flex items-center justify-between gap-4 px-4 py-3.5 transition-colors hover:bg-muted/50 sm:px-5"
                >
                  <div className="flex min-w-0 items-center gap-3">
                    <div className="size-8 rounded-lg bg-primary/10 text-primary flex items-center justify-center shrink-0">
                      <BookOpen className="size-4" />
                    </div>
                    <div className="min-w-0">
                      <p className="font-semibold text-sm text-foreground truncate">
                        {col.name}
                      </p>
                      <p className="type-supporting text-muted-foreground truncate">
                        {col.description ||
                          "Kho lưu trữ văn bản và dữ liệu trích xuất."}
                      </p>
                    </div>
                  </div>
                  <Badge
                    variant="secondary"
                    className="font-mono font-semibold tabular-nums shrink-0"
                  >
                    {formatNumber(col.source_count)} tài liệu
                  </Badge>
                </Link>
              ))}
            </div>
          )}
        </ChartCard>

        <ChartCard
          title="Trung tâm tác nghiệp"
          description="Các tiến trình bóc tách, soát chính tả và lập chỉ mục gần đây."
          action={
            <Link
              to="/operations"
              className="inline-flex items-center gap-1 text-sm font-medium text-primary hover:underline"
            >
              <span>Xem tác vụ</span>
              <ArrowRight className="size-3.5" />
            </Link>
          }
        >
          {jobsQuery.isLoading ? (
            <ChartLoading height="h-[180px]" />
          ) : jobs.length === 0 ? (
            <div className="divide-y">
              <Link
                to="/assistants"
                className="flex items-center justify-between gap-4 px-4 py-3.5 transition-colors hover:bg-muted/50 sm:px-5"
              >
                <div className="flex items-center gap-3 min-w-0">
                  <Bot className="size-4 shrink-0 text-primary" />
                  <div className="min-w-0">
                    <p className="font-semibold text-sm text-foreground">
                      Quản lý Trợ lý AI
                    </p>
                    <p className="type-supporting text-muted-foreground">
                      Gắn kho tri thức, mô hình và xuất bản cổng hỏi đáp.
                    </p>
                  </div>
                </div>
                <ArrowRight className="size-4 shrink-0 text-muted-foreground" />
              </Link>
              <Link
                to="/chat"
                className="flex items-center justify-between gap-4 px-4 py-3.5 transition-colors hover:bg-muted/50 sm:px-5"
              >
                <div className="flex items-center gap-3 min-w-0">
                  <MessagesSquare className="size-4 shrink-0 text-primary" />
                  <div className="min-w-0">
                    <p className="font-semibold text-sm text-foreground">
                      Hội thoại & Kiểm thử RAG
                    </p>
                    <p className="type-supporting text-muted-foreground">
                      Đặt câu hỏi và kiểm tra trích dẫn từ văn bản chính thức.
                    </p>
                  </div>
                </div>
                <ArrowRight className="size-4 shrink-0 text-muted-foreground" />
              </Link>
              <Link
                to="/modelops"
                className="flex items-center justify-between gap-4 px-4 py-3.5 transition-colors hover:bg-muted/50 sm:px-5"
              >
                <div className="flex items-center gap-3 min-w-0">
                  <Server className="size-4 shrink-0 text-primary" />
                  <div className="min-w-0">
                    <p className="font-semibold text-sm text-foreground">
                      Cấu hình Nhà cung cấp AI
                    </p>
                    <p className="type-supporting text-muted-foreground">
                      Quản lý kết nối Chat, Embedding, Reranker và OCR.
                    </p>
                  </div>
                </div>
                <ArrowRight className="size-4 shrink-0 text-muted-foreground" />
              </Link>
            </div>
          ) : (
            <div className="divide-y">
              {jobs.map((job) => {
                const badge = getJobBadge(job.status);
                const isFailure = job.status === "failed";
                return (
                  <Link
                    key={`${job.kind}-${job.id}`}
                    to="/operations"
                    className="flex items-center justify-between gap-4 px-4 py-3.5 transition-colors hover:bg-muted/50 sm:px-5"
                  >
                    <div className="flex min-w-0 items-start gap-3">
                      <AlertTriangle
                        className={cn(
                          "mt-0.5 size-4 shrink-0",
                          isFailure ? "text-destructive" : "text-amber-500",
                        )}
                      />
                      <div className="min-w-0">
                        <p className="font-semibold text-sm text-foreground truncate">
                          {job.target_name || getJobKindLabel(job.kind)}
                        </p>
                        <p className="type-supporting text-muted-foreground truncate">
                          {getJobKindLabel(job.kind)} ·{" "}
                          {dateTimeFormatter.format(
                            new Date(job.started_at || job.created_at),
                          )}
                        </p>
                      </div>
                    </div>
                    <Badge variant={badge.variant} className="shrink-0">
                      {badge.label}
                    </Badge>
                  </Link>
                );
              })}
            </div>
          )}
        </ChartCard>
      </div>
    </div>
  );
}
