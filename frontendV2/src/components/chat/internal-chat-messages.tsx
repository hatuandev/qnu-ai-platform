import {
  ArrowUpRight,
  Bot,
  ChevronDown,
  Copy,
  Loader2,
  Quote,
  Square,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import type { AssistantResponse } from "@/api/assistants";
import type {
  ConversationTurn,
  DocumentDraft,
  ExportFormat,
} from "@/api/conversations";
import { SourceList } from "@/components/assistants/answer-body";
import {
  DocumentDraftCard,
  extractTurnDocumentDraft,
} from "@/components/assistants/document-preview-pane";
import { TurnFeedback } from "@/components/assistants/turn-feedback";
import { TurnResult } from "@/components/assistants/turn-result";
import { TurnTraceDetails } from "@/components/assistants/turn-trace";
import {
  FALLBACK_STARTER_PROMPTS,
  formatTime,
  STREAM_STAGE_LABEL,
  turnAnswerText,
} from "@/components/chat/internal-chat-helpers";
import { MarkdownContent } from "@/components/knowledge/markdown-content";
import { Button } from "@/components/ui/button";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import { cn, sanitizeDisplayText } from "@/lib/utils";

export function UserBubble({ question }: { question: string }) {
  return (
    <div className="flex justify-end min-w-0">
      <div className="max-w-[82%] min-w-0 break-words whitespace-pre-wrap rounded-3xl bg-muted/85 px-4 py-2.5 text-sm leading-relaxed text-foreground">
        {question}
      </div>
    </div>
  );
}

export function AssistantAvatar() {
  return (
    <div className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full border border-primary/20 bg-primary/10 text-primary">
      <Bot className="size-3.5" />
    </div>
  );
}

export function TurnRow({
  turn,
  suggestedPrompts,
  onCopy,
  onOpenEvidence,
  onPromptClick,
  enabledExportFormats = [],
  isActivePreview = false,
  downloadingFormat = null,
  onOpenPreview,
  onDownloadExport,
}: {
  turn: ConversationTurn;
  suggestedPrompts?: string[];
  onCopy: (text: string) => void;
  onOpenEvidence?: (evidenceId?: string, index?: number) => void;
  onPromptClick?: (prompt: string) => void;
  enabledExportFormats?: ExportFormat[];
  isActivePreview?: boolean;
  downloadingFormat?: ExportFormat | null;
  onOpenPreview?: (draft: DocumentDraft) => void;
  onDownloadExport?: (format: ExportFormat, draft: DocumentDraft) => void;
}) {
  const copyText = turnAnswerText(turn);
  const documentDraft = useMemo(
    () => extractTurnDocumentDraft(turn.rewrite_trace),
    [turn.rewrite_trace],
  );
  const trace =
    turn.result && turn.result.status !== "direct_reply"
      ? turn.result.trace
      : null;

  const durationSec = useMemo(() => {
    if (!turn.finished_at || !turn.created_at) return null;
    const diff =
      (new Date(turn.finished_at).getTime() -
        new Date(turn.created_at).getTime()) /
      1000;
    return diff > 0 ? `${diff.toFixed(1)}s` : null;
  }, [turn.finished_at, turn.created_at]);

  const sources =
    turn.result && turn.result.status !== "direct_reply"
      ? (turn.result.sources ?? [])
      : [];
  const sourcesCount = sources.length;
  const [quickSourcesOpen, setQuickSourcesOpen] = useState(false);

  return (
    <div className="space-y-4">
      <UserBubble question={turn.question} />
      <div className="flex items-start gap-3">
        <AssistantAvatar />
        <div className="min-w-0 flex-1 space-y-2.5 pt-0.5">
          <TurnResult
            turn={turn}
            suggestedPrompts={suggestedPrompts}
            hideSourceActions={Boolean(onOpenEvidence)}
            onSelectEvidence={(evidenceId, idx) =>
              onOpenEvidence?.(evidenceId, idx)
            }
            onPromptClick={onPromptClick}
          />
          {documentDraft && enabledExportFormats.length > 0 ? (
            <DocumentDraftCard
              draft={documentDraft}
              enabledFormats={enabledExportFormats}
              isActivePreview={isActivePreview}
              downloadingFormat={downloadingFormat}
              onOpenPreview={() => onOpenPreview?.(documentDraft)}
              onDownload={(fmt) => onDownloadExport?.(fmt, documentDraft)}
            />
          ) : null}
          <Collapsible
            open={quickSourcesOpen}
            onOpenChange={setQuickSourcesOpen}
          >
            <div className="flex flex-wrap items-center justify-between gap-2 pt-1 text-xs text-muted-foreground">
              <div className="flex items-center gap-2 flex-wrap tabular-nums">
                <span>
                  {formatTime(turn.created_at)}
                  {durationSec ? ` · ${durationSec}` : ""}
                </span>
                {sourcesCount > 0 && onOpenEvidence ? (
                  <>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="h-7 gap-1.5 rounded-md border-primary/25 bg-primary/5 px-2.5 text-xs font-medium text-primary hover:bg-primary/10 hover:text-primary"
                      onClick={() => onOpenEvidence(sources[0]?.evidence_id, 1)}
                      title="Mở ngăn đối soát nguồn dẫn chứng"
                    >
                      <Quote className="size-3" />
                      <span>{sourcesCount} nguồn đối soát</span>
                    </Button>
                    <CollapsibleTrigger asChild>
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        className="h-7 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
                      >
                        <span>Xem nhanh</span>
                        <ChevronDown
                          className={cn(
                            "size-3.5 transition-transform",
                            quickSourcesOpen && "rotate-180",
                          )}
                        />
                      </Button>
                    </CollapsibleTrigger>
                  </>
                ) : null}
                {trace ? <TurnTraceDetails turn={turn} trace={trace} /> : null}
              </div>
              <div className="flex items-center gap-1">
                <TurnFeedback
                  turnId={turn.id}
                  conversationId={turn.conversation_id}
                  initialFeedback={turn.feedback}
                />
                {copyText ? (
                  <Button
                    variant="ghost"
                    size="sm"
                    className="size-7 p-0 text-muted-foreground hover:text-foreground cursor-pointer"
                    title="Sao chép câu trả lời"
                    onClick={() => onCopy(copyText)}
                  >
                    <Copy className="size-3.5" />
                    <span className="sr-only">Sao chép câu trả lời</span>
                  </Button>
                ) : null}
              </div>
            </div>
            {sourcesCount > 0 ? (
              <CollapsibleContent className="pt-2">
                <SourceList sources={sources} />
              </CollapsibleContent>
            ) : null}
          </Collapsible>
        </div>
      </div>
    </div>
  );
}

export function PendingRow({
  question,
  stage,
  streamText,
  onCancel,
}: {
  question: string;
  stage?: string | null;
  streamText?: string;
  onCancel?: () => void;
}) {
  const [seconds, setSeconds] = useState(0);

  useEffect(() => {
    const timer = setInterval(() => {
      setSeconds((prev) => prev + 1);
    }, 1000);
    return () => clearInterval(timer);
  }, []);

  const stageText = useMemo(() => {
    if (stage && STREAM_STAGE_LABEL[stage]) {
      return STREAM_STAGE_LABEL[stage];
    }
    return "Đang kết nối & chuẩn bị xử lý câu hỏi...";
  }, [stage]);

  const hasText = Boolean(streamText && streamText.trim().length > 0);

  return (
    <div className="space-y-4">
      <UserBubble question={question} />
      <div className="flex items-start gap-3">
        <AssistantAvatar />
        <div className="min-w-0 flex-1 space-y-2.5 pt-0.5">
          {hasText ? (
            <div className="text-sm leading-7 text-foreground">
              <MarkdownContent
                content={streamText ?? ""}
                compact
                suffix={
                  <span
                    aria-hidden="true"
                    className="ml-1 inline-block h-3.5 w-1.5 animate-pulse rounded-xs bg-primary/70 align-middle"
                  />
                }
              />
            </div>
          ) : null}
          <div className="flex items-center justify-between gap-3 text-xs text-muted-foreground">
            <div className="flex min-w-0 items-center gap-2">
              <Loader2 className="size-3.5 shrink-0 animate-spin text-primary" />
              <span className="truncate">{stageText}</span>
              <span className="tabular-nums text-muted-foreground/75 shrink-0">
                {seconds}s
              </span>
            </div>
            {onCancel ? (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 px-2 text-xs gap-1 text-muted-foreground hover:text-destructive cursor-pointer shrink-0"
                onClick={onCancel}
                title="Dừng lượt hỏi này"
              >
                <Square className="size-2.5 fill-current" />
                <span>Dừng</span>
              </Button>
            ) : null}
          </div>
        </div>
      </div>
    </div>
  );
}

export function WelcomePanel({
  assistant,
  isCollectionEmpty,
  isCollectionUnbound,
  onPick,
}: {
  assistant: AssistantResponse;
  isCollectionEmpty: boolean;
  isCollectionUnbound: boolean;
  onPick: (question: string) => void;
}) {
  const prompts = useMemo(() => {
    const configured =
      assistant.rag_policy?.suggested_prompts ??
      assistant.suggested_prompts ??
      [];
    const cleaned = configured.map((p) => p.trim()).filter(Boolean);
    return cleaned.length > 0 ? cleaned : FALLBACK_STARTER_PROMPTS;
  }, [assistant]);

  return (
    <div className="mx-auto flex max-w-2xl flex-col items-center space-y-8 py-10 sm:py-16">
      <div className="space-y-2.5 text-center">
        <div className="mx-auto flex size-11 items-center justify-center rounded-xl bg-primary/10 text-primary">
          <Bot className="size-5" />
        </div>
        <h2 className="text-xl font-semibold tracking-tight text-foreground">
          {assistant.name}
        </h2>
        <p className="mx-auto max-w-lg text-sm leading-relaxed text-muted-foreground">
          {sanitizeDisplayText(assistant.description) ||
            "Tra cứu văn bản, đối chiếu bảng biểu và trích dẫn nguồn chính thức."}
        </p>
      </div>

      <div className="w-full space-y-3">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
          {prompts.map((promptText) => (
            <button
              key={promptText}
              type="button"
              disabled={isCollectionUnbound}
              onClick={() => onPick(promptText)}
              className={cn(
                "group flex items-start justify-between gap-3 rounded-xl border border-border/60 bg-card/70 px-4 py-3 text-left transition-colors hover:border-primary/40 hover:bg-muted/40 cursor-pointer",
                isCollectionUnbound && "opacity-50 cursor-not-allowed",
              )}
            >
              <span className="text-sm leading-snug text-foreground/90 group-hover:text-foreground line-clamp-2">
                {promptText}
              </span>
              <ArrowUpRight className="mt-0.5 size-4 shrink-0 text-muted-foreground/60 transition-colors group-hover:text-primary" />
            </button>
          ))}
        </div>

        {isCollectionUnbound || isCollectionEmpty ? (
          <p className="px-1 text-center text-xs leading-relaxed text-muted-foreground">
            {isCollectionUnbound
              ? "Trợ lý đang hoạt động ở chế độ hội thoại trực tiếp theo Persona cấu hình."
              : "Kho tri thức chưa có tài liệu xuất bản nên hiện chỉ hỗ trợ chào hỏi và giới thiệu."}
          </p>
        ) : null}
      </div>
    </div>
  );
}
