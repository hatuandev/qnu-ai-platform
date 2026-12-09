import { useNavigate } from "@tanstack/react-router";
import {
  ArrowUpDown,
  BarChart3,
  Binary,
  BookOpen,
  Bot,
  LayoutDashboard,
  MessagesSquare,
  ScanText,
  Server,
  Settings,
  Workflow,
} from "lucide-react";
import { useEffect } from "react";
import {
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";

const QUICK_NAV_ITEMS = [
  {
    group: "Điều hướng chính",
    items: [
      {
        label: "Tổng quan",
        to: "/dashboard" as const,
        icon: LayoutDashboard,
        keywords: "dashboard tong quan kpi",
      },
      {
        label: "Kho tri thức",
        to: "/knowledge" as const,
        icon: BookOpen,
        keywords: "knowledge tai lieu kho",
      },
      {
        label: "Trợ lý AI",
        to: "/assistants" as const,
        icon: Bot,
        keywords: "assistant tro ly rag",
      },
      {
        label: "Hội thoại & RAG",
        to: "/chat" as const,
        icon: MessagesSquare,
        keywords: "chat hoi thoai",
      },
    ],
  },
  {
    group: "Hạ tầng AI & Hệ thống",
    items: [
      {
        label: "Nhà cung cấp",
        to: "/modelops" as const,
        icon: Server,
        keywords: "modelops provider llm",
      },
      {
        label: "Embedding",
        to: "/modelops/embedding" as const,
        icon: Binary,
        keywords: "embedding vector",
      },
      {
        label: "Reranker",
        to: "/modelops/reranker" as const,
        icon: ArrowUpDown,
        keywords: "rerank",
      },
      {
        label: "OCR",
        to: "/modelops/ocr" as const,
        icon: ScanText,
        keywords: "ocr doc tai lieu",
      },
      {
        label: "Thống kê Token",
        to: "/modelops/usage" as const,
        icon: BarChart3,
        keywords: "token usage thong ke",
      },
      {
        label: "Tác vụ & Vận hành",
        to: "/operations" as const,
        icon: Workflow,
        keywords: "operations jobs log",
      },
      {
        label: "Cài đặt",
        to: "/settings" as const,
        icon: Settings,
        keywords: "settings cai dat giao dien",
      },
    ],
  },
];

export function AppCommandMenu({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const navigate = useNavigate();

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        onOpenChange(!open);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onOpenChange]);

  return (
    <CommandDialog
      open={open}
      onOpenChange={onOpenChange}
      title="Tìm kiếm nhanh"
    >
      <CommandInput placeholder="Tìm trang chức năng..." />
      <CommandList>
        <CommandEmpty>Không tìm thấy mục phù hợp.</CommandEmpty>
        {QUICK_NAV_ITEMS.map((section) => (
          <CommandGroup key={section.group} heading={section.group}>
            {section.items.map((item) => {
              const Icon = item.icon;
              return (
                <CommandItem
                  key={item.to}
                  value={`${item.label} ${item.keywords}`}
                  onSelect={() => {
                    onOpenChange(false);
                    void navigate({ to: item.to });
                  }}
                >
                  <Icon className="size-4 text-muted-foreground" />
                  <span>{item.label}</span>
                </CommandItem>
              );
            })}
          </CommandGroup>
        ))}
      </CommandList>
    </CommandDialog>
  );
}
