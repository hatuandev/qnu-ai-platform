import { useRef, useState } from "react";
import { toast } from "sonner";
import {
  commitDecision,
  createCompiledDocument,
  createDecisionPreview,
  getCompiledVersion,
  getRegistrationMetadata,
  getReviewGate,
  registerCompiledDocumentVersion,
} from "@/api/documents/requests";
import type { DecisionPreviewRequest } from "@/api/documents/types";
import { getSource, getSourceSummary } from "@/api/knowledge/requests";
import type { SourceResponse } from "@/api/knowledge/types";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { displayDocumentTitle } from "@/lib/knowledge-studio-helpers";

function blockedReason(source: SourceResponse): string | null {
  const review = source.review;
  if (review?.version_status === "published") return "Đã phát hành";
  if (source.processing?.status === "completed_with_warnings")
    return "Cần đối chiếu cảnh báo bóc tách";
  if (!review?.compilation_run_id) return "Chưa có bản nháp hiện hành";
  if (review.version_status === "approved") return null;
  if (review.pending_count) return "Còn gợi ý chính tả cần xem";
  if (["waiting", "running", "failed", "partial"].includes(review.spelling))
    return "Chính tả chưa soát đủ";
  if (!review.can_approve) return "Chưa đủ điều kiện duyệt";
  return null;
}

async function approveAndPublishSource(source: SourceResponse) {
  const scope = [source.workspace_id, source.collection_id] as const;
  const current = await getSource(...scope, source.id, { includeReview: true });
  const blocked = blockedReason(current);
  if (blocked) throw new Error(blocked);
  const runId = current.review?.compilation_run_id;
  if (
    !runId ||
    runId !== source.review?.compilation_run_id ||
    current.current_revision_no !== source.current_revision_no
  ) {
    throw new Error("Tài liệu đã thay đổi. Hãy chọn lại bản mới.");
  }
  const summary = await getSourceSummary(...scope, source.id);
  const derivation = summary.derivations[0];
  if (
    summary.latest_revision_no !== current.current_revision_no ||
    derivation?.compilation_run_id !== runId
  ) {
    throw new Error("Bản nháp đã thay đổi. Hãy mở chi tiết tài liệu.");
  }

  let version: Awaited<ReturnType<typeof getCompiledVersion>>;
  if (derivation.version) {
    version = await getCompiledVersion(
      ...scope,
      derivation.version.document_id,
      derivation.version.version_id,
    );
  } else {
    if (!summary.capabilities.can_register)
      throw new Error("Cần quyền đăng ký bản nháp trước khi duyệt.");
    const metadata = await getRegistrationMetadata(...scope, runId);
    const data = {
      compilation_run_id: runId,
      automatic_metadata_sha256: metadata.sha256,
    };
    const documentId = summary.serving.served_document_id;
    const registered = documentId
      ? await registerCompiledDocumentVersion(
          ...scope,
          documentId,
          data,
          `reg_ver_${documentId}_${runId}`,
        )
      : await createCompiledDocument(
          ...scope,
          {
            ...data,
            document_key: `doc_${runId}`,
            title: displayDocumentTitle(current.title),
          },
          `reg_doc_${runId}`,
        );
    version = registered.version;
  }

  if (version.compilation_run_id !== runId) {
    throw new Error("Bản nháp đã thay đổi. Hãy mở chi tiết tài liệu.");
  }

  const ids = [version.document_id, version.id] as const;

  // Step 2: Approve if still in draft
  if (version.status === "draft") {
    if (!summary.capabilities.can_approve) {
      throw new Error("Bạn không có quyền duyệt tài liệu này.");
    }
    const skipUnreviewedGate = !current.review?.compilation_review_status;
    const gate = skipUnreviewedGate
      ? null
      : await getReviewGate(...scope, ...ids).catch((error: unknown) => {
          if (
            (error as { code?: string } | null)?.code !==
              "publication_review_required" ||
            current.review?.compilation_review_status
          )
            throw error;
          return null;
        });
    if (
      gate &&
      (gate.verdict !== "passed" ||
        gate.findings.length ||
        gate.spelling_in_progress)
    ) {
      throw new Error("Có nội dung cần đối chiếu trong màn chi tiết.");
    }
    const approveData: DecisionPreviewRequest = gate
      ? {
          action: "approve",
          reason: "Người dùng xác nhận duyệt và phát hành tài liệu đã chọn.",
          review_ack: {
            review_id: gate.review_id,
            report_sha256: gate.report_sha256,
            confirmed_reviewed: true,
            retrieval_metadata_sha256: version.retrieval_metadata_sha256,
            resolutions: [],
          },
        }
      : {
          action: "approve",
          reason: "Người dùng xác nhận duyệt và phát hành tài liệu đã chọn.",
          review_skip: {
            confirmed_skip: true,
            version_id: version.id,
            bundle_sha256: version.bundle_sha256,
            retrieval_metadata_sha256: version.retrieval_metadata_sha256,
          },
        };
    const latest = await getSource(...scope, source.id, {
      includeReview: true,
    });
    const latestBlock = blockedReason(latest);
    if (latestBlock) throw new Error(latestBlock);
    if (
      latest.review?.compilation_run_id !== runId ||
      latest.current_revision_no !== current.current_revision_no ||
      (!gate && latest.review?.compilation_review_status)
    ) {
      throw new Error(
        "Kết quả rà soát hoặc bản nháp đã thay đổi. Hãy chọn lại.",
      );
    }
    const approvePreview = await createDecisionPreview(
      ...scope,
      ...ids,
      approveData,
    );
    await commitDecision(
      ...scope,
      ...ids,
      {
        preview_id: approvePreview.id,
        preview_sha256: approvePreview.preview_sha256,
      },
      `dec_appr_${approvePreview.id}`,
    );
  } else if (version.status !== "approved") {
    throw new Error("Trạng thái tài liệu đã thay đổi. Hãy tải lại danh sách.");
  }

  // Step 3: Publish to trigger vector/FTS indexing
  if (summary.capabilities.can_publish) {
    const publishPreview = await createDecisionPreview(...scope, ...ids, {
      action: "publish",
      reason: "Phát hành bản đã duyệt để phục vụ tra cứu.",
    });
    await commitDecision(
      ...scope,
      ...ids,
      {
        preview_id: publishPreview.id,
        preview_sha256: publishPreview.preview_sha256,
      },
      `dec_pub_${publishPreview.id}`,
    );
  }
}

export function BulkApprovalDialog({
  sources,
  onClose,
  onComplete,
}: {
  sources: SourceResponse[];
  onClose: () => void;
  onComplete: (approved: string[]) => void;
}) {
  const submitting = useRef(false);
  const [progress, setProgress] = useState<number | null>(null);
  const [results, setResults] = useState<
    { id: string; reason: string | null }[] | null
  >(null);
  const rows = sources.map((source) => ({
    source,
    reason: blockedReason(source),
  }));
  const eligible = rows.filter(({ reason }) => !reason);

  async function submit() {
    if (submitting.current || !eligible.length) return;
    submitting.current = true;
    setProgress(0);
    const outcomes = [];
    for (const { source, reason } of rows) {
      let result = reason;
      if (!result) {
        try {
          await approveAndPublishSource(source);
        } catch (error: unknown) {
          result =
            error instanceof Error
              ? error.message
              : "Không thể duyệt và phát hành tài liệu.";
        }
        setProgress((count) => (count ?? 0) + 1);
      }
      outcomes.push({ id: source.id, reason: result });
    }
    const succeededIds = outcomes
      .filter(({ reason }) => !reason)
      .map(({ id }) => id);
    const failedCount = outcomes.length - succeededIds.length;
    setProgress(null);
    submitting.current = false;
    onComplete(succeededIds);
    if (failedCount === 0 && succeededIds.length > 0) {
      toast.success(
        `Đã duyệt và phát hành ${succeededIds.length} tài liệu. Hệ thống đang lập chỉ mục.`,
      );
      onClose();
      return;
    }
    setResults(outcomes);
  }

  const description = results
    ? `Đã duyệt và phát hành ${results.filter(({ reason }) => !reason).length}/${sources.length} tài liệu.`
    : progress !== null
      ? `Đang duyệt và phát hành ${progress}/${eligible.length} tài liệu…`
      : eligible.length === 0
        ? "Chưa có tài liệu nào trong danh sách chọn đủ điều kiện duyệt và phát hành."
        : eligible.length === sources.length
          ? `Bạn có chắc muốn duyệt và phát hành ${eligible.length} tài liệu đã chọn không?`
          : `Bạn có chắc muốn duyệt và phát hành ${eligible.length}/${sources.length} tài liệu đã chọn không?`;

  const failedResults = results
    ? results
        .map((item, index) => ({
          id: item.id,
          title: rows[index].source.title,
          reason: item.reason,
        }))
        .filter((item): item is { id: string; title: string; reason: string } =>
          Boolean(item.reason),
        )
    : [];

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !submitting.current) onClose();
      }}
    >
      <DialogContent
        showCloseButton={progress === null}
        className="sm:max-w-md"
      >
        <DialogHeader>
          <DialogTitle>Duyệt và phát hành tài liệu</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        {failedResults.length > 0 && (
          <ul className="max-h-[35vh] divide-y overflow-y-auto rounded-lg border border-border/60 px-3 text-sm">
            {failedResults.map((item) => (
              <li key={item.id} className="flex flex-col gap-0.5 py-2">
                <span className="break-words font-medium">{item.title}</span>
                <span className="text-xs text-destructive">{item.reason}</span>
              </li>
            ))}
          </ul>
        )}
        <DialogFooter>
          <Button
            variant="outline"
            disabled={progress !== null}
            onClick={onClose}
          >
            {results ? "Đóng" : "Hủy"}
          </Button>
          {!results && (
            <Button
              disabled={progress !== null || !eligible.length}
              onClick={() => void submit()}
            >
              Duyệt &amp; phát hành ({eligible.length})
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
