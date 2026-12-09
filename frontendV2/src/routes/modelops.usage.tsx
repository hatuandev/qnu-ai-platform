import { createFileRoute } from "@tanstack/react-router";
import { Activity, BarChart3, Cpu, RefreshCw } from "lucide-react";
import { useMemo, useState } from "react";
import { useModelUsageSummaryQuery } from "@/api/modelops/queries";
import type { Capability } from "@/api/modelops/types";
import { DataPagination } from "@/components/admin/data-pagination";
import { DebouncedSearchInput } from "@/components/admin/debounced-search-input";
import { EmptyState } from "@/components/admin/empty-state";
import { KpiMetric } from "@/components/admin/kpi-metric";
import { PageHeader } from "@/components/admin/page-header";
import { CAPABILITY_LABELS } from "@/components/modelops/constants";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/modelops/usage")({
  component: ModelUsagePage,
});

type PeriodOption = {
  label: string;
  days: number | null;
};

const PERIOD_OPTIONS: readonly PeriodOption[] = [
  { label: "7 ngày", days: 7 },
  { label: "30 ngày", days: 30 },
  { label: "90 ngày", days: 90 },
  { label: "Toàn bộ", days: null },
];

const numberFormatter = new Intl.NumberFormat("vi-VN");
const dateTimeFormatter = new Intl.DateTimeFormat("vi-VN", {
  day: "2-digit",
  month: "2-digit",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

function formatTokens(value: number): string {
  return numberFormatter.format(value);
}

function ModelUsagePage() {
  const [days, setDays] = useState<number | null>(30);
  const [search, setSearch] = useState("");
  const [capabilityFilter, setCapabilityFilter] = useState<string>("all");

  const usageQuery = useModelUsageSummaryQuery(days);
  const summary = usageQuery.data;

  const filteredItems = useMemo(() => {
    const items = summary?.items ?? [];
    const keyword = search.trim().toLowerCase();
    return items.filter((item) => {
      if (capabilityFilter !== "all" && item.capability !== capabilityFilter) {
        return false;
      }
      if (!keyword) return true;
      return (
        item.model_name.toLowerCase().includes(keyword) ||
        (item.display_name || "").toLowerCase().includes(keyword) ||
        (item.connection_name || "").toLowerCase().includes(keyword)
      );
    });
  }, [summary?.items, search, capabilityFilter]);

  const maxModelTokens = useMemo(
    () => Math.max(1, ...filteredItems.map((item) => item.total_tokens)),
    [filteredItems],
  );

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const safePage = Math.min(
    page,
    Math.max(1, Math.ceil(filteredItems.length / pageSize)),
  );
  const paginatedItems = useMemo(
    () => filteredItems.slice((safePage - 1) * pageSize, safePage * pageSize),
    [filteredItems, safePage, pageSize],
  );

  return (
    <div className="w-full max-w-[1600px] mx-auto px-4 py-6 sm:px-6 sm:py-7 lg:px-8 space-y-5 min-w-0">
      <PageHeader
        eyebrow="Hạ tầng AI"
        title="Thống kê Token"
        description="Tổng lượng token đã đo được và lượt gọi thực tế của từng mô hình AI."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <fieldset
              aria-label="Khoảng thời gian thống kê"
              className="inline-flex items-center rounded-lg border border-border/70 bg-muted/40 p-0.5"
            >
              {PERIOD_OPTIONS.map((option) => {
                const active = days === option.days;
                return (
                  <button
                    key={option.label}
                    type="button"
                    aria-pressed={active}
                    onClick={() => setDays(option.days)}
                    className={cn(
                      "h-7 rounded-md px-2.5 text-xs font-medium transition-colors cursor-pointer",
                      active
                        ? "bg-background text-foreground shadow-2xs"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {option.label}
                  </button>
                );
              })}
            </fieldset>
            <Button
              type="button"
              variant="outline"
              className="gap-1.5"
              disabled={usageQuery.isFetching}
              onClick={() => void usageQuery.refetch()}
            >
              <RefreshCw
                className={cn(
                  "size-4",
                  usageQuery.isFetching && "animate-spin",
                )}
              />
              <span>Làm mới</span>
            </Button>
          </div>
        }
      />

      {/* KPI Strip */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <KpiMetric
          label="Tổng token đã dùng"
          value={summary ? formatTokens(summary.total_tokens) : "—"}
          icon={BarChart3}
        />
        <KpiMetric
          label="Tổng lượt gọi"
          value={summary ? formatTokens(summary.total_requests) : "—"}
          icon={Activity}
        />
        <KpiMetric
          label="Mô hình có phát sinh"
          value={summary ? formatTokens(summary.active_models_count) : "—"}
          icon={Cpu}
        />
      </div>

      {/* Flat Filter Bar */}
      <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-2.5 pb-2 border-b border-border/60">
        <DebouncedSearchInput
          value={search}
          onChange={setSearch}
          placeholder="Tìm tên mô hình, nhà cung cấp..."
          className="w-full sm:w-72"
        />
        <div className="flex items-center gap-2">
          <Select value={capabilityFilter} onValueChange={setCapabilityFilter}>
            <SelectTrigger
              className="h-[var(--control-height)] w-full sm:w-44 text-xs"
              aria-label="Lọc theo năng lực"
            >
              <SelectValue placeholder="Tất cả năng lực" />
            </SelectTrigger>
            <SelectContent align="end">
              <SelectItem value="all" className="text-xs">
                Tất cả năng lực
              </SelectItem>
              <SelectItem value="chat" className="text-xs">
                Hội thoại (Chat)
              </SelectItem>
              <SelectItem value="embedding" className="text-xs">
                Embedding
              </SelectItem>
              <SelectItem value="rerank" className="text-xs">
                Reranker
              </SelectItem>
              <SelectItem value="ocr" className="text-xs">
                OCR
              </SelectItem>
            </SelectContent>
          </Select>
        </div>
      </div>

      {/* Data Table */}
      {usageQuery.isLoading ? (
        <div className="space-y-2.5">
          <Skeleton className="h-12 w-full rounded-lg" />
          <Skeleton className="h-12 w-full rounded-lg" />
          <Skeleton className="h-12 w-full rounded-lg" />
        </div>
      ) : usageQuery.isError ? (
        <EmptyState
          title="Không tải được thống kê token"
          description="Kết nối máy chủ không thành công hoặc bạn chưa có quyền quản trị mô hình."
          action={{
            label: "Thử lại",
            onClick: () => {
              void usageQuery.refetch();
            },
          }}
        />
      ) : filteredItems.length === 0 ? (
        <EmptyState
          title={
            search || capabilityFilter !== "all"
              ? "Không có mô hình khớp bộ lọc"
              : "Chưa có dữ liệu sử dụng token"
          }
          description={
            search || capabilityFilter !== "all"
              ? "Thử xóa bộ lọc hoặc chọn khoảng thời gian rộng hơn."
              : "Số liệu sẽ xuất hiện sau khi các trợ lý AI hoặc luồng xử lý tài liệu phát sinh lượt gọi mô hình."
          }
        />
      ) : (
        <div className="space-y-3">
          <Card className="border-border/70 shadow-2xs overflow-hidden">
            <div className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow className="bg-muted/40 hover:bg-muted/40">
                    <TableHead>Mô hình</TableHead>
                    <TableHead className="w-32">Năng lực</TableHead>
                    <TableHead className="w-56 text-right">
                      Tổng token
                    </TableHead>
                    <TableHead className="w-36 text-right">Lượt gọi</TableHead>
                    <TableHead className="w-40 text-right">
                      Dùng gần nhất
                    </TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {paginatedItems.map((item) => {
                    const capMeta =
                      CAPABILITY_LABELS[item.capability as Capability];
                    const sharePercent = summary?.total_tokens
                      ? Math.round(
                          (item.total_tokens / summary.total_tokens) * 100,
                        )
                      : 0;
                    const barValue = Math.round(
                      (item.total_tokens / maxModelTokens) * 100,
                    );

                    return (
                      <TableRow
                        key={`${item.provider_id}-${item.model_name}-${item.capability}`}
                      >
                        <TableCell>
                          <div className="min-w-0">
                            <div className="font-semibold text-foreground truncate max-w-xs sm:max-w-md">
                              {item.display_name || item.model_name}
                            </div>
                            <div className="flex flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground mt-0.5">
                              {item.display_name ? (
                                <span className="font-mono">
                                  {item.model_name}
                                </span>
                              ) : null}
                              {item.display_name && item.connection_name ? (
                                <span>·</span>
                              ) : null}
                              {item.connection_name ? (
                                <span>{item.connection_name}</span>
                              ) : null}
                            </div>
                          </div>
                        </TableCell>

                        <TableCell>
                          <Badge
                            variant="outline"
                            className={cn(
                              "text-xs whitespace-nowrap",
                              capMeta?.badgeColor,
                            )}
                          >
                            {item.capability.toUpperCase()}
                          </Badge>
                        </TableCell>

                        <TableCell className="text-right">
                          <div className="space-y-1">
                            <div className="flex items-baseline justify-end gap-1.5 font-mono tabular-nums">
                              <span className="font-semibold text-foreground">
                                {formatTokens(item.total_tokens)}
                              </span>
                              <span className="text-xs text-muted-foreground">
                                ({sharePercent}%)
                              </span>
                            </div>
                            <Progress value={barValue} className="h-1.5" />
                          </div>
                        </TableCell>

                        <TableCell className="text-right font-mono tabular-nums">
                          <div className="font-medium text-foreground">
                            {formatTokens(item.request_count)}
                          </div>
                          {item.failed_count > 0 || item.unknown_count > 0 ? (
                            <div className="text-xs text-muted-foreground">
                              {item.failed_count > 0
                                ? `${formatTokens(item.failed_count)} lỗi`
                                : ""}
                              {item.failed_count > 0 && item.unknown_count > 0
                                ? " · "
                                : ""}
                              {item.unknown_count > 0
                                ? `${formatTokens(item.unknown_count)} chưa rõ`
                                : ""}
                            </div>
                          ) : null}
                        </TableCell>

                        <TableCell className="text-right text-muted-foreground whitespace-nowrap">
                          {item.last_used_at
                            ? dateTimeFormatter.format(
                                new Date(item.last_used_at),
                              )
                            : "—"}
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            </div>
          </Card>
          <DataPagination
            page={safePage}
            pageSize={pageSize}
            total={filteredItems.length}
            pageSizeOptions={[10, 20, 50]}
            itemLabel="mô hình"
            onPageChange={setPage}
            onPageSizeChange={(nextSize) => {
              setPageSize(nextSize);
              setPage(1);
            }}
          />
        </div>
      )}
    </div>
  );
}
