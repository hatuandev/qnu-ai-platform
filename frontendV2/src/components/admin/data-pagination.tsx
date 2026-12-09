import {
  ChevronLeft,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
  MoreHorizontal,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { cn } from "@/lib/utils";

type PageToken = number | "ellipsis-left" | "ellipsis-right";

export interface DataPaginationProps {
  page: number;
  pageSize: number;
  total: number;
  onPageChange: (nextPage: number) => void;
  onPageSizeChange?: (nextPageSize: number) => void;
  pageSizeOptions?: number[];
  itemLabel?: string;
  className?: string;
}

function buildPageTokens(page: number, totalPages: number): PageToken[] {
  if (totalPages <= 7) {
    return Array.from({ length: totalPages }, (_, idx) => idx + 1);
  }
  const tokens: PageToken[] = [1];
  const windowStart = Math.max(2, page - 1);
  const windowEnd = Math.min(totalPages - 1, page + 1);

  if (windowStart > 2) {
    tokens.push("ellipsis-left");
  }
  for (let p = windowStart; p <= windowEnd; p++) {
    tokens.push(p);
  }
  if (windowEnd < totalPages - 1) {
    tokens.push("ellipsis-right");
  }
  tokens.push(totalPages);
  return tokens;
}

export function DataPagination({
  page,
  pageSize,
  total,
  onPageChange,
  onPageSizeChange,
  pageSizeOptions = [10, 20, 50, 100],
  className,
}: DataPaginationProps) {
  if (total <= 0) return null;

  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const safePage = Math.min(Math.max(1, page), totalPages);
  const tokens = buildPageTokens(safePage, totalPages);
  const showJumpEdges = totalPages > 5;

  return (
    <div
      className={cn(
        "flex flex-col gap-2.5 pt-2 text-xs text-muted-foreground sm:flex-row sm:items-center",
        onPageSizeChange ? "sm:justify-between" : "sm:justify-end",
        className,
      )}
    >
      {onPageSizeChange && (
        <div className="flex items-center">
          <Select
            value={String(pageSize)}
            onValueChange={(value) => {
              const parsed = Number(value);
              if (Number.isFinite(parsed) && parsed > 0) {
                onPageSizeChange(parsed);
              }
            }}
          >
            <SelectTrigger
              aria-label="Số dòng mỗi trang"
              className="h-8 w-auto min-w-[92px] gap-1.5 bg-background px-2.5 text-xs tabular-nums"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent align="start">
              {pageSizeOptions.map((size) => (
                <SelectItem
                  key={size}
                  value={String(size)}
                  className="text-xs tabular-nums"
                >
                  {size} / trang
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      )}

      <nav aria-label="Phân trang" className="flex items-center gap-1">
        {showJumpEdges && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="hidden size-8 p-0 sm:inline-flex"
            onClick={() => onPageChange(1)}
            disabled={safePage <= 1}
            aria-label="Trang đầu"
            title="Trang đầu"
          >
            <ChevronsLeft className="size-3.5" />
          </Button>
        )}

        <Button
          type="button"
          variant="outline"
          size="sm"
          className="size-8 p-0"
          onClick={() => onPageChange(Math.max(1, safePage - 1))}
          disabled={safePage <= 1}
          aria-label="Trang trước"
          title="Trang trước"
        >
          <ChevronLeft className="size-3.5" />
        </Button>

        <div className="hidden items-center gap-1 sm:flex">
          {tokens.map((token) => {
            if (typeof token !== "number") {
              return (
                <span
                  key={token}
                  aria-hidden="true"
                  className="inline-flex size-8 items-center justify-center text-muted-foreground/70"
                >
                  <MoreHorizontal className="size-3.5" />
                </span>
              );
            }
            const isCurrent = token === safePage;
            return (
              <Button
                key={token}
                type="button"
                variant={isCurrent ? "default" : "ghost"}
                size="sm"
                aria-current={isCurrent ? "page" : undefined}
                aria-label={`Trang ${token}`}
                onClick={() => {
                  if (!isCurrent) onPageChange(token);
                }}
                className={cn(
                  "h-8 min-w-8 px-2 text-xs tabular-nums",
                  isCurrent
                    ? "font-semibold shadow-2xs pointer-events-none"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {token}
              </Button>
            );
          })}
        </div>

        <span className="px-2 tabular-nums text-foreground sm:hidden">
          {safePage} / {totalPages}
        </span>

        <Button
          type="button"
          variant="outline"
          size="sm"
          className="size-8 p-0"
          onClick={() => onPageChange(Math.min(totalPages, safePage + 1))}
          disabled={safePage >= totalPages}
          aria-label="Trang sau"
          title="Trang sau"
        >
          <ChevronRight className="size-3.5" />
        </Button>

        {showJumpEdges && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="hidden size-8 p-0 sm:inline-flex"
            onClick={() => onPageChange(totalPages)}
            disabled={safePage >= totalPages}
            aria-label="Trang cuối"
            title="Trang cuối"
          >
            <ChevronsRight className="size-3.5" />
          </Button>
        )}
      </nav>
    </div>
  );
}
