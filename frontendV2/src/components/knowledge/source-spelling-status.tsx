import { Link } from "@tanstack/react-router";
import type {
  SourceResponse,
  SourceReviewOverview,
} from "@/api/knowledge/types";
import { Badge } from "@/components/ui/badge";

const fullDescriptions: Record<SourceReviewOverview["spelling"], string> = {
  waiting: "Chưa soát chính tả",
  running: "Đang soát chính tả",
  failed: "Soát chính tả gặp lỗi",
  partial: "Chưa soát đủ toàn bộ văn bản",
  pending: "Có lỗi chính tả hoặc vị trí cần dò lại",
  skipped: "Không cần soát chính tả (theo cài đặt)",
  complete: "Đã soát xong — không còn lỗi chính tả",
  selected: "Đã soát phần được chọn — không còn lỗi chính tả",
};

function resolveSpellingBadge(review: SourceReviewOverview): {
  text: string;
  variant:
    | "default"
    | "secondary"
    | "outline"
    | "destructive"
    | "success"
    | "warning"
    | "info";
} {
  const count = review.pending_count ?? 0;

  switch (review.spelling) {
    case "skipped":
      return { text: "Không cần soát", variant: "success" };
    case "complete":
      return { text: "Không có lỗi", variant: "success" };
    case "selected":
      return { text: "0 lỗi · Phần chọn", variant: "success" };
    case "pending":
      return { text: `${count} lỗi cần xem`, variant: "warning" };
    case "partial":
      return {
        text: count > 0 ? `${count} lỗi · Chưa đủ` : "Chưa đủ · 0 lỗi",
        variant: "warning",
      };
    case "running":
      return {
        text: count > 0 ? `Đang soát · ${count} lỗi` : "Đang soát",
        variant: "info",
      };
    case "failed":
      return {
        text: count > 0 ? `${count} lỗi · Lỗi soát` : "Lỗi soát",
        variant: "destructive",
      };
    default:
      return {
        text: count > 0 ? `${count} lỗi cần xem` : "Chưa soát",
        variant: count > 0 ? "warning" : "secondary",
      };
  }
}

export function SourceSpellingStatus({ source }: { source: SourceResponse }) {
  const review = source.review;
  if (!review)
    return (
      <span className="text-xs text-muted-foreground whitespace-nowrap">
        Chưa có thông tin
      </span>
    );
  const { text, variant } = resolveSpellingBadge(review);
  const fullTooltip = review.pending_count
    ? `${fullDescriptions[review.spelling]} (${review.pending_count} vị trí cần duyệt/dò lại)`
    : fullDescriptions[review.spelling];
  const badge = (
    <Badge variant={variant} title={fullTooltip}>
      {text}
    </Badge>
  );
  const run = source.processing;
  if (run?.status !== "completed" && run?.status !== "completed_with_warnings")
    return badge;
  return (
    <Link
      to="/knowledge/$sourceId/review"
      params={{ sourceId: source.id }}
      search={{
        collectionId: source.collection_id,
        runId: run.id,
        revisionId: run.revision_id,
      }}
      onClick={(event) => event.stopPropagation()}
      aria-label={`Rà soát chính tả ${source.title} · ${text}`}
      className="inline-flex max-w-full rounded-sm hover:text-primary focus-visible:outline-2 focus-visible:outline-primary"
    >
      {badge}
    </Link>
  );
}
