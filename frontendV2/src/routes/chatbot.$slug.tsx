import { createFileRoute } from "@tanstack/react-router";
import {
  ArrowUp,
  Bot,
  Cpu,
  GraduationCap,
  Menu,
  MessageSquare,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Sparkles,
  Square,
  SquarePen,
  Sun,
  Trash2,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { ApiProblemError } from "@/api/client";
import type { ExportFormat } from "@/api/conversations";
import {
  downloadPublicDraft,
  type PublicChatSession,
  type PublicDocumentDraft,
  type PublicTurnResponse,
  streamPublicTurn,
  useCreatePublicChatSessionMutation,
  usePublicChatbotInfoQuery,
  usePublicChatbotListQuery,
} from "@/api/publications";
import { DocumentPreviewPane } from "@/components/assistants/document-preview-pane";
import {
  COMPOSER_MAX_HEIGHT_PX,
  getSuggestedPrompts,
  isRetryable,
  loadStoredThreads,
  MAX_STORED_THREADS,
  newMessageId,
  type PublicMessage,
  type StoredThread,
  saveStoredThreads,
  turnErrorMessage,
} from "@/components/chat/public-chat-helpers";
import {
  MessageBubble,
  SendingProgress,
  SuggestedPromptChips,
} from "@/components/chat/public-chat-messages";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { useSmoothStreamText } from "@/hooks/use-smooth-stream";
import { useUiStore } from "@/lib/ui-store";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/chatbot/$slug")({
  validateSearch: (
    search: Record<string, unknown>,
  ): { embed?: boolean; q?: string } => {
    // The router JSON-parses search values, so "?embed=1" arrives as number 1.
    const value = search.embed;
    const question = typeof search.q === "string" ? search.q.trim() : "";
    return {
      embed:
        value === true || value === 1 || value === "1" || value === "true"
          ? true
          : undefined,
      q: question ? question.slice(0, 1000) : undefined,
    };
  },
  component: PublicChatbotPage,
});

function PublicChatbotPage() {
  const { slug } = Route.useParams();
  const { embed = false, q } = Route.useSearch();
  const navigate = Route.useNavigate();
  const infoQuery = usePublicChatbotInfoQuery(slug);
  const publicListQuery = usePublicChatbotListQuery();
  const createSessionMutation = useCreatePublicChatSessionMutation(slug);

  const [messages, setMessages] = useState<PublicMessage[]>([]);
  const [threads, setThreads] = useState<StoredThread[]>(() =>
    loadStoredThreads(slug),
  );
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);
  const [session, setSession] = useState<PublicChatSession | null>(null);
  const [turnsRemaining, setTurnsRemaining] = useState<number | null>(null);
  const [draft, setDraft] = useState("");
  const [honeypot, setHoneypot] = useState("");
  const [blockedReason, setBlockedReason] = useState<string | null>(null);
  const [isSending, setIsSending] = useState(false);
  const [streamStage, setStreamStage] = useState<string | null>(null);
  const [streamedText, setStreamedText] = useState("");
  const { theme, setTheme } = useUiStore();
  // Synchronous lock: isSending state updates a render late, so two rapid sends
  // (double-click, Enter, prefill + click) could both pass canAsk before re-render.
  const isSendingRef = useRef(false);
  const abortControllerRef = useRef<AbortController | null>(null);
  const streamedTextRef = useRef("");
  const hasSentInitialQuestion = useRef(false);
  const sessionInitPromiseRef = useRef<Promise<PublicChatSession> | null>(null);
  const sessionCreatedAtRef = useRef<number>(0);

  const info = infoQuery.data;

  // Reload stored threads and reset active session when switching assistants
  useEffect(() => {
    setThreads(loadStoredThreads(slug));
    setActiveThreadId(null);
    setMessages([]);
    setSession(null);
    setTurnsRemaining(null);
    setBlockedReason(null);
    setPreviewDraft(null);
    setIsPreviewExpanded(false);
    setDraft("");
    sessionInitPromiseRef.current = null;
    sessionCreatedAtRef.current = 0;
  }, [slug]);

  // Persist active conversation messages to localStorage (guest browser-only)
  useEffect(() => {
    if (embed || messages.length === 0) return;
    const firstUserMsg = messages.find((m) => m.role === "user");
    const title = firstUserMsg
      ? firstUserMsg.text.trim().slice(0, 64)
      : "Hội thoại mới";
    const threadId = activeThreadId ?? newMessageId();
    if (!activeThreadId) {
      setActiveThreadId(threadId);
    }
    setThreads((prev) => {
      const existing = prev.find((t) => t.id === threadId);
      const updated: StoredThread = {
        id: threadId,
        title: existing?.title || title,
        updatedAt: Date.now(),
        messages,
      };
      const next = [updated, ...prev.filter((t) => t.id !== threadId)].slice(
        0,
        MAX_STORED_THREADS,
      );
      saveStoredThreads(slug, next);
      return next;
    });
  }, [messages, activeThreadId, slug, embed]);

  // Check whether embedding in an iframe is permitted by allowed_embed_origins
  const embedOriginViolation = useMemo(() => {
    if (typeof window === "undefined") return null;
    const isInIframe = window.self !== window.top;
    if (!isInIframe) return null;

    let parentOrigin: string | null = null;
    try {
      if (
        window.location.ancestorOrigins &&
        window.location.ancestorOrigins.length > 0
      ) {
        parentOrigin = window.location.ancestorOrigins[0].toLowerCase();
      } else if (document.referrer) {
        parentOrigin = new URL(document.referrer).origin.toLowerCase();
      }
    } catch {
      // parse error
    }

    const selfOrigin = window.location.origin.toLowerCase();
    const allowed = (info?.allowed_embed_origins || []).map((o) =>
      o.toLowerCase(),
    );

    if (parentOrigin) {
      if (parentOrigin === selfOrigin || allowed.includes(parentOrigin)) {
        return null;
      }
      return parentOrigin;
    }

    // Fail-closed when framed with stripped referrer (e.g. referrerpolicy="no-referrer").
    return "không xác định";
  }, [info?.allowed_embed_origins]);

  useEffect(() => {
    if (info?.display_name) {
      document.title = `${info.display_name} · Trợ lý công khai`;
    }
    return () => {
      document.title = "QNU AI Platform";
    };
  }, [info?.display_name]);

  const availableModels = useMemo(() => info?.models ?? [], [info?.models]);
  const assistantOptions = useMemo(() => {
    const listed = publicListQuery.data?.chatbots ?? [];
    if (listed.some((item) => item.slug === slug)) {
      return listed;
    }
    if (!info) return listed;
    return [
      {
        slug,
        display_name: info.display_name,
        welcome_message: info.welcome_message,
        available: info.available,
        unavailable_reason: info.unavailable_reason,
      },
      ...listed,
    ];
  }, [publicListQuery.data?.chatbots, slug, info]);
  const enabledExportFormats = useMemo<ExportFormat[]>(
    () => info?.export_formats ?? [],
    [info?.export_formats],
  );
  const hasKnowledge = info?.has_knowledge !== false;
  const [modelOverride, setModelOverride] = useState<{
    slug: string;
    name: string;
  } | null>(null);
  const requestedModel = availableModels.find(
    (item) =>
      modelOverride?.slug === slug && item.model_name === modelOverride.name,
  )?.model_name;
  const selectedModel = requestedModel ?? info?.default_model_name ?? "";
  const [previewDraft, setPreviewDraft] = useState<PublicDocumentDraft | null>(
    null,
  );
  const [isPreviewExpanded, setIsPreviewExpanded] = useState(false);
  const [downloadingState, setDownloadingState] = useState<{
    draftId: string;
    format: ExportFormat;
  } | null>(null);

  const hasTurnLimit =
    info?.max_turns_per_session !== null &&
    info?.max_turns_per_session !== undefined;
  const remaining = useMemo(
    () =>
      hasTurnLimit
        ? (turnsRemaining ?? info?.max_turns_per_session ?? null)
        : null,
    [hasTurnLimit, turnsRemaining, info?.max_turns_per_session],
  );

  const scrollAreaRef = useRef<HTMLDivElement | null>(null);
  const messagesEndRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const smoothStreamedText = useSmoothStreamText(streamedText, isSending);
  const isEmptyChat = messages.length === 0 && !isSending;

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    if (!draft) {
      el.style.height = "auto";
      el.style.overflowY = "hidden";
      return;
    }
    el.style.height = "auto";
    const nextHeight = Math.min(el.scrollHeight, COMPOSER_MAX_HEIGHT_PX);
    el.style.height = `${nextHeight}px`;
    el.style.overflowY =
      el.scrollHeight > COMPOSER_MAX_HEIGHT_PX ? "auto" : "hidden";
  }, [draft]);

  const lastAssistantMessage = useMemo(() => {
    if (messages.length === 0) return null;
    const last = messages[messages.length - 1];
    return last.role === "assistant" && last.tone !== "error" ? last : null;
  }, [messages]);

  const lastUserQuestion = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].role === "user") return messages[i].text;
    }
    return "";
  }, [messages]);

  const suggestedPrompts = useMemo(() => {
    if (!lastAssistantMessage) return [];
    return getSuggestedPrompts(
      lastUserQuestion,
      lastAssistantMessage.text,
      info?.starter_prompts ?? [],
      hasKnowledge,
    );
  }, [
    lastAssistantMessage,
    lastUserQuestion,
    info?.starter_prompts,
    hasKnowledge,
  ]);

  useEffect(() => {
    if (messages.length > 0 || isSending) {
      messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages.length, isSending]);

  useEffect(() => {
    if (!smoothStreamedText) return;
    const container = scrollAreaRef.current;
    if (!container) return;
    const distanceFromBottom =
      container.scrollHeight - container.scrollTop - container.clientHeight;
    if (distanceFromBottom < 140) {
      container.scrollTop = container.scrollHeight;
    }
  }, [smoothStreamedText]);

  const canAsk =
    Boolean(info?.available) &&
    !blockedReason &&
    !embedOriginViolation &&
    !isSending &&
    remaining !== 0;

  const createSessionAsyncRef = useRef(createSessionMutation.mutateAsync);
  useEffect(() => {
    createSessionAsyncRef.current = createSessionMutation.mutateAsync;
  });

  // Pre-warm public session as soon as the chatbot is available so the first
  // human turn does not immediately collide with the server's 800ms anti-bot gate.
  useEffect(() => {
    if (
      !info?.available ||
      session ||
      embedOriginViolation ||
      blockedReason ||
      sessionInitPromiseRef.current
    ) {
      return;
    }
    let cancelled = false;
    const promise = createSessionAsyncRef
      .current({})
      .then((created) => {
        if (!cancelled) {
          sessionCreatedAtRef.current = Date.now();
          setSession(created);
          setTurnsRemaining(created.turns_remaining);
        }
        return created;
      })
      .finally(() => {
        if (sessionInitPromiseRef.current === promise) {
          sessionInitPromiseRef.current = null;
        }
      });
    sessionInitPromiseRef.current = promise;
    void promise.catch(() => {
      // Errors on background pre-warm are handled cleanly on the actual send turn.
    });
    return () => {
      cancelled = true;
    };
  }, [info?.available, session, embedOriginViolation, blockedReason]);

  const handleResetSession = () => {
    abortControllerRef.current?.abort();
    abortControllerRef.current = null;
    setMessages([]);
    setActiveThreadId(null);
    setSession(null);
    setPreviewDraft(null);
    setIsPreviewExpanded(false);
    sessionInitPromiseRef.current = null;
    sessionCreatedAtRef.current = 0;
    setTurnsRemaining(null);
    setBlockedReason(null);
    setDraft("");
    setMobileSidebarOpen(false);
    void infoQuery.refetch();
    window.requestAnimationFrame(() => textareaRef.current?.focus());
  };

  const handleStopStreaming = () => {
    abortControllerRef.current?.abort();
  };

  const handleDownloadDraft = async (
    format: ExportFormat,
    docDraft: PublicDocumentDraft,
  ) => {
    if (!session?.session_id) {
      toast.error(
        "Phiên trò chuyện đã hết hạn. Vui lòng tạo phiên mới để tải tệp.",
      );
      return;
    }
    if (downloadingState !== null) return;
    setDownloadingState({ draftId: docDraft.draft_id, format });
    try {
      const filename = await downloadPublicDraft(
        slug,
        session.session_id,
        docDraft.draft_id,
        format,
        docDraft.title,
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

  const handleSelectThread = (thread: StoredThread) => {
    if (isSending) return;
    setActiveThreadId(thread.id);
    setMessages(thread.messages);
    setMobileSidebarOpen(false);
  };

  const handleDeleteThread = (threadId: string) => {
    setThreads((prev) => {
      const next = prev.filter((t) => t.id !== threadId);
      saveStoredThreads(slug, next);
      return next;
    });
    if (activeThreadId === threadId) {
      setActiveThreadId(null);
      setMessages([]);
    }
  };

  const handleSend = async (raw: string) => {
    const question = raw.trim();
    if (!question || !canAsk || isSendingRef.current) return;
    isSendingRef.current = true;
    setDraft("");
    setStreamStage(null);
    setStreamedText("");
    streamedTextRef.current = "";
    const controller = new AbortController();
    abortControllerRef.current = controller;
    setMessages((prev) => [
      ...prev,
      { id: newMessageId(), role: "user", text: question },
    ]);
    setIsSending(true);
    try {
      let activeSession = session;
      if (!activeSession) {
        if (sessionInitPromiseRef.current) {
          try {
            activeSession = await sessionInitPromiseRef.current;
          } catch {
            activeSession = null;
          }
        }
        if (!activeSession) {
          activeSession = await createSessionMutation.mutateAsync({
            website: honeypot || undefined,
          });
          sessionCreatedAtRef.current = Date.now();
          setSession(activeSession);
          setTurnsRemaining(activeSession.turns_remaining);
        }
      }
      // On LAN/fast networks, a freshly created session may be <850ms old;
      // pause briefly before the very first turn so the server's anti-bot gate passes.
      if (sessionCreatedAtRef.current > 0 && messages.length === 0) {
        const elapsed = Date.now() - sessionCreatedAtRef.current;
        if (elapsed < 850) {
          await new Promise((resolve) => setTimeout(resolve, 850 - elapsed));
        }
      }
      const streamOptions = {
        signal: controller.signal,
        onStage: (nextStage: string) => setStreamStage(nextStage),
        onDelta: (piece: string) => {
          streamedTextRef.current += piece;
          setStreamedText(streamedTextRef.current);
        },
        onReset: (nextStage: string) => {
          setStreamStage(nextStage);
          streamedTextRef.current = "";
          setStreamedText("");
        },
      };
      const turnPayload = {
        session_id: activeSession.session_id,
        question,
        website: honeypot || undefined,
        model_name: requestedModel,
      };
      let reply: PublicTurnResponse;
      try {
        reply = await streamPublicTurn(slug, turnPayload, streamOptions);
      } catch (firstErr: unknown) {
        if (
          firstErr instanceof ApiProblemError &&
          firstErr.code === "public_chat_too_fast"
        ) {
          setStreamStage(null);
          streamedTextRef.current = "";
          setStreamedText("");
          await new Promise((resolve) => setTimeout(resolve, 900));
          reply = await streamPublicTurn(slug, turnPayload, streamOptions);
        } else {
          throw firstErr;
        }
      }
      setTurnsRemaining(reply.turns_remaining);
      const replyDraft = reply.document_draft ?? null;
      if (replyDraft && enabledExportFormats.length > 0) {
        setPreviewDraft(replyDraft);
      }
      setMessages((prev) => [
        ...prev,
        {
          id: newMessageId(),
          role: "assistant",
          text: reply.answer ?? reply.message ?? "Trợ lý chưa có câu trả lời.",
          citations: reply.citations,
          tone:
            reply.status === "insufficient_evidence"
              ? "insufficient"
              : "normal",
          documentDraft: replyDraft,
        },
      ]);
    } catch (err: unknown) {
      if (controller.signal.aborted) {
        const partial = streamedTextRef.current.trim();
        if (partial) {
          setMessages((prev) => [
            ...prev,
            {
              id: newMessageId(),
              role: "assistant",
              text: partial,
              tone: "normal",
            },
          ]);
        }
        return;
      }
      if (
        err instanceof ApiProblemError &&
        err.code === "public_chat_session_expired"
      ) {
        setSession(null);
        setTurnsRemaining(null);
      }
      if (
        err instanceof ApiProblemError &&
        err.code === "public_chat_model_unavailable"
      ) {
        setModelOverride(null);
        void infoQuery.refetch();
      }
      if (
        err instanceof ApiProblemError &&
        (err.code === "public_chat_budget_exhausted" ||
          err.code === "public_chatbot_unavailable")
      ) {
        setBlockedReason(turnErrorMessage(err));
        void infoQuery.refetch();
      }
      if (isRetryable(err)) {
        // Put the question back so the visitor can resend with one click.
        setDraft(question);
      }
      setMessages((prev) => [
        ...prev,
        {
          id: newMessageId(),
          role: "assistant",
          tone: "error",
          text: turnErrorMessage(err),
        },
      ]);
    } finally {
      abortControllerRef.current = null;
      isSendingRef.current = false;
      setIsSending(false);
      setStreamStage(null);
      streamedTextRef.current = "";
      setStreamedText("");
    }
  };

  // Keep the prefill effect independent of handleSend's per-render identity.
  const sendMessageRef = useRef(handleSend);
  useEffect(() => {
    sendMessageRef.current = handleSend;
  });

  useEffect(() => {
    if (!q || hasSentInitialQuestion.current || !info?.available) return;
    hasSentInitialQuestion.current = true;
    void sendMessageRef.current(q);
    // Drop the question from the URL so reloading the page starts clean.
    void navigate({
      to: "/chatbot/$slug",
      params: { slug },
      search: { embed },
      replace: true,
    });
  }, [q, info?.available, navigate, slug, embed]);

  if (infoQuery.isLoading) {
    return (
      <div
        className={
          embed
            ? "mx-auto flex h-dvh w-full max-w-3xl flex-col gap-3 p-3"
            : "mx-auto flex min-h-dvh w-full max-w-3xl flex-col gap-4 p-4 sm:p-6"
        }
      >
        <Skeleton className="h-14 w-full rounded-lg" />
        <Skeleton className="h-40 w-full rounded-lg" />
        <Skeleton className="h-24 w-full rounded-lg" />
      </div>
    );
  }

  if (infoQuery.isError || !info) {
    const isGone =
      infoQuery.error instanceof ApiProblemError &&
      infoQuery.error.kind === "not_found";
    return (
      <div className="mx-auto flex min-h-dvh w-full max-w-xl flex-col items-center justify-center gap-4 p-6">
        <div className="flex size-12 items-center justify-center rounded-xl bg-muted text-muted-foreground">
          <Bot className="size-6" />
        </div>
        <div className="space-y-1 text-center">
          <h1 className="text-lg font-semibold tracking-tight text-foreground">
            {isGone
              ? "Liên kết không còn hoạt động"
              : "Không tải được trợ lý công khai"}
          </h1>
          <p className="max-w-md text-sm leading-relaxed text-muted-foreground">
            {isGone
              ? "Trợ lý đã tắt chế độ công khai hoặc đường dẫn không đúng. Vui lòng liên hệ đơn vị đã chia sẻ liên kết này."
              : "Kết nối tới máy chủ không thành công. Vui lòng kiểm tra mạng và thử lại."}
          </p>
        </div>
        {!isGone ? (
          <Button
            variant="outline"
            size="sm"
            className="h-8 text-xs"
            onClick={() => void infoQuery.refetch()}
          >
            Thử lại
          </Button>
        ) : null}
      </div>
    );
  }

  const composerBlock = (
    <div className="mx-auto w-full max-w-3xl">
      <input
        type="text"
        name="website"
        value={honeypot}
        onChange={(event) => setHoneypot(event.target.value)}
        tabIndex={-1}
        autoComplete="off"
        aria-hidden="true"
        className="pointer-events-none absolute -left-[9999px] -top-[9999px] opacity-0"
      />
      <div className="flex items-end gap-2 rounded-[26px] border border-border/80 bg-card px-3.5 py-2 shadow-sm transition-all focus-within:border-primary/50 focus-within:shadow-md">
        <textarea
          ref={textareaRef}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              void handleSend(draft);
            }
          }}
          maxLength={1000}
          rows={1}
          placeholder={
            info.available
              ? "Hỏi bất kỳ điều gì..."
              : "Trợ lý đang tạm ngưng phục vụ."
          }
          className="min-h-[40px] max-h-[88px] flex-1 resize-none border-0 bg-transparent px-1.5 py-2 text-sm leading-6 text-foreground outline-none [scrollbar-width:none] [-ms-overflow-style:none] [&::-webkit-scrollbar]:hidden placeholder:text-muted-foreground disabled:cursor-not-allowed disabled:opacity-50"
          disabled={!canAsk}
          aria-label="Câu hỏi của bạn"
        />
        {isSending ? (
          <Button
            type="button"
            size="icon"
            variant="secondary"
            className="mb-0.5 size-9 shrink-0 rounded-full shadow-2xs cursor-pointer"
            onClick={handleStopStreaming}
            aria-label="Dừng trả lời"
            title="Dừng trả lời"
          >
            <Square className="size-3.5 fill-current" />
          </Button>
        ) : (
          <Button
            type="button"
            size="icon"
            className="mb-0.5 size-9 shrink-0 rounded-full shadow-2xs cursor-pointer"
            disabled={!canAsk || !draft.trim()}
            onClick={() => void handleSend(draft)}
            aria-label="Gửi câu hỏi"
            title="Gửi câu hỏi"
          >
            <ArrowUp className="size-4" />
          </Button>
        )}
      </div>
      {embed &&
      remaining !== null &&
      info.max_turns_per_session !== null &&
      info.available ? (
        <p className="mt-1.5 text-right text-xs text-muted-foreground">
          Còn {remaining}/{info.max_turns_per_session} lượt
        </p>
      ) : (
        <p className="mt-2 text-center text-xs text-muted-foreground/80">
          QNU AI Chat đang trong giai đoạn phát triển nên có thể có sai sót.
        </p>
      )}
    </div>
  );

  const handleSwitchAssistant = (nextSlug: string) => {
    if (!nextSlug || nextSlug === slug || isSending) return;
    setMobileSidebarOpen(false);
    void navigate({
      to: "/chatbot/$slug",
      params: { slug: nextSlug },
      search: { embed },
    });
  };

  const sidebarContent = (
    <div className="flex h-full flex-col bg-muted/30">
      {/* Sidebar Brand Header */}
      <div className="flex shrink-0 items-center justify-between gap-2 px-3 pb-2 pt-3">
        <div className="flex min-w-0 items-center gap-2.5">
          <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground shadow-2xs">
            <GraduationCap className="size-4" />
          </div>
          <div className="min-w-0">
            <p className="truncate text-sm font-semibold leading-tight text-foreground">
              QNU AI Chat
            </p>
            <p className="truncate text-xs text-muted-foreground">
              Đại học Quy Nhơn
            </p>
          </div>
        </div>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="hidden size-8 p-0 text-muted-foreground hover:text-foreground lg:inline-flex cursor-pointer"
          onClick={() => setSidebarOpen(false)}
          title="Thu gọn thanh bên"
          aria-label="Thu gọn thanh bên"
        >
          <PanelLeftClose className="size-4" />
        </Button>
      </div>

      {/* Assistant Switcher + New Chat */}
      <div className="space-y-1.5 px-2.5 pb-2 pt-1">
        <Select
          value={slug}
          onValueChange={handleSwitchAssistant}
          disabled={isSending}
        >
          <SelectTrigger
            className="h-9 w-full justify-between gap-2 rounded-lg border-border/70 bg-background px-2.5 text-xs font-medium text-foreground shadow-2xs hover:bg-muted/40"
            aria-label="Chọn trợ lý AI"
            title="Chuyển đổi trợ lý AI"
          >
            <span className="flex min-w-0 items-center gap-2">
              <Bot className="size-3.5 shrink-0 text-primary" />
              <SelectValue placeholder={info.display_name} />
            </span>
          </SelectTrigger>
          <SelectContent align="start" className="w-[236px]">
            {assistantOptions.map((item) => (
              <SelectItem key={item.slug} value={item.slug} className="text-xs">
                <span className="flex items-center gap-2">
                  <span
                    className={cn(
                      "size-1.5 shrink-0 rounded-full",
                      item.available
                        ? "bg-emerald-500"
                        : "bg-muted-foreground/45",
                    )}
                  />
                  <span className="truncate">{item.display_name}</span>
                </span>
              </SelectItem>
            ))}
          </SelectContent>
        </Select>

        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="h-9 w-full justify-start gap-2.5 rounded-lg px-2.5 text-sm font-medium text-foreground hover:bg-muted/80 cursor-pointer"
          disabled={isSending}
          onClick={handleResetSession}
        >
          <SquarePen className="size-4 text-muted-foreground" />
          <span>Hội thoại mới</span>
        </Button>
      </div>

      {/* Recent Threads */}
      <div className="flex-1 min-h-0 overflow-y-auto px-2.5 pb-3 pt-2">
        <p className="px-2.5 pb-1.5 text-xs font-medium text-muted-foreground">
          Gần đây
        </p>
        {threads.length === 0 ? (
          <p className="px-2.5 py-2 text-xs text-muted-foreground/75">
            Chưa có hội thoại nào.
          </p>
        ) : (
          <div className="space-y-0.5">
            {threads.map((thread) => {
              const isActive = thread.id === activeThreadId;
              return (
                <div
                  key={thread.id}
                  className={cn(
                    "group flex items-center gap-1 rounded-lg px-2.5 py-2 text-xs transition-colors",
                    isActive
                      ? "bg-muted font-medium text-foreground"
                      : "text-muted-foreground hover:bg-muted/60 hover:text-foreground",
                  )}
                >
                  <button
                    type="button"
                    disabled={isSending}
                    onClick={() => handleSelectThread(thread)}
                    className="flex min-w-0 flex-1 items-center gap-2 text-left cursor-pointer"
                    title={thread.title}
                  >
                    <MessageSquare className="size-3.5 shrink-0 opacity-70" />
                    <span className="truncate">{thread.title}</span>
                  </button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    disabled={isSending}
                    onClick={() => handleDeleteThread(thread.id)}
                    className="size-6 shrink-0 p-0 text-muted-foreground opacity-0 transition-opacity hover:text-destructive group-hover:opacity-100 focus-visible:opacity-100 cursor-pointer"
                    aria-label={`Xóa hội thoại ${thread.title}`}
                    title="Xóa hội thoại"
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Compact Status Footer */}
      <div className="shrink-0 border-t border-border/50 px-3.5 py-2.5">
        <p className="flex items-center gap-1.5 text-xs font-medium text-foreground">
          <span
            className={cn(
              "size-1.5 shrink-0 rounded-full",
              info.available ? "bg-emerald-500" : "bg-muted-foreground/50",
            )}
          />
          <span className="truncate">
            {info.available
              ? remaining !== null && info.max_turns_per_session !== null
                ? `Còn ${remaining}/${info.max_turns_per_session} lượt hỏi`
                : "Hỗ trợ trực tuyến"
              : "Đang tạm ngưng"}
          </span>
        </p>
        <p className="mt-0.5 truncate text-xs text-muted-foreground">
          Lưu hội thoại cục bộ trên thiết bị
        </p>
      </div>
    </div>
  );

  return (
    <div className="relative flex h-dvh w-full overflow-hidden bg-background text-foreground antialiased">
      {/* Desktop Sidebar (ẩn khi embed=1) */}
      {!embed && sidebarOpen ? (
        <aside className="hidden h-full w-64 shrink-0 border-r border-border/50 lg:block">
          {sidebarContent}
        </aside>
      ) : null}

      {/* Mobile Sidebar Drawer (ẩn khi embed=1) */}
      {!embed ? (
        <Sheet open={mobileSidebarOpen} onOpenChange={setMobileSidebarOpen}>
          <SheetContent
            side="left"
            className="w-64 p-0 sm:max-w-xs"
            aria-describedby={undefined}
          >
            <SheetTitle className="sr-only">{info.display_name}</SheetTitle>
            {sidebarContent}
          </SheetContent>
        </Sheet>
      ) : null}

      {/* Main Chat Area */}
      <div className="flex min-h-0 min-w-0 flex-1 flex-col bg-background">
        {/* Minimal ChatGPT Top Bar */}
        <header className="flex h-13 shrink-0 items-center justify-between gap-2 px-3 sm:px-4">
          <div className="flex min-w-0 items-center gap-1.5">
            {!embed ? (
              <>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="size-8 p-0 text-muted-foreground hover:text-foreground lg:hidden cursor-pointer"
                  onClick={() => setMobileSidebarOpen(true)}
                  aria-label="Mở danh sách hội thoại"
                >
                  <Menu className="size-4" />
                </Button>
                {!sidebarOpen ? (
                  <>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="hidden size-8 p-0 text-muted-foreground hover:text-foreground lg:inline-flex cursor-pointer"
                      onClick={() => setSidebarOpen(true)}
                      title="Mở thanh bên"
                      aria-label="Mở thanh bên"
                    >
                      <PanelLeftOpen className="size-4" />
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="hidden size-8 p-0 text-muted-foreground hover:text-foreground lg:inline-flex cursor-pointer"
                      disabled={isSending}
                      onClick={handleResetSession}
                      title="Hội thoại mới"
                      aria-label="Hội thoại mới"
                    >
                      <SquarePen className="size-4" />
                    </Button>
                  </>
                ) : null}
              </>
            ) : null}

            {availableModels.length > 0 ? (
              <Select
                value={selectedModel}
                onValueChange={(value) => {
                  setModelOverride(
                    value === info.default_model_name
                      ? null
                      : { slug, name: value },
                  );
                  const chosen = availableModels.find(
                    (item) => item.model_name === value,
                  );
                  if (chosen) {
                    toast.success(`Đã chuyển sang mô hình ${chosen.label}`);
                  }
                }}
                disabled={isSending || !info.available}
              >
                <SelectTrigger
                  className="h-9 w-auto max-w-[260px] gap-1.5 rounded-lg border-transparent bg-transparent px-2.5 text-sm font-semibold text-foreground shadow-none hover:bg-muted/70 focus:ring-0"
                  aria-label="Chọn mô hình AI"
                  title="Chọn mô hình AI trả lời"
                >
                  <Cpu className="size-3.5 shrink-0 text-primary" />
                  <SelectValue placeholder={info.display_name} />
                </SelectTrigger>
                <SelectContent align="start">
                  {availableModels.map((item) => (
                    <SelectItem
                      key={item.model_name}
                      value={item.model_name}
                      className="text-xs"
                    >
                      <span className="truncate">{item.label}</span>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            ) : (
              <h1 className="truncate px-1.5 text-sm font-semibold tracking-tight text-foreground">
                {info.display_name}
              </h1>
            )}
          </div>

          <div className="flex shrink-0 items-center gap-1">
            {messages.length > 0 && activeThreadId && !embed ? (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-8 gap-1.5 px-2.5 text-xs text-muted-foreground hover:text-destructive cursor-pointer"
                disabled={isSending}
                onClick={() => handleDeleteThread(activeThreadId)}
                title="Xóa hội thoại này"
              >
                <Trash2 className="size-3.5" />
                <span className="hidden sm:inline">Xóa</span>
              </Button>
            ) : null}
            {embed ? (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-8 gap-1.5 px-2.5 text-xs text-muted-foreground hover:text-foreground cursor-pointer"
                disabled={isSending}
                onClick={handleResetSession}
                title="Hội thoại mới"
              >
                <SquarePen className="size-3.5" />
                <span className="hidden sm:inline">Mới</span>
              </Button>
            ) : null}
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="size-8 p-0 text-muted-foreground hover:text-foreground cursor-pointer"
              onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
              title={theme === "dark" ? "Giao diện sáng" : "Giao diện tối"}
              aria-label={theme === "dark" ? "Giao diện sáng" : "Giao diện tối"}
            >
              {theme === "dark" ? (
                <Sun className="size-4" />
              ) : (
                <Moon className="size-4" />
              )}
            </Button>
          </div>
        </header>

        <div className="flex min-h-0 flex-1 overflow-hidden">
          <div
            className={cn(
              "flex min-h-0 flex-1 flex-col overflow-hidden",
              previewDraft &&
                enabledExportFormats.length > 0 &&
                "hidden lg:flex",
            )}
          >
            {isEmptyChat ? (
              /* Centered ChatGPT Empty State */
              <div className="flex min-h-0 flex-1 flex-col items-center justify-center overflow-y-auto px-4 pb-12 pt-4">
                <div className="w-full max-w-3xl space-y-6">
                  {!info.available ? (
                    <Alert variant="warning">
                      <AlertTitle>Trợ lý đang tạm ngưng phục vụ</AlertTitle>
                      <AlertDescription>
                        {info.unavailable_reason ??
                          "Đơn vị đang cập nhật nội dung. Vui lòng quay lại sau."}
                      </AlertDescription>
                    </Alert>
                  ) : null}

                  {embedOriginViolation ? (
                    <Alert variant="destructive">
                      <AlertTitle>Tên miền chưa được cấp phép nhúng</AlertTitle>
                      <AlertDescription>
                        Trang web hiện tại ({embedOriginViolation}) chưa được
                        cấu hình trong danh sách tên miền được phép nhúng của
                        trợ lý này. Vui lòng liên hệ quản trị viên để được cấp
                        phép.
                      </AlertDescription>
                    </Alert>
                  ) : null}

                  {blockedReason ? (
                    <Alert variant="destructive">
                      <AlertTitle>Trợ lý tạm ngưng nhận câu hỏi</AlertTitle>
                      <AlertDescription>{blockedReason}</AlertDescription>
                    </Alert>
                  ) : null}

                  <div className="space-y-2 text-center">
                    <div className="mx-auto flex size-11 items-center justify-center rounded-2xl bg-primary/10 text-primary">
                      <Bot className="size-6" />
                    </div>
                    <h2 className="text-2xl font-semibold tracking-tight text-foreground sm:text-3xl">
                      {info.display_name}
                    </h2>
                    <p className="mx-auto max-w-xl text-sm leading-relaxed text-muted-foreground">
                      {info.welcome_message ||
                        "Tôi có thể giúp gì cho bạn hôm nay?"}
                    </p>
                  </div>

                  {composerBlock}

                  {info.available && info.starter_prompts.length > 0 ? (
                    <div className="flex flex-wrap items-center justify-center gap-2 pt-1">
                      {info.starter_prompts.map((prompt) => (
                        <button
                          key={prompt}
                          type="button"
                          disabled={!canAsk}
                          onClick={() => void handleSend(prompt)}
                          className="inline-flex max-w-full items-center gap-1.5 rounded-full border border-border/70 bg-card px-3.5 py-2 text-left text-xs text-foreground transition-colors hover:border-primary/40 hover:bg-muted/50 disabled:cursor-not-allowed disabled:opacity-50 cursor-pointer"
                        >
                          <Sparkles className="size-3.5 shrink-0 text-primary" />
                          <span className="truncate">{prompt}</span>
                        </button>
                      ))}
                    </div>
                  ) : null}
                </div>
              </div>
            ) : (
              <>
                {/* Scrollable Message Viewport */}
                <div
                  ref={scrollAreaRef}
                  className="relative min-h-0 flex-1 overflow-y-auto px-4 py-6"
                  role="log"
                  aria-live="polite"
                  aria-label="Hội thoại"
                >
                  <div className="mx-auto w-full max-w-3xl space-y-6">
                    {!info.available ? (
                      <Alert variant="warning">
                        <AlertTitle>Trợ lý đang tạm ngưng phục vụ</AlertTitle>
                        <AlertDescription>
                          {info.unavailable_reason ??
                            "Đơn vị đang cập nhật nội dung. Vui lòng quay lại sau."}
                        </AlertDescription>
                      </Alert>
                    ) : null}

                    {embedOriginViolation ? (
                      <Alert variant="destructive">
                        <AlertTitle>
                          Tên miền chưa được cấp phép nhúng
                        </AlertTitle>
                        <AlertDescription>
                          Trang web hiện tại ({embedOriginViolation}) chưa được
                          cấu hình trong danh sách tên miền được phép nhúng của
                          trợ lý này. Vui lòng liên hệ quản trị viên để được cấp
                          phép.
                        </AlertDescription>
                      </Alert>
                    ) : null}

                    {blockedReason ? (
                      <Alert variant="destructive">
                        <AlertTitle>Trợ lý tạm ngưng nhận câu hỏi</AlertTitle>
                        <AlertDescription>{blockedReason}</AlertDescription>
                      </Alert>
                    ) : null}

                    {messages.map((message) => (
                      <MessageBubble
                        key={message.id}
                        message={message}
                        enabledExportFormats={enabledExportFormats}
                        isActivePreview={Boolean(
                          message.documentDraft &&
                            previewDraft?.draft_id ===
                              message.documentDraft.draft_id,
                        )}
                        downloadingFormat={
                          message.documentDraft &&
                          downloadingState?.draftId ===
                            message.documentDraft.draft_id
                            ? downloadingState.format
                            : null
                        }
                        onOpenPreview={(docDraft) => setPreviewDraft(docDraft)}
                        onDownloadExport={(fmt, docDraft) =>
                          void handleDownloadDraft(fmt, docDraft)
                        }
                      />
                    ))}

                    {isSending ? (
                      <SendingProgress
                        stage={streamStage}
                        streamedText={smoothStreamedText}
                      />
                    ) : null}
                    {!isSending && lastAssistantMessage ? (
                      <SuggestedPromptChips
                        prompts={suggestedPrompts}
                        onSelect={(prompt) => void handleSend(prompt)}
                        disabled={!canAsk}
                      />
                    ) : null}
                    <div ref={messagesEndRef} />
                  </div>
                </div>

                {/* Floating-style Bottom Composer */}
                <div className="shrink-0 bg-background px-4 pb-3 pt-2">
                  {composerBlock}
                </div>
              </>
            )}
          </div>

          {previewDraft && enabledExportFormats.length > 0 ? (
            <DocumentPreviewPane
              draft={previewDraft}
              enabledFormats={enabledExportFormats}
              downloadingFormat={
                downloadingState?.draftId === previewDraft.draft_id
                  ? downloadingState.format
                  : null
              }
              isExpanded={isPreviewExpanded}
              onToggleExpand={() => setIsPreviewExpanded((prev) => !prev)}
              onDownload={(fmt) => void handleDownloadDraft(fmt, previewDraft)}
              onClose={() => {
                setPreviewDraft(null);
                setIsPreviewExpanded(false);
              }}
            />
          ) : null}
        </div>
      </div>
    </div>
  );
}
