import {
  Bot,
  Check,
  Copy,
  Loader2,
  Sparkles,
  ThumbsDown,
  ThumbsUp,
  TriangleAlert,
} from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import type { ExportFormat } from "@/api/conversations";
import type { PublicDocumentDraft } from "@/api/publications";
import {
  DocumentDraftCard,
  stripDocumentMarkers,
} from "@/components/assistants/document-preview-pane";
import {
  type PublicMessage,
  STREAM_STAGE_LABELS,
  stripPublicCitations,
} from "@/components/chat/public-chat-helpers";
import { MarkdownContent } from "@/components/knowledge/markdown-content";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { cn } from "@/lib/utils";

export function MessageActionBar({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const [feedback, setFeedback] = useState<"like" | "dislike" | null>(null);
  const [dislikeSubmitted, setDislikeSubmitted] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      toast.success("Đã sao chép câu trả lời vào bộ nhớ tạm");
      setTimeout(() => setCopied(false), 2000);
    } catch {
      toast.error("Không thể sao chép văn bản");
    }
  };

  const handleLike = () => {
    if (feedback === "like") return;
    setFeedback("like");
    toast.success("Cảm ơn bạn đã đánh giá hữu ích!");
  };

  const handleDislikeReason = (reason: string) => {
    setFeedback("dislike");
    setDislikeSubmitted(true);
    toast.info(`Đã ghi nhận góp ý: ${reason}`);
  };

  return (
    <div className="mt-2 flex items-center gap-1 text-muted-foreground">
      <Button
        type="button"
        variant="ghost"
        size="sm"
        className="h-7 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground cursor-pointer"
        onClick={handleCopy}
        title="Sao chép nội dung"
      >
        {copied ? (
          <>
            <Check className="size-3.5 text-emerald-600 dark:text-emerald-400" />
            <span className="text-emerald-600 dark:text-emerald-400">
              Đã chép
            </span>
          </>
        ) : (
          <>
            <Copy className="size-3.5" />
            <span>Sao chép</span>
          </>
        )}
      </Button>

      <Button
        type="button"
        variant="ghost"
        size="sm"
        className={cn(
          "h-7 gap-1 px-2 text-xs hover:text-foreground cursor-pointer",
          feedback === "like" && "text-primary font-medium",
        )}
        onClick={handleLike}
        title="Câu trả lời hữu ích"
      >
        <ThumbsUp className="size-3.5" />
        {feedback === "like" ? <span>Hữu ích</span> : null}
      </Button>

      <Popover>
        <PopoverTrigger asChild>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className={cn(
              "h-7 gap-1 px-2 text-xs hover:text-foreground cursor-pointer",
              feedback === "dislike" && "text-destructive font-medium",
            )}
            title="Chưa hài lòng"
          >
            <ThumbsDown className="size-3.5" />
            {feedback === "dislike" ? <span>Đã góp ý</span> : null}
          </Button>
        </PopoverTrigger>
        <PopoverContent className="w-64 p-2.5 text-xs" align="start">
          {dislikeSubmitted ? (
            <p className="py-1 text-center text-xs text-muted-foreground">
              Cảm ơn bạn. Ý kiến đóng góp sẽ giúp trợ lý cải thiện tốt hơn.
            </p>
          ) : (
            <div className="space-y-1.5">
              <p className="text-xs font-semibold text-foreground">
                Lý do chưa hài lòng:
              </p>
              <div className="flex flex-col gap-1">
                {[
                  "Thông tin chưa chính xác",
                  "Chưa trả lời đúng trọng tâm câu hỏi",
                  "Thông tin quá vắn tắt hoặc khó hiểu",
                ].map((reason) => (
                  <button
                    key={reason}
                    type="button"
                    className="rounded px-2 py-1 text-left text-xs text-muted-foreground transition-colors hover:bg-muted hover:text-foreground cursor-pointer"
                    onClick={() => handleDislikeReason(reason)}
                  >
                    • {reason}
                  </button>
                ))}
              </div>
            </div>
          )}
        </PopoverContent>
      </Popover>
    </div>
  );
}

export function SendingProgress({
  stage,
  streamedText,
}: {
  stage?: string | null;
  streamedText?: string;
}) {
  const [fallbackIndex, setFallbackIndex] = useState(0);
  const [streamPaused, setStreamPaused] = useState(false);

  useEffect(() => {
    const timer1 = setTimeout(() => setFallbackIndex(1), 2200);
    const timer2 = setTimeout(() => setFallbackIndex(2), 5200);
    return () => {
      clearTimeout(timer1);
      clearTimeout(timer2);
    };
  }, []);

  useEffect(() => {
    if (!streamedText) {
      setStreamPaused(false);
      return;
    }
    setStreamPaused(false);
    const pauseTimer = setTimeout(() => setStreamPaused(true), 2400);
    return () => clearTimeout(pauseTimer);
  }, [streamedText]);

  const fallbackStages = [
    "Đang tìm thông tin phù hợp...",
    "Đang kiểm tra chi tiết...",
    "Đang hoàn thiện câu trả lời...",
  ];

  const cleanStream = streamedText
    ? stripDocumentMarkers(stripPublicCitations(streamedText))
    : "";

  if (cleanStream.trim()) {
    return (
      <div className="flex items-start gap-3">
        <div className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full border border-primary/20 bg-primary/10 text-primary">
          <Bot className="size-3.5" />
        </div>
        <div className="min-w-0 flex-1 pt-0.5">
          <MarkdownContent
            content={cleanStream}
            suffix={
              <span
                aria-hidden="true"
                className="ml-1 inline-block h-3.5 w-1.5 animate-pulse rounded-xs bg-primary/70 align-middle"
              />
            }
          />
          {stage === "validation" ||
          stage === "verification" ||
          streamPaused ? (
            <div className="mt-1.5 flex items-center gap-1.5 text-xs text-muted-foreground">
              <span className="inline-block size-1.5 animate-pulse rounded-full bg-primary" />
              <span>
                {stage === "validation" || stage === "verification"
                  ? "Đang kiểm tra độ chính xác..."
                  : "Đang đối chiếu số liệu & hoàn thiện..."}
              </span>
            </div>
          ) : null}
        </div>
      </div>
    );
  }

  const label =
    (stage && STREAM_STAGE_LABELS[stage]) || fallbackStages[fallbackIndex];

  return (
    <div className="flex items-start gap-3">
      <div className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full border border-primary/20 bg-primary/10 text-primary">
        <Bot className="size-3.5" />
      </div>
      <div className="flex items-center gap-2 pt-1.5 text-xs text-muted-foreground">
        <Loader2 className="size-3.5 shrink-0 animate-spin text-primary" />
        <span className="transition-opacity duration-300">{label}</span>
      </div>
    </div>
  );
}

export function SuggestedPromptChips({
  prompts,
  onSelect,
  disabled,
}: {
  prompts: string[];
  onSelect: (prompt: string) => void;
  disabled: boolean;
}) {
  if (prompts.length === 0) return null;
  return (
    <div className="space-y-1.5 pt-1 animate-in fade-in-50 duration-300">
      <p className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
        <Sparkles className="size-3 text-primary" />
        <span>Gợi ý câu hỏi tiếp theo:</span>
      </p>
      <div className="flex flex-wrap gap-1.5">
        {prompts.map((prompt) => (
          <Button
            key={prompt}
            type="button"
            variant="outline"
            size="sm"
            className="h-auto max-w-full justify-start rounded-full border-border/70 bg-card/60 px-3 py-1 text-left text-xs font-normal leading-relaxed hover:border-primary/50 hover:bg-muted cursor-pointer"
            disabled={disabled}
            onClick={() => onSelect(prompt)}
          >
            <span className="truncate">{prompt}</span>
          </Button>
        ))}
      </div>
    </div>
  );
}

export function MessageBubble({
  message,
  enabledExportFormats = [],
  isActivePreview = false,
  downloadingFormat = null,
  onOpenPreview,
  onDownloadExport,
}: {
  message: PublicMessage;
  enabledExportFormats?: ExportFormat[];
  isActivePreview?: boolean;
  downloadingFormat?: ExportFormat | null;
  onOpenPreview?: (draft: PublicDocumentDraft) => void;
  onDownloadExport?: (format: ExportFormat, draft: PublicDocumentDraft) => void;
}) {
  if (message.role === "user") {
    return (
      <div className="flex justify-end">
        <div className="max-w-[78%] rounded-3xl bg-muted/85 px-4 py-2.5 text-sm leading-relaxed text-foreground">
          <p className="whitespace-pre-wrap">{message.text}</p>
        </div>
      </div>
    );
  }

  if (message.tone === "error") {
    return (
      <div className="flex items-start gap-3">
        <div className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full border border-destructive/30 bg-destructive/10 text-destructive">
          <TriangleAlert className="size-3.5" />
        </div>
        <div className="max-w-[88%] rounded-2xl border border-destructive/30 bg-destructive/5 px-3.5 py-2.5 text-sm leading-relaxed text-destructive">
          <p className="whitespace-pre-wrap">{message.text}</p>
        </div>
      </div>
    );
  }

  const cleanText = stripDocumentMarkers(stripPublicCitations(message.text));
  const docDraft = message.documentDraft;

  return (
    <div className="flex items-start gap-3">
      <div className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full border border-primary/20 bg-primary/10 text-primary">
        <Bot className="size-3.5" />
      </div>
      <div className="min-w-0 flex-1 pt-0.5">
        <MarkdownContent
          content={cleanText}
          className={
            message.tone === "insufficient"
              ? "italic text-muted-foreground"
              : undefined
          }
        />
        {docDraft && enabledExportFormats.length > 0 ? (
          <DocumentDraftCard
            draft={docDraft}
            enabledFormats={enabledExportFormats}
            isActivePreview={isActivePreview}
            downloadingFormat={downloadingFormat}
            onOpenPreview={() => onOpenPreview?.(docDraft)}
            onDownload={(fmt) => onDownloadExport?.(fmt, docDraft)}
          />
        ) : null}
        <MessageActionBar text={cleanText} />
      </div>
    </div>
  );
}
