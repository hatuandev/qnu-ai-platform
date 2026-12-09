import type {
  ProcessingRunResponse,
  SourceResponse,
  SourceServingState,
  SourceSummaryResponse,
} from "@/api/knowledge/types";

export type KnowledgeDisplayStatus = {
  label: string;
  variant:
    | "default"
    | "secondary"
    | "destructive"
    | "outline"
    | "success"
    | "warning"
    | "info";
  hint?: string;
  isReadyForAssistant: boolean;
  servingNote?: string;
};

/**
 * Maps real backend data into user-friendly lifecycle status.
 *
 * Invariants:
 * 1. "Sẵn sàng" ONLY when BE confirms actual serving version matches published.
 * 2. Preparation ready ONLY means the draft is ready for review/editing.
 * 3. Approved does NOT mean published.
 * 4. Published does NOT mean ready until indexed into RAG.
 * 5. When older version is still serving and new revision is preparing, display both.
 */
export function resolveSourceDisplayStatus(
  source: SourceResponse,
  summary?: SourceSummaryResponse | null,
): KnowledgeDisplayStatus {
  const serving: SourceServingState | undefined = summary?.serving;
  const prep = summary?.preparation;
  const processing: ProcessingRunResponse | undefined | null =
    source.processing || summary?.processing_runs?.[0];
  if (!summary && source.review?.version_status === "approved") {
    return {
      label: "Đã duyệt",
      variant: "info",
      hint: "Tài liệu đã được duyệt, chờ phát hành.",
      isReadyForAssistant: false,
    };
  }
  if (!summary && source.review?.version_status === "published") {
    return {
      label: "Đã phát hành",
      variant: "success",
      hint: "Đã phát hành để phục vụ Trợ lý AI.",
      isReadyForAssistant: false,
    };
  }
  if (
    !summary &&
    source.review?.preparation_status &&
    ["queued", "waiting_ocr", "compiling"].includes(
      source.review.preparation_status,
    )
  ) {
    return {
      label: "Đang chuẩn bị",
      variant: "info",
      hint: "Đang đọc và chuẩn bị nội dung tài liệu...",
      isReadyForAssistant: false,
    };
  }

  // 1. Check if older revision is actively served while a newer is preparing
  const isOlderServed =
    serving?.served_revision_no &&
    serving.served_revision_no > 0 &&
    source.serving_revision_no > 0;

  let servingNote: string | undefined;
  if (
    isOlderServed &&
    serving?.preparing_revision_no &&
    serving.preparing_revision_no > (serving.served_revision_no ?? 0)
  ) {
    servingNote = `v${serving.served_revision_no} đang phục vụ · v${serving.preparing_revision_no} đang chuẩn bị`;
  }

  // 2. Preparation intent status
  if (prep) {
    if (prep.status === "cancelled") {
      return {
        label: "Đã dừng xử lý",
        variant: "secondary",
        hint: "Người dùng đã chủ động dừng lượt chuẩn bị.",
        isReadyForAssistant: false,
        servingNote,
      };
    }
    if (prep.status === "failed") {
      return {
        label: "Có lỗi chuẩn bị",
        variant: "destructive",
        hint: prep.error_code
          ? `Mã lỗi: ${prep.error_code}`
          : "Không thể hoàn tất chuẩn bị nội dung.",
        isReadyForAssistant: false,
        servingNote,
      };
    }
    if (prep.status === "uncertain") {
      return {
        label: "Chưa xác định",
        variant: "warning",
        hint: "Trạng thái không chắc chắn; có thể thử lại.",
        isReadyForAssistant: false,
        servingNote,
      };
    }
    if (
      prep.status === "queued" ||
      prep.status === "waiting_ocr" ||
      prep.status === "compiling"
    ) {
      return {
        label: "Đang chuẩn bị",
        variant: "info",
        hint: prep.step || "Đang đọc hiểu văn bản...",
        isReadyForAssistant: false,
        servingNote,
      };
    }
  }

  // 3. OCR Processing status
  if (processing) {
    if (processing.status === "running" || processing.status === "queued") {
      return {
        label: "Đang bóc tách",
        variant: "info",
        hint: "Đang trích xuất văn bản từ tệp gốc...",
        isReadyForAssistant: false,
        servingNote,
      };
    }
    if (processing.status === "failed") {
      return {
        label: "Cần kiểm tra",
        variant: "destructive",
        hint: processing.error_code
          ? `Lỗi bóc tách: ${processing.error_code}`
          : "Trích xuất thất bại.",
        isReadyForAssistant: false,
        servingNote,
      };
    }
  }

  // 4. Derivation & Serving checks from summary
  if (summary?.derivations && summary.derivations.length > 0) {
    const servingDerivation = summary.derivations.find((d) => d.is_serving);
    if (servingDerivation && servingDerivation.readiness?.status === "ready") {
      return {
        label: "Sẵn sàng",
        variant: "success",
        hint: "Đã phát hành và sẵn sàng cho Trợ lý AI hỏi đáp.",
        isReadyForAssistant: true,
        servingNote,
      };
    }

    const latestDerivation = summary.derivations[0];
    if (latestDerivation.version) {
      const vStatus = latestDerivation.version.status;
      if (vStatus === "published") {
        return {
          label: "Đang đưa vào hỏi đáp",
          variant: "info",
          hint: "Đã phát hành, đang đồng bộ chỉ mục tìm kiếm.",
          isReadyForAssistant: false,
          servingNote,
        };
      }
      if (vStatus === "approved") {
        return {
          label: "Đã duyệt",
          variant: "success",
          hint: "Đã được phê duyệt, chờ quản trị viên phát hành.",
          isReadyForAssistant: false,
          servingNote,
        };
      }
    }

    if (processing?.status === "completed_with_warnings") {
      return {
        label: "Có cảnh báo ảnh",
        variant: "warning",
        hint: "Một số ảnh trong tệp chưa đọc được; phần văn bản còn lại vẫn dùng được. Cần đọc lại hoặc quản trị viên xác nhận trước khi xuất bản.",
        isReadyForAssistant: false,
        servingNote,
      };
    }

    if (
      latestDerivation.compilation_status === "completed" ||
      prep?.status === "ready"
    ) {
      return {
        label: "Bản nháp sẵn sàng",
        variant: "success",
        hint: "Bản chuẩn bị đã sẵn sàng để xem và chỉnh sửa.",
        isReadyForAssistant: false,
        servingNote,
      };
    }
  }

  // 5. Fallback when no derivations exist yet
  if (processing?.status === "completed_with_warnings") {
    return {
      label: "Đã bóc tách, có cảnh báo",
      variant: "warning",
      hint: "Đã bóc tách nội dung thô nhưng còn ảnh chưa đọc được. Cần đọc lại hoặc quản trị viên xác nhận trước khi xuất bản.",
      isReadyForAssistant: false,
      servingNote,
    };
  }

  if (processing?.status === "completed") {
    if (!summary && source.review?.can_approve) {
      return {
        label: "Chờ duyệt",
        variant: "warning",
        hint: "Đã hoàn tất rà soát chính tả và biên soạn; sẵn sàng duyệt.",
        isReadyForAssistant: false,
        servingNote,
      };
    }
    if (!summary && source.review) {
      return {
        label: "Chưa duyệt",
        variant: "secondary",
        hint: "Đã bóc tách nội dung; chưa duyệt tài liệu.",
        isReadyForAssistant: false,
        servingNote,
      };
    }
    return {
      label: "Đã bóc tách",
      variant: "success",
      hint: "Đã bóc tách nội dung thô, sẵn sàng để chuẩn bị bản biên soạn.",
      isReadyForAssistant: false,
      servingNote,
    };
  }

  if (source.status === "stored") {
    return {
      label: "Đã tải lên",
      variant: "secondary",
      hint: "Tệp đã lưu an toàn trong kho.",
      isReadyForAssistant: false,
      servingNote,
    };
  }

  return {
    label: source.status || "Chờ xử lý",
    variant: "secondary",
    isReadyForAssistant: false,
    servingNote,
  };
}

export type SourceStatusFilter =
  | "all"
  | "ready_to_approve"
  | "approved"
  | "published"
  | "processing"
  | "failed";

export type SourceSpellingFilter =
  | "all"
  | "needs_review"
  | "incomplete"
  | "running"
  | "clean"
  | "failed";

export function matchesSourceFilters(
  source: SourceResponse,
  filters?: {
    statusFilter?: SourceStatusFilter;
    spellingFilter?: SourceSpellingFilter;
  },
): boolean {
  const statusFilter = filters?.statusFilter ?? "all";
  const spellingFilter = filters?.spellingFilter ?? "all";

  if (statusFilter !== "all") {
    const versionStatus = source.review?.version_status;
    const procStatus = source.processing?.status;
    switch (statusFilter) {
      case "ready_to_approve":
        if (!source.review?.can_approve) return false;
        break;
      case "approved":
        if (versionStatus !== "approved") return false;
        break;
      case "published":
        if (versionStatus !== "published") return false;
        break;
      case "processing":
        if (procStatus !== "queued" && procStatus !== "running") return false;
        break;
      case "failed":
        if (
          procStatus !== "failed" &&
          resolveSourceDisplayStatus(source).variant !== "destructive"
        ) {
          return false;
        }
        break;
    }
  }

  if (spellingFilter !== "all") {
    const review = source.review;
    const spelling = review?.spelling;
    switch (spellingFilter) {
      case "needs_review":
        if (spelling !== "pending" && (review?.pending_count ?? 0) <= 0) {
          return false;
        }
        break;
      case "incomplete":
        if (spelling !== "partial" && spelling !== "waiting") return false;
        break;
      case "running":
        if (spelling !== "running") return false;
        break;
      case "clean":
        if (
          spelling !== "complete" &&
          spelling !== "selected" &&
          spelling !== "skipped"
        ) {
          return false;
        }
        break;
      case "failed":
        if (spelling !== "failed") return false;
        break;
    }
  }

  return true;
}
