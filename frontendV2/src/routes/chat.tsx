import { useQueryClient } from "@tanstack/react-query";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import {
  ArrowUp,
  ArrowUpRight,
  Bot,
  Copy,
  Cpu,
  Database,
  Loader2,
  MessageCircle,
  PanelLeft,
  PanelLeftClose,
  Plus,
  Quote,
  RefreshCw,
  Square,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import type { AnswerSource } from "@/api/answer-reviews";
import {
  type AssistantResponse,
  useAssistantReadinessQuery,
  useAssistantsQuery,
} from "@/api/assistants";
import { ApiProblemError } from "@/api/client";
import {
  type ConversationTurn,
  conversationKeys,
  type DocumentDraft,
  downloadTurnExport,
  type ExportFormat,
  useAssistantConversationsQuery,
  useConversationTurnsQuery,
  useCreateConversationMutation,
  useSendTurnStreamMutation,
} from "@/api/conversations";
import { useCatalogQuery } from "@/api/modelops";
import { EmptyState } from "@/components/admin/empty-state";
import {
  DocumentDraftCard,
  DocumentPreviewPane,
  extractTurnDocumentDraft,
} from "@/components/assistants/document-preview-pane";
import { EvidenceDrawer } from "@/components/assistants/evidence-drawer";
import {
  modelNameLabel,
  modelWithProviderLabel,
  providerLabel,
} from "@/components/assistants/model-label";
import { TurnFeedback } from "@/components/assistants/turn-feedback";
import {
  TURN_ERROR_TEXT,
  TurnResult,
} from "@/components/assistants/turn-result";
import { TurnTraceDetails } from "@/components/assistants/turn-trace";
import { MarkdownContent } from "@/components/knowledge/markdown-content";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { useSmoothStreamText } from "@/hooks/use-smooth-stream";
import { useUiStore } from "@/lib/ui-store";
import { cn, sanitizeDisplayText } from "@/lib/utils";

export const Route = createFileRoute("/chat")({
  component: ChatPage,
  validateSearch: (search: Record<string, unknown>): { q?: string } => {
    const question = typeof search.q === "string" ? search.q.trim() : "";
    return question ? { q: question.slice(0, 500) } : {};
  },
});

const DRAFT_VALUE = "__draft__";
const DEFAULT_MODEL_VALUE = "__default__";
const MODEL_OVERRIDE_STORAGE_KEY = "qnu.chat.modelOverrides.v1";

function readStoredModelOverrides(): Record<string, string> {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.localStorage.getItem(MODEL_OVERRIDE_STORAGE_KEY);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return {};
    }
    return Object.fromEntries(
      Object.entries(parsed).filter(
        (entry): entry is [string, string] =>
          typeof entry[0] === "string" &&
          typeof entry[1] === "string" &&
          entry[1].trim().length > 0,
      ),
    );
  } catch {
    return {};
  }
}

function writeStoredModelOverrides(map: Record<string, string>): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(
      MODEL_OVERRIDE_STORAGE_KEY,
      JSON.stringify(map),
    );
  } catch {
    // Ignore storage quota or private browsing errors.
  }
}

const FALLBACK_STARTER_PROMPTS = [
  "Trong kho tri thức hiện có những văn bản, quyết định nào đang được áp dụng?",
  "Tóm tắt các quy định quan trọng nhất liên quan đến lĩnh vực của trợ lý này.",
];

function formatRelativeDay(isoString: string): string {
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return "";
  const now = new Date();
  const isSameDay =
    date.getDate() === now.getDate() &&
    date.getMonth() === now.getMonth() &&
    date.getFullYear() === now.getFullYear();
  if (isSameDay) {
    return date.toLocaleTimeString("vi-VN", {
      hour: "2-digit",
      minute: "2-digit",
    });
  }
  return date.toLocaleDateString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
  });
}

function formatTime(isoString: string): string {
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString("vi-VN", {
    hour: "2-digit",
    minute: "2-digit",
  });
}

function turnAnswerText(turn: ConversationTurn): string | null {
  if (!turn.result) return null;
  if (turn.result.status === "direct_reply") {
    const ans = turn.result.answer?.trim();
    return ans && ans !== "{}" ? ans : null;
  }
  const text =
    turn.result.statements.length > 0
      ? turn.result.statements.map((statement) => statement.text).join("\n")
      : (turn.result.answer ?? "");
  const trimmed = text.trim();
  return trimmed && trimmed !== "{}" ? trimmed : null;
}

function UserBubble({ question }: { question: string }) {
  return (
    <div className="flex justify-end min-w-0">
      <div className="max-w-[82%] min-w-0 break-words whitespace-pre-wrap rounded-2xl rounded-tr-xs bg-primary px-4 py-2.5 text-sm leading-relaxed text-primary-foreground">
        {question}
      </div>
    </div>
  );
}

function AssistantAvatar() {
  return (
    <div className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
      <Bot className="size-4" />
    </div>
  );
}

function TurnRow({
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

  const sourcesCount =
    turn.result && turn.result.status !== "direct_reply"
      ? (turn.result.sources?.length ?? 0)
      : 0;

  return (
    <div className="space-y-4">
      <UserBubble question={turn.question} />
      <div className="flex items-start gap-3">
        <AssistantAvatar />
        <div className="min-w-0 flex-1 space-y-3 pt-0.5">
          <TurnResult
            turn={turn}
            suggestedPrompts={suggestedPrompts}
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
          <div className="flex flex-wrap items-center justify-between gap-2 pt-1 text-xs text-muted-foreground">
            <div className="flex items-center gap-2.5 flex-wrap tabular-nums">
              <span>
                {formatTime(turn.created_at)}
                {durationSec ? ` (${durationSec})` : ""}
              </span>
              {sourcesCount > 0 && onOpenEvidence ? (
                <button
                  type="button"
                  className="inline-flex items-center gap-1 rounded-md border border-primary/25 bg-primary/5 px-2 py-0.5 text-xs font-medium text-primary transition-colors hover:bg-primary/10 cursor-pointer"
                  onClick={() => onOpenEvidence(undefined, 1)}
                  title="Mở ngăn đối soát nguồn dẫn chứng"
                >
                  <Quote className="size-3" />
                  <span>{sourcesCount} căn cứ đối soát</span>
                </button>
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
        </div>
      </div>
    </div>
  );
}

const STREAM_STAGE_LABEL: Record<string, string> = {
  retrieval: "Đang tìm kiếm tài liệu & xếp hạng nguồn...",
  context: "Đang mở rộng ngữ cảnh & đối soát bảng biểu...",
  generation: "Đang tạo câu trả lời...",
  appeal: "Đang rà soát & đối chiếu lại bằng chứng...",
  validation: "Đang đối soát dẫn chứng & hoàn tất...",
  verification: "Đang kiểm chứng căn cứ câu trả lời...",
};

function PendingRow({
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

function WelcomePanel({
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

function ChatPage() {
  const workspaceId = useUiStore((state) => state.activeWorkspaceId);
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const scrollRef = useRef<HTMLDivElement>(null);
  const abortControllerRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      abortControllerRef.current?.abort();
    };
  }, []);

  const [selectedAssistantId, setSelectedAssistantId] = useState<string | null>(
    null,
  );
  const [selectedConversationId, setSelectedConversationId] = useState<
    string | null
  >(null);
  const [isDraftMode, setIsDraftMode] = useState(false);
  const [localTurn, setLocalTurn] = useState<{
    conversationId: string;
    turnNo: number;
  } | null>(null);
  const [pendingQuestion, setPendingQuestion] = useState<string | null>(null);
  const [streamStage, setStreamStage] = useState<string | null>(null);
  const [streamText, setStreamText] = useState("");
  const [input, setInput] = useState("");
  const { q: presetQuestion } = Route.useSearch();

  const [evidenceState, setEvidenceState] = useState<{
    open: boolean;
    sources: AnswerSource[];
    selectedEvidenceId?: string | null;
    selectedIndex?: number | null;
    turnNo?: number;
    question?: string;
  }>({
    open: false,
    sources: [],
  });
  const [previewState, setPreviewState] = useState<{
    turnId: string;
    conversationId: string;
    draft: DocumentDraft;
  } | null>(null);
  const [isHistoryOpen, setIsHistoryOpen] = useState(true);
  const [mobileHistoryOpen, setMobileHistoryOpen] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const [isPreviewExpanded, setIsPreviewExpanded] = useState(false);
  const [downloadingState, setDownloadingState] = useState<{
    turnId: string;
    format: ExportFormat;
  } | null>(null);

  // A question handed over from the landing page prefills the composer once,
  // then the query param is dropped so a reload starts a clean conversation.
  useEffect(() => {
    if (!presetQuestion) return;
    setInput(presetQuestion);
    void navigate({ to: "/chat", search: {}, replace: true });
  }, [presetQuestion, navigate]);

  const assistantsQuery = useAssistantsQuery(workspaceId);
  const assistants = assistantsQuery.data ?? [];

  const assistant = useMemo(() => {
    if (selectedAssistantId) {
      const selected = assistants.find(
        (item) => item.id === selectedAssistantId,
      );
      if (selected) return selected;
    }
    return assistants.find((item) => item.is_active) ?? assistants[0] ?? null;
  }, [assistants, selectedAssistantId]);

  const enabledExportFormats = useMemo<ExportFormat[]>(() => {
    const policy = assistant?.rag_policy;
    const formats: ExportFormat[] = [];
    if (policy?.allow_export_docx) formats.push("docx");
    if (policy?.allow_export_pdf) formats.push("pdf");
    if (policy?.allow_export_xlsx) formats.push("xlsx");
    return formats;
  }, [assistant?.rag_policy]);

  const conversationsQuery = useAssistantConversationsQuery(
    workspaceId,
    assistant?.id,
  );
  const conversations = conversationsQuery.data ?? [];

  const activeConversationId = isDraftMode
    ? null
    : (selectedConversationId ?? conversations[0]?.id ?? null);

  const activeConversation = useMemo(() => {
    if (isDraftMode || !activeConversationId) return null;
    return (
      conversations.find((item) => item.id === activeConversationId) ?? null
    );
  }, [conversations, isDraftMode, activeConversationId]);

  const turnsQuery = useConversationTurnsQuery(
    workspaceId,
    activeConversationId,
    !isDraftMode,
  );
  const turns = turnsQuery.data ?? [];

  const readinessQuery = useAssistantReadinessQuery(workspaceId, assistant?.id);
  const readiness = readinessQuery.data;

  const catalogQuery = useCatalogQuery(workspaceId, Boolean(workspaceId));
  const chatModels = useMemo(() => {
    const allChat = (catalogQuery.data ?? []).filter((item) =>
      item.capabilities.includes("chat"),
    );
    const visibleIds = assistant?.rag_policy?.visible_chat_provider_ids;
    if (!visibleIds || visibleIds.length === 0) return allChat;
    const allowed = new Set(visibleIds);
    const filtered = allChat.filter((item) => allowed.has(item.id));
    return filtered.length > 0 ? filtered : allChat;
  }, [catalogQuery.data, assistant?.rag_policy?.visible_chat_provider_ids]);

  const [modelOverrides, setModelOverrides] = useState<Record<string, string>>(
    () => readStoredModelOverrides(),
  );

  const modelSessionKey = useMemo(() => {
    if (!workspaceId || !assistant) return null;
    const scope = activeConversationId ?? DRAFT_VALUE;
    return `${workspaceId}:${assistant.id}:${scope}`;
  }, [workspaceId, assistant, activeConversationId]);

  const storedModelId = modelSessionKey
    ? (modelOverrides[modelSessionKey] ?? null)
    : null;
  const selectedModelItem = useMemo(() => {
    if (!storedModelId) return null;
    return (
      chatModels.find(
        (entry) =>
          entry.id === storedModelId || entry.model_name === storedModelId,
      ) ?? null
    );
  }, [chatModels, storedModelId]);
  const effectiveModelId = selectedModelItem ? selectedModelItem.id : null;
  const modelSelectValue = effectiveModelId ?? DEFAULT_MODEL_VALUE;

  const createMutation = useCreateConversationMutation(workspaceId);
  const sendMutation = useSendTurnStreamMutation(workspaceId);

  const isSending = pendingQuestion !== null;
  const isInactive = assistant ? !assistant.is_active : false;
  const isCollectionUnbound =
    Boolean(assistant) && (assistant?.collection_ids?.length ?? 0) === 0;
  const isCollectionEmpty =
    !isCollectionUnbound && readiness?.status === "empty";
  const isIndexWarning =
    readiness?.status === "outdated" ||
    readiness?.status === "not_indexed" ||
    readiness?.status === "failed" ||
    readiness?.status === "uncertain" ||
    readiness?.status === "syncing";
  const isComposerDisabled =
    !assistant || isInactive || isSending || !workspaceId;

  const modelLabel = useMemo(() => {
    if (!assistant) return "";
    if (selectedModelItem) {
      return modelWithProviderLabel(selectedModelItem);
    }
    if (assistant.chat_provider_id) {
      const item = catalogQuery.data?.find(
        (entry) => entry.id === assistant.chat_provider_id,
      );
      return item ? modelWithProviderLabel(item) : "Mô hình đã cấu hình";
    }
    const systemDefault = chatModels.find((entry) =>
      entry.default_capabilities.includes("chat"),
    );
    return systemDefault
      ? modelWithProviderLabel(systemDefault)
      : "Mô hình mặc định";
  }, [assistant, catalogQuery.data, chatModels, selectedModelItem]);

  const handleModelChange = (value: string) => {
    if (isSending || !modelSessionKey) return;
    setModelOverrides((prev) => {
      const next = { ...prev };
      if (value === DEFAULT_MODEL_VALUE) {
        delete next[modelSessionKey];
      } else {
        next[modelSessionKey] = value;
      }
      writeStoredModelOverrides(next);
      return next;
    });
  };

  const turnCount = turns.length;

  const smoothStreamText = useSmoothStreamText(streamText, isSending);

  useEffect(() => {
    const container = scrollRef.current;
    if (!container) return;
    if (turnCount === 0 && !pendingQuestion && !activeConversationId) return;
    container.scrollTo({ top: container.scrollHeight, behavior: "smooth" });
  }, [turnCount, pendingQuestion, activeConversationId]);

  useEffect(() => {
    if (!smoothStreamText) return;
    const container = scrollRef.current;
    if (!container) return;
    const distanceFromBottom =
      container.scrollHeight - container.scrollTop - container.clientHeight;
    if (distanceFromBottom < 140) {
      container.scrollTop = container.scrollHeight;
    }
  }, [smoothStreamText]);

  const handleAssistantChange = (assistantId: string) => {
    if (isSending) return;
    setSelectedAssistantId(assistantId);
    setSelectedConversationId(null);
    setIsDraftMode(false);
    setLocalTurn(null);
    setInput("");
    setPreviewState(null);
    setIsPreviewExpanded(false);
  };

  const handleConversationChange = (value: string) => {
    if (isSending) return;
    setLocalTurn(null);
    setPreviewState(null);
    setIsPreviewExpanded(false);
    if (value === DRAFT_VALUE) {
      setSelectedConversationId(null);
      setIsDraftMode(true);
      return;
    }
    setSelectedConversationId(value);
    setIsDraftMode(false);
  };

  const handleNewConversation = () => {
    if (isSending) return;
    setSelectedConversationId(null);
    setIsDraftMode(true);
    setLocalTurn(null);
    setInput("");
    setPreviewState(null);
    setIsPreviewExpanded(false);
  };

  const handleRefresh = () => {
    void conversationsQuery.refetch();
    if (activeConversationId) {
      void turnsQuery.refetch();
    }
  };

  const handleCopy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast.success("Đã sao chép câu trả lời.");
    } catch {
      toast.error("Trình duyệt không cho phép sao chép nội dung.");
    }
  };

  const appendTurnToCache = (
    conversationId: string,
    turn: ConversationTurn,
  ) => {
    if (!workspaceId) return;
    const key = conversationKeys.turns(workspaceId, conversationId);
    queryClient.setQueryData<ConversationTurn[]>(key, (previous) =>
      previous
        ? [...previous.filter((item) => item.id !== turn.id), turn].sort(
            (left, right) => left.turn_no - right.turn_no,
          )
        : [turn],
    );
  };

  const handleCancel = () => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    setPendingQuestion(null);
    setStreamStage(null);
    setStreamText("");
    toast.info("Đã hủy lượt hỏi.");
  };

  const handleSendError = (
    error: unknown,
    failedQuestion?: string,
    failedProviderId?: string,
  ) => {
    setLocalTurn(null);
    const restoreQuestion = () => {
      if (failedQuestion) {
        setInput((prev) => (prev.trim() ? prev : failedQuestion));
      }
    };
    if (!(error instanceof ApiProblemError)) {
      if (error instanceof Error && error.name === "AbortError") {
        toast.info("Đã hủy lượt hỏi.");
        return;
      }
      restoreQuestion();
      toast.error(
        error instanceof Error ? error.message : "Không gửi được câu hỏi.",
      );
      return;
    }
    if (error.status === 0) {
      restoreQuestion();
      toast.error(
        "Không kết nối được máy chủ hoặc yêu cầu bị quá thời gian. Vui lòng thử lại.",
      );
      return;
    }
    if (error.code === "conversation_model_unavailable") {
      const assistantPrefix =
        workspaceId && assistant?.id ? `${workspaceId}:${assistant.id}:` : null;
      setModelOverrides((prev) => {
        let changed = false;
        const next = { ...prev };
        if (modelSessionKey && modelSessionKey in next) {
          delete next[modelSessionKey];
          changed = true;
        }
        if (assistantPrefix && failedProviderId) {
          for (const [k, v] of Object.entries(next)) {
            if (k.startsWith(assistantPrefix) && v === failedProviderId) {
              delete next[k];
              changed = true;
            }
          }
        }
        if (changed) {
          writeStoredModelOverrides(next);
          return next;
        }
        return prev;
      });
      void assistantsQuery.refetch();
      void catalogQuery.refetch();
      void conversationsQuery.refetch();
      void turnsQuery.refetch();
      restoreQuestion();
      toast.warning(
        "Mô hình AI bạn chọn vừa ngừng hiển thị. Hệ thống đã chuyển về mô hình mặc định, hãy gửi lại câu hỏi.",
      );
      return;
    }
    if (error.code === "conversation_sequence_conflict") {
      restoreQuestion();
      void conversationsQuery.refetch();
      void turnsQuery.refetch();
      toast.error(
        "Hội thoại vừa thay đổi ở nơi khác. Danh sách đã được tải lại; hãy gửi lại câu hỏi.",
      );
      return;
    }
    if (error.code === "conversation_busy") {
      restoreQuestion();
      toast.warning(
        "Hội thoại đang xử lý một lượt khác. Chờ lượt đó xong rồi gửi lại.",
      );
      return;
    }
    if (error.code === "idempotency_conflict") {
      restoreQuestion();
      toast.error("Yêu cầu bị trùng mã gửi. Hãy gửi lại câu hỏi.");
      return;
    }
    if (error.code === "request_aborted") {
      toast.info("Đã hủy lượt hỏi.");
      return;
    }
    if (error.status >= 500) {
      restoreQuestion();
    }
    const mapped = TURN_ERROR_TEXT[error.code];
    if (mapped) {
      void conversationsQuery.refetch();
      void turnsQuery.refetch();
      toast.error(`${mapped} Lượt hỏi đã được ghi nhận trong hội thoại.`);
      return;
    }
    toast.error(error.message || "Không gửi được câu hỏi.");
  };

  const handleDownloadExport = async (
    conversationId: string,
    turnId: string,
    format: ExportFormat,
    draft: DocumentDraft,
  ) => {
    if (!workspaceId || downloadingState !== null) return;
    setDownloadingState({ turnId, format });
    try {
      const filename = await downloadTurnExport(
        workspaceId,
        conversationId,
        turnId,
        format,
        draft.title,
      );
      toast.success(`Đã tải xuống ${filename}`);
    } catch (error) {
      if (error instanceof ApiProblemError) {
        toast.error(error.message);
      } else {
        toast.error(`Chưa xuất được tệp ${format.toUpperCase()}.`);
      }
    } finally {
      setDownloadingState(null);
    }
  };

  const handleSend = async (questionOverride?: string) => {
    const question = (questionOverride ?? input).trim();
    if (!question || isSending || !assistant) return;
    if (!assistant.is_active) {
      toast.error("Trợ lý đang tạm dừng nên không nhận câu hỏi mới.");
      return;
    }
    if (!workspaceId) return;

    setInput("");
    setPendingQuestion(question);
    setStreamStage(null);
    setStreamText("");
    const assistantId = assistant.id;
    const selectedModelForSend = selectedModelItem;

    abortControllerRef.current?.abort();
    const controller = new AbortController();
    abortControllerRef.current = controller;

    try {
      let conversation = activeConversation;
      if (!conversation) {
        conversation = await createMutation.mutateAsync({
          assistantId,
          title: question.slice(0, 160),
        });
        if (selectedModelForSend) {
          const newConversationKey = `${workspaceId}:${assistantId}:${conversation.id}`;
          setModelOverrides((prev) => {
            const next = {
              ...prev,
              [newConversationKey]: selectedModelForSend.id,
            };
            writeStoredModelOverrides(next);
            return next;
          });
        }
        setSelectedConversationId(conversation.id);
        setIsDraftMode(false);
      }

      const expectedTurnNo =
        localTurn && localTurn.conversationId === conversation.id
          ? localTurn.turnNo
          : conversation.last_turn_no;

      const conversationId = conversation.id;
      const turn = await sendMutation.mutateAsync({
        conversationId,
        question,
        expectedTurnNo,
        model: selectedModelForSend
          ? modelNameLabel(selectedModelForSend)
          : undefined,
        providerId: selectedModelForSend?.id,
        signal: controller.signal,
        onStage: (stage) => {
          setStreamStage(stage);
        },
        onDelta: (delta) => {
          setStreamText((prev) => prev + delta);
        },
        onReset: (stage) => {
          setStreamStage(stage);
          setStreamText("");
        },
      });

      appendTurnToCache(conversationId, turn);
      setLocalTurn({ conversationId, turnNo: turn.turn_no });

      if (enabledExportFormats.length > 0) {
        const draft = extractTurnDocumentDraft(turn.rewrite_trace);
        if (draft) {
          setPreviewState({ turnId: turn.id, conversationId, draft });
        }
      }

      if (turn.status === "failed") {
        toast.error(
          TURN_ERROR_TEXT[turn.error_code ?? ""] ?? "Lượt hỏi thất bại.",
        );
      } else if (turn.status === "uncertain") {
        toast.warning("Lượt hỏi bị gián đoạn trước khi hoàn tất.");
      }
    } catch (error) {
      handleSendError(error, question, selectedModelForSend?.id);
    } finally {
      if (abortControllerRef.current === controller) {
        abortControllerRef.current = null;
      }
      setPendingQuestion(null);
      setStreamStage(null);
      setStreamText("");
    }
  };

  const assistantSuggestedPrompts = useMemo(() => {
    const prompts =
      assistant?.rag_policy?.suggested_prompts ??
      assistant?.suggested_prompts ??
      [];
    return prompts.map((p) => p.trim()).filter(Boolean);
  }, [assistant]);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height =
      input.length === 0 ? "auto" : `${Math.min(el.scrollHeight, 160)}px`;
  }, [input]);

  if (!workspaceId) {
    return (
      <div className="flex h-full min-h-0 items-center justify-center bg-background px-4">
        <EmptyState
          icon={MessageCircle}
          title="Chưa chọn đơn vị"
          description="Chọn đơn vị ở thanh bên để sử dụng trợ lý."
        />
      </div>
    );
  }

  if (assistantsQuery.isLoading) {
    return (
      <div className="flex h-full min-h-0 flex-col gap-3 bg-background p-4">
        <Skeleton className="h-14 w-full" />
        <div className="mx-auto w-full max-w-3xl space-y-3 pt-6">
          <Skeleton className="ml-auto h-12 w-2/3" />
          <Skeleton className="h-36 w-full" />
          <Skeleton className="ml-auto h-12 w-1/2" />
        </div>
      </div>
    );
  }

  if (assistantsQuery.isError) {
    return (
      <div className="flex h-full min-h-0 items-center justify-center bg-background px-4">
        <EmptyState
          icon={Bot}
          title="Không tải được danh sách trợ lý"
          description={
            assistantsQuery.error instanceof Error
              ? assistantsQuery.error.message
              : "Lỗi không xác định."
          }
          action={{
            label: "Thử lại",
            onClick: () => void assistantsQuery.refetch(),
          }}
        />
      </div>
    );
  }

  if (!assistant) {
    return (
      <div className="flex h-full min-h-0 items-center justify-center bg-background px-4">
        <EmptyState
          icon={Bot}
          title="Chưa có trợ lý"
          description="Tạo trợ lý trong mục Trợ lý và gắn kho tri thức trước khi bắt đầu hội thoại."
          action={{
            label: "Mở danh sách trợ lý",
            onClick: () => void navigate({ to: "/assistants" }),
          }}
        />
      </div>
    );
  }

  const renderHistoryList = (onPicked?: () => void) => (
    <div className="flex h-full min-h-0 flex-col">
      <div
        className={cn(
          "flex shrink-0 items-center justify-between gap-2 px-3 py-2.5 border-b border-border/50",
          onPicked && "pr-12",
        )}
      >
        <span className="text-xs font-medium text-muted-foreground">
          Lịch sử hội thoại
        </span>
        <Button
          variant="outline"
          size="sm"
          className="h-7 gap-1 px-2 text-xs font-medium"
          onClick={() => {
            handleNewConversation();
            onPicked?.();
          }}
          disabled={isSending}
        >
          <Plus className="size-3.5" />
          <span>Mới</span>
        </Button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto p-2 space-y-0.5">
        {conversationsQuery.isLoading ? (
          <div className="space-y-1.5 p-1">
            <Skeleton className="h-8 w-full rounded-md" />
            <Skeleton className="h-8 w-full rounded-md" />
            <Skeleton className="h-8 w-3/4 rounded-md" />
          </div>
        ) : conversations.length === 0 ? (
          <p className="px-2.5 py-6 text-center text-xs text-muted-foreground">
            Chưa có hội thoại nào với trợ lý này.
          </p>
        ) : (
          conversations.map((conversation) => {
            const isSelected =
              !isDraftMode && activeConversation?.id === conversation.id;
            return (
              <button
                key={conversation.id}
                type="button"
                disabled={isSending}
                onClick={() => {
                  handleConversationChange(conversation.id);
                  onPicked?.();
                }}
                title={conversation.title}
                className={cn(
                  "flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition-colors cursor-pointer",
                  isSelected
                    ? "bg-primary/10 font-medium text-primary"
                    : "text-foreground/85 hover:bg-muted/70 hover:text-foreground",
                  isSending && "opacity-60 cursor-not-allowed",
                )}
              >
                <span className="min-w-0 flex-1 truncate">
                  {conversation.title}
                </span>
                <span className="shrink-0 text-[11px] tabular-nums text-muted-foreground">
                  {formatRelativeDay(
                    conversation.updated_at || conversation.created_at,
                  )}
                </span>
              </button>
            );
          })
        )}
      </div>
    </div>
  );

  return (
    <div className="flex h-full min-h-0 overflow-hidden bg-background">
      {isHistoryOpen ? (
        <aside
          aria-label="Lịch sử hội thoại"
          className="hidden lg:flex w-64 shrink-0 flex-col border-r border-border/60 bg-muted/20"
        >
          {renderHistoryList()}
        </aside>
      ) : null}

      <Sheet open={mobileHistoryOpen} onOpenChange={setMobileHistoryOpen}>
        <SheetContent side="left" className="w-72 p-0">
          <SheetHeader className="sr-only">
            <SheetTitle>Lịch sử hội thoại</SheetTitle>
            <SheetDescription>
              Chọn hội thoại cũ hoặc bắt đầu hội thoại mới.
            </SheetDescription>
          </SheetHeader>
          {renderHistoryList(() => setMobileHistoryOpen(false))}
        </SheetContent>
      </Sheet>

      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <header className="flex h-12 shrink-0 items-center justify-between gap-2 border-b border-border/60 bg-background/85 px-3 sm:px-4 backdrop-blur-md">
          <div className="flex min-w-0 items-center gap-2">
            <Button
              variant="ghost"
              size="sm"
              className="hidden lg:inline-flex size-8 p-0 shrink-0 text-muted-foreground hover:text-foreground"
              onClick={() => setIsHistoryOpen((prev) => !prev)}
              title={
                isHistoryOpen
                  ? "Thu gọn lịch sử hội thoại"
                  : "Mở lịch sử hội thoại"
              }
            >
              {isHistoryOpen ? (
                <PanelLeftClose className="size-4" />
              ) : (
                <PanelLeft className="size-4" />
              )}
              <span className="sr-only">Đóng mở lịch sử hội thoại</span>
            </Button>

            <Button
              variant="ghost"
              size="sm"
              className="inline-flex lg:hidden size-8 p-0 shrink-0 text-muted-foreground hover:text-foreground"
              onClick={() => setMobileHistoryOpen(true)}
              title="Mở lịch sử hội thoại"
            >
              <PanelLeft className="size-4" />
              <span className="sr-only">Mở lịch sử hội thoại</span>
            </Button>

            <Select
              value={assistant.id}
              onValueChange={handleAssistantChange}
              disabled={isSending}
            >
              <SelectTrigger
                className="h-8 w-auto max-w-[260px] sm:max-w-[360px] min-w-0 gap-2 border-transparent bg-transparent px-2 text-sm font-semibold text-foreground shadow-none hover:bg-muted/60 focus:ring-0"
                aria-label="Chọn trợ lý"
              >
                <Bot className="size-4 shrink-0 text-primary" />
                <SelectValue placeholder="Chọn trợ lý" />
              </SelectTrigger>
              <SelectContent>
                {assistants.map((item) => (
                  <SelectItem key={item.id} value={item.id} className="text-sm">
                    {item.is_active ? item.name : `${item.name} (tạm dừng)`}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="flex shrink-0 items-center gap-1.5">
            {!isHistoryOpen ? (
              <Button
                variant="outline"
                size="sm"
                className="hidden lg:inline-flex h-8 gap-1.5 text-xs whitespace-nowrap"
                onClick={handleNewConversation}
                disabled={isSending}
              >
                <Plus className="size-3.5" />
                <span>Hội thoại mới</span>
              </Button>
            ) : null}

            <Button
              variant="outline"
              size="sm"
              className="inline-flex lg:hidden h-8 gap-1 px-2.5 text-xs whitespace-nowrap"
              onClick={handleNewConversation}
              disabled={isSending}
            >
              <Plus className="size-3.5" />
              <span>Mới</span>
            </Button>

            <Button
              variant="ghost"
              size="sm"
              className="size-8 p-0 shrink-0 text-muted-foreground hover:text-foreground"
              title="Tải lại hội thoại"
              onClick={handleRefresh}
              disabled={
                isSending ||
                conversationsQuery.isFetching ||
                turnsQuery.isFetching
              }
            >
              <RefreshCw
                className={cn(
                  "size-4",
                  (conversationsQuery.isFetching || turnsQuery.isFetching) &&
                    "animate-spin",
                )}
              />
              <span className="sr-only">Tải lại hội thoại</span>
            </Button>
          </div>
        </header>

        <div className="flex min-h-0 flex-1 overflow-hidden">
          <div
            className={cn(
              "flex min-h-0 flex-1 flex-col overflow-hidden",
              previewState &&
                enabledExportFormats.length > 0 &&
                "hidden lg:flex",
            )}
          >
            <div
              ref={scrollRef}
              className="relative min-h-0 flex-1 overflow-y-auto overflow-x-hidden px-3 sm:px-6 py-5 sm:py-8"
            >
              <div className="mx-auto w-full max-w-3xl space-y-6">
                {isInactive ? (
                  <Alert variant="warning">
                    <AlertTitle>Trợ lý đang tạm dừng</AlertTitle>
                    <AlertDescription>
                      Bật lại trợ lý trong trang Trợ lý trước khi tiếp tục hội
                      thoại.
                    </AlertDescription>
                  </Alert>
                ) : null}

                {!isInactive && isCollectionEmpty ? (
                  <Alert variant="warning">
                    <AlertTitle>
                      Kho tri thức chưa có tài liệu xuất bản
                    </AlertTitle>
                    <AlertDescription>
                      <span>
                        Trợ lý chỉ trả lời từ nội dung đã xuất bản. Câu hỏi tra
                        cứu sẽ lỗi cho tới khi kho có ít nhất một tài liệu được
                        xuất bản và lập chỉ mục.
                      </span>
                      <Button
                        asChild
                        variant="outline"
                        size="sm"
                        className="mt-2 h-7 gap-1.5 text-xs"
                      >
                        <Link
                          to="/knowledge"
                          search={{
                            collectionId: assistant.collection_id ?? undefined,
                          }}
                        >
                          <Database className="size-3.5" />
                          <span>Mở kho tri thức</span>
                        </Link>
                      </Button>
                    </AlertDescription>
                  </Alert>
                ) : null}

                {!isInactive && !isCollectionEmpty && isIndexWarning ? (
                  <Alert variant="info">
                    <AlertTitle>Chỉ mục chưa sẵn sàng</AlertTitle>
                    <AlertDescription>
                      Kho có thể đang chờ nạp lại chỉ mục; câu trả lời có thể
                      thiếu nguồn cho tới khi quá trình này hoàn tất.
                    </AlertDescription>
                  </Alert>
                ) : null}

                {conversationsQuery.isError && conversations.length === 0 ? (
                  <Alert variant="destructive">
                    <AlertTitle>Không tải được danh sách hội thoại</AlertTitle>
                    <AlertDescription>
                      <span>
                        {conversationsQuery.error instanceof Error
                          ? conversationsQuery.error.message
                          : "Lỗi không xác định."}
                      </span>
                      <Button
                        variant="outline"
                        size="sm"
                        className="mt-2 h-7 text-xs"
                        onClick={() => void conversationsQuery.refetch()}
                      >
                        Thử lại
                      </Button>
                    </AlertDescription>
                  </Alert>
                ) : null}

                {turnsQuery.isLoading && !isDraftMode ? (
                  <div className="space-y-4 pt-2">
                    <Skeleton className="ml-auto h-11 w-2/3 rounded-2xl" />
                    <Skeleton className="h-28 w-full rounded-xl" />
                  </div>
                ) : turnsQuery.isError ? (
                  <Alert variant="destructive">
                    <AlertTitle>Không tải được lượt hỏi</AlertTitle>
                    <AlertDescription>
                      <span>
                        {turnsQuery.error instanceof Error
                          ? turnsQuery.error.message
                          : "Lỗi không xác định."}
                      </span>
                      <Button
                        variant="outline"
                        size="sm"
                        className="mt-2 h-7 text-xs"
                        onClick={() => void turnsQuery.refetch()}
                      >
                        Thử lại
                      </Button>
                    </AlertDescription>
                  </Alert>
                ) : turns.length === 0 && !pendingQuestion ? (
                  <WelcomePanel
                    assistant={assistant}
                    isCollectionEmpty={Boolean(isCollectionEmpty)}
                    isCollectionUnbound={isCollectionUnbound}
                    onPick={(question) => void handleSend(question)}
                  />
                ) : (
                  <>
                    {turns
                      .filter(
                        (turn) =>
                          !(pendingQuestion && turn.status === "running"),
                      )
                      .map((turn) => (
                        <TurnRow
                          key={turn.id}
                          turn={turn}
                          suggestedPrompts={assistantSuggestedPrompts}
                          onCopy={(text) => void handleCopy(text)}
                          onOpenEvidence={(evidenceId, idx) => {
                            const sources =
                              turn.result &&
                              turn.result.status !== "direct_reply"
                                ? turn.result.sources
                                : [];
                            setEvidenceState({
                              open: true,
                              sources,
                              selectedEvidenceId: evidenceId,
                              selectedIndex: idx,
                              turnNo: turn.turn_no,
                              question: turn.question,
                            });
                          }}
                          onPromptClick={(prompt) => void handleSend(prompt)}
                          enabledExportFormats={enabledExportFormats}
                          isActivePreview={previewState?.turnId === turn.id}
                          downloadingFormat={
                            downloadingState?.turnId === turn.id
                              ? downloadingState.format
                              : null
                          }
                          onOpenPreview={(draft) => {
                            setPreviewState({
                              turnId: turn.id,
                              conversationId: turn.conversation_id,
                              draft,
                            });
                          }}
                          onDownloadExport={(format, draft) => {
                            void handleDownloadExport(
                              turn.conversation_id,
                              turn.id,
                              format,
                              draft,
                            );
                          }}
                        />
                      ))}
                    {pendingQuestion ? (
                      <PendingRow
                        question={pendingQuestion}
                        stage={streamStage}
                        streamText={smoothStreamText}
                        onCancel={handleCancel}
                      />
                    ) : null}
                  </>
                )}
              </div>
            </div>

            <div className="shrink-0 bg-background px-3 sm:px-6 pb-3 sm:pb-4 pt-2">
              <div className="mx-auto w-full max-w-3xl">
                <div className="rounded-2xl border border-border/70 bg-card shadow-xs transition-colors focus-within:border-primary/60">
                  <Textarea
                    ref={textareaRef}
                    value={input}
                    onChange={(event) => setInput(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter" && !event.shiftKey) {
                        event.preventDefault();
                        void handleSend();
                      }
                    }}
                    placeholder={
                      isInactive
                        ? "Trợ lý đang tạm dừng nhận câu hỏi..."
                        : `Hỏi ${assistant.name}...`
                    }
                    rows={1}
                    maxLength={8000}
                    disabled={isComposerDisabled}
                    className="max-h-40 min-h-[44px] w-full resize-none border-0 bg-transparent px-4 pt-3 pb-1.5 text-sm leading-relaxed shadow-none placeholder:text-muted-foreground focus-visible:ring-0"
                  />
                  <div className="flex items-center justify-between gap-2 px-2.5 pb-2 pt-1">
                    <Select
                      value={modelSelectValue}
                      onValueChange={handleModelChange}
                      disabled={isSending || catalogQuery.isLoading}
                    >
                      <SelectTrigger
                        className="h-7 w-auto max-w-[230px] sm:max-w-[280px] min-w-0 gap-1.5 border-transparent bg-transparent px-2 text-xs text-muted-foreground shadow-none hover:bg-muted/60 hover:text-foreground focus:ring-0"
                        aria-label="Chọn mô hình AI"
                        title={
                          selectedModelItem
                            ? `Đang dùng: ${modelWithProviderLabel(selectedModelItem)}`
                            : modelLabel
                        }
                      >
                        <Cpu className="size-3.5 shrink-0 text-muted-foreground" />
                        <SelectValue placeholder="Mặc định theo trợ lý">
                          {selectedModelItem
                            ? modelNameLabel(selectedModelItem)
                            : modelLabel}
                        </SelectValue>
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem
                          value={DEFAULT_MODEL_VALUE}
                          className="text-xs"
                        >
                          Mặc định theo trợ lý
                        </SelectItem>
                        {chatModels.map((item) => {
                          const name = modelNameLabel(item);
                          const provider = providerLabel(item).trim();
                          const showProvider =
                            Boolean(provider) &&
                            provider.toLowerCase() !== name.toLowerCase();
                          return (
                            <SelectItem
                              key={item.id}
                              value={item.id}
                              className="text-xs"
                            >
                              <div className="flex flex-col py-0.5">
                                <span className="font-medium leading-tight">
                                  {name}
                                </span>
                                {showProvider ? (
                                  <span className="text-xs text-muted-foreground leading-tight">
                                    {provider}
                                  </span>
                                ) : null}
                              </div>
                            </SelectItem>
                          );
                        })}
                      </SelectContent>
                    </Select>

                    <div className="flex items-center gap-2 shrink-0">
                      <span className="hidden sm:inline text-xs text-muted-foreground/70">
                        Enter để gửi
                      </span>
                      {isSending ? (
                        <Button
                          type="button"
                          size="sm"
                          variant="destructive"
                          onClick={handleCancel}
                          className="h-8 gap-1.5 rounded-xl px-3 text-xs font-medium"
                        >
                          <Square className="size-3 fill-current" />
                          <span>Dừng</span>
                        </Button>
                      ) : (
                        <Button
                          size="sm"
                          onClick={() => void handleSend()}
                          disabled={isComposerDisabled || !input.trim()}
                          className="h-8 gap-1.5 rounded-xl px-3.5 text-xs font-medium"
                        >
                          <ArrowUp className="size-3.5" />
                          <span>Gửi</span>
                        </Button>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>

          {previewState && enabledExportFormats.length > 0 ? (
            <DocumentPreviewPane
              draft={previewState.draft}
              enabledFormats={enabledExportFormats}
              downloadingFormat={
                downloadingState?.turnId === previewState.turnId
                  ? downloadingState.format
                  : null
              }
              isExpanded={isPreviewExpanded}
              onToggleExpand={() => setIsPreviewExpanded((prev) => !prev)}
              onDownload={(format) => {
                void handleDownloadExport(
                  previewState.conversationId,
                  previewState.turnId,
                  format,
                  previewState.draft,
                );
              }}
              onClose={() => {
                setPreviewState(null);
                setIsPreviewExpanded(false);
              }}
            />
          ) : null}
        </div>
      </div>

      <EvidenceDrawer
        open={evidenceState.open}
        onOpenChange={(open) => setEvidenceState((prev) => ({ ...prev, open }))}
        sources={evidenceState.sources}
        selectedEvidenceId={evidenceState.selectedEvidenceId}
        selectedIndex={evidenceState.selectedIndex}
        turnNo={evidenceState.turnNo}
        question={evidenceState.question}
      />
    </div>
  );
}
