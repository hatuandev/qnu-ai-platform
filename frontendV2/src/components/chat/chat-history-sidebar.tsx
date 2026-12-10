import { Loader2, Plus, Search, Trash2, X } from "lucide-react";
import { useMemo, useState } from "react";
import type { Conversation } from "@/api/conversations";
import { groupConversationsByDate } from "@/components/chat/internal-chat-helpers";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

interface ChatHistorySidebarProps {
  conversations: readonly Conversation[];
  activeConversationId: string | null;
  isDraftMode: boolean;
  isLoading: boolean;
  isSending: boolean;
  deletingConversationId?: string | null;
  onSelect: (conversationId: string) => void;
  onDelete: (conversation: Conversation) => void;
  onNew: () => void;
  compactHeaderRightPadding?: boolean;
}

export function ChatHistorySidebar({
  conversations,
  activeConversationId,
  isDraftMode,
  isLoading,
  isSending,
  deletingConversationId = null,
  onSelect,
  onDelete,
  onNew,
  compactHeaderRightPadding = false,
}: ChatHistorySidebarProps) {
  const [query, setQuery] = useState("");
  const normalizedQuery = query.trim().toLowerCase();

  const filteredConversations = useMemo(() => {
    if (!normalizedQuery) return conversations;
    return conversations.filter((conv) =>
      conv.title.toLowerCase().includes(normalizedQuery),
    );
  }, [conversations, normalizedQuery]);

  const groups = useMemo(
    () => groupConversationsByDate(filteredConversations),
    [filteredConversations],
  );

  const showSearch = conversations.length > 5;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div
        className={cn(
          "flex shrink-0 items-center justify-between gap-2 border-b border-border/50 px-3 py-2.5",
          compactHeaderRightPadding && "pr-12",
        )}
      >
        <span className="text-xs font-medium text-muted-foreground">
          Lịch sử hội thoại
        </span>
        <Button
          variant="outline"
          size="sm"
          className="h-7 gap-1 px-2 text-xs font-medium"
          onClick={onNew}
          disabled={isSending}
        >
          <Plus className="size-3.5" />
          <span>Mới</span>
        </Button>
      </div>

      {showSearch ? (
        <div className="shrink-0 px-2.5 pt-2.5 pb-1">
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Lọc hội thoại..."
              aria-label="Lọc lịch sử hội thoại"
              className="h-8 pl-8 pr-7 text-xs bg-background"
            />
            {query ? (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="absolute right-0.5 top-1/2 size-7 -translate-y-1/2 p-0 text-muted-foreground hover:text-foreground"
                onClick={() => setQuery("")}
                title="Xóa bộ lọc"
              >
                <X className="size-3" />
                <span className="sr-only">Xóa bộ lọc</span>
              </Button>
            ) : null}
          </div>
        </div>
      ) : null}

      <div className="min-h-0 flex-1 overflow-y-auto px-2 py-2 space-y-3">
        {isLoading ? (
          <div className="space-y-1.5 p-1">
            <Skeleton className="h-8 w-full rounded-md" />
            <Skeleton className="h-8 w-full rounded-md" />
            <Skeleton className="h-8 w-3/4 rounded-md" />
          </div>
        ) : conversations.length === 0 ? (
          <p className="px-2.5 py-6 text-center text-xs text-muted-foreground">
            Chưa có hội thoại nào với trợ lý này.
          </p>
        ) : groups.length === 0 ? (
          <p className="px-2.5 py-6 text-center text-xs text-muted-foreground">
            Không có hội thoại phù hợp.
          </p>
        ) : (
          groups.map((group) => (
            <div key={group.key} className="space-y-0.5">
              <p className="px-2.5 pb-1 text-xs font-medium text-muted-foreground/80">
                {group.label}
              </p>
              {group.items.map((conversation) => {
                const isSelected =
                  !isDraftMode && activeConversationId === conversation.id;
                const isDeleting = deletingConversationId === conversation.id;
                return (
                  <div
                    key={conversation.id}
                    className={cn(
                      "group flex items-center gap-0.5 rounded-md transition-colors",
                      isSelected
                        ? "bg-primary/10 text-primary"
                        : "text-foreground/85 hover:bg-muted/70 hover:text-foreground",
                    )}
                  >
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      disabled={isSending || isDeleting}
                      onClick={() => onSelect(conversation.id)}
                      title={conversation.title}
                      className={cn(
                        "h-8 min-w-0 flex-1 justify-start rounded-md px-2.5 text-left text-xs font-normal hover:bg-transparent",
                        isSelected
                          ? "font-medium text-primary hover:text-primary"
                          : "text-inherit hover:text-foreground",
                      )}
                    >
                      <span className="min-w-0 flex-1 truncate">
                        {conversation.title}
                      </span>
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      disabled={isSending || isDeleting}
                      onClick={(event) => {
                        event.stopPropagation();
                        onDelete(conversation);
                      }}
                      title="Xóa hội thoại"
                      aria-label={`Xóa hội thoại ${conversation.title}`}
                      className={cn(
                        "size-7 shrink-0 p-0 text-muted-foreground hover:bg-destructive/10 hover:text-destructive transition-opacity",
                        isDeleting || isSelected
                          ? "opacity-100"
                          : "opacity-100 sm:opacity-0 sm:group-hover:opacity-100 sm:group-focus-within:opacity-100",
                      )}
                    >
                      {isDeleting ? (
                        <Loader2 className="size-3.5 animate-spin" />
                      ) : (
                        <Trash2 className="size-3.5" />
                      )}
                    </Button>
                  </div>
                );
              })}
            </div>
          ))
        )}
      </div>
    </div>
  );
}
