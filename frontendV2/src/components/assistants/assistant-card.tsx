import { Link } from "@tanstack/react-router";
import {
  Bot,
  Database,
  Globe,
  MessageSquare,
  MoreHorizontal,
  Pause,
  Pencil,
  Play,
  Trash2,
} from "lucide-react";
import {
  type AssistantResponse,
  useAssistantReadinessQuery,
} from "@/api/assistants";
import type { CatalogItem } from "@/api/modelops";
import { useAssistantPublicationQuery } from "@/api/publications";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { READINESS_MAP, UNBOUND_LABEL } from "./readiness";

const dateFormatter = new Intl.DateTimeFormat("vi-VN", {
  day: "2-digit",
  month: "2-digit",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

export function AssistantCard({
  workspaceId,
  assistant,
  collectionName,
  model: _model,
  onEdit,
  onToggleActive,
  onDelete,
  isToggling,
}: {
  workspaceId: string;
  assistant: AssistantResponse;
  collectionName: string;
  model?: CatalogItem | null;
  onEdit: (assistant: AssistantResponse) => void;
  onToggleActive: (assistant: AssistantResponse) => void;
  onDelete: (assistant: AssistantResponse) => void;
  isToggling: boolean;
}) {
  const { data: readiness } = useAssistantReadinessQuery(
    workspaceId,
    assistant.id,
  );
  const { data: publication } = useAssistantPublicationQuery(
    workspaceId,
    assistant.id,
  );
  const isUnbound = (assistant.collection_ids?.length ?? 0) === 0;
  const readinessBadge = readiness ? READINESS_MAP[readiness.status] : null;
  const isPubliclyLive =
    Boolean(publication?.configured) &&
    Boolean(publication?.enabled) &&
    Boolean(publication?.system_enabled);

  return (
    <Card className="relative flex h-full flex-col border-border/60 shadow-2xs transition-colors hover:border-primary/50">
      <CardHeader className="flex flex-row items-center justify-between gap-2 space-y-0 pb-2.5">
        <div className="flex min-w-0 items-center gap-2.5">
          <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
            <Bot className="size-4" />
          </div>
          <CardTitle className="min-w-0 truncate">
            <Link
              to="/assistants/$assistantId"
              params={{ assistantId: assistant.id }}
              search={{ tab: "overview" }}
              title={assistant.name}
              className="text-left hover:text-primary hover:underline"
            >
              {assistant.name}
            </Link>
          </CardTitle>
        </div>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              variant="ghost"
              size="sm"
              className="size-7 shrink-0 p-0"
              aria-label={`Thao tác cho ${assistant.name}`}
            >
              <MoreHorizontal className="size-3.5" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-44 text-xs">
            <DropdownMenuItem asChild>
              <Link
                to="/assistants/$assistantId"
                params={{ assistantId: assistant.id }}
                search={{ tab: "ask" }}
              >
                <MessageSquare className="size-3.5" />
                <span>Hỏi thử</span>
              </Link>
            </DropdownMenuItem>
            <DropdownMenuItem onClick={() => onEdit(assistant)}>
              <Pencil className="size-3.5" />
              <span>Chỉnh sửa</span>
            </DropdownMenuItem>
            <DropdownMenuItem
              disabled={isToggling}
              onClick={() => onToggleActive(assistant)}
            >
              {assistant.is_active ? (
                <Pause className="size-3.5" />
              ) : (
                <Play className="size-3.5" />
              )}
              <span>
                {assistant.is_active ? "Tạm dừng" : "Tiếp tục phục vụ"}
              </span>
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              className="text-destructive"
              onClick={() => onDelete(assistant)}
            >
              <Trash2 className="size-3.5" />
              <span>Xóa vĩnh viễn</span>
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </CardHeader>

      <CardContent className="flex-1 space-y-3 pb-3">
        <p className="type-supporting line-clamp-2 min-h-[2.4rem] text-muted-foreground">
          {assistant.description || "Chưa có mô tả."}
        </p>
        <div className="flex flex-wrap items-center gap-1.5">
          {isUnbound ? (
            <Badge
              variant="secondary"
              className="h-5 px-1.5 text-xs font-normal text-primary bg-primary/10"
            >
              {UNBOUND_LABEL}
            </Badge>
          ) : (
            <Badge
              variant="secondary"
              title={collectionName}
              className="h-5 max-w-full gap-1 px-1.5 text-xs font-normal"
            >
              <Database className="size-3 shrink-0" />
              <span className="max-w-44 truncate">{collectionName}</span>
            </Badge>
          )}
          {!assistant.is_active && (
            <Badge variant="warning" className="h-5 px-1.5 text-xs font-normal">
              Tạm dừng
            </Badge>
          )}
          {!isUnbound && readinessBadge && (
            <Badge
              variant={readinessBadge.variant}
              className="h-5 px-1.5 text-xs font-normal"
            >
              {readinessBadge.label}
            </Badge>
          )}
          {publication?.configured && publication.enabled && (
            <Badge
              variant={isPubliclyLive ? "info" : "secondary"}
              className="h-5 gap-1 px-1.5 text-xs font-normal"
            >
              <Globe className="size-3 shrink-0" />
              <span>{isPubliclyLive ? "Công khai" : "Công khai tạm ẩn"}</span>
            </Badge>
          )}
        </div>
      </CardContent>

      <CardFooter className="mt-auto flex items-center justify-between gap-2 border-t border-border/40 pt-2.5 text-xs text-muted-foreground">
        <span className="truncate">
          Cập nhật {dateFormatter.format(new Date(assistant.updated_at))}
        </span>
        <span className="shrink-0">Phiên bản {assistant.revision}</span>
      </CardFooter>
    </Card>
  );
}
