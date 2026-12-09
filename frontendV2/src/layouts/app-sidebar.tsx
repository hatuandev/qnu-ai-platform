import { Link, useLocation } from "@tanstack/react-router";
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
import { useUiStore } from "@/lib/ui-store";
import { cn } from "@/lib/utils";
import { WorkspaceSwitcher } from "./workspace-switcher";

export type NavItem = {
  title: string;
  href: string;
  icon: typeof LayoutDashboard;
};

export type NavSection = {
  heading?: string;
  items: NavItem[];
};

const navigationSections: NavSection[] = [
  {
    items: [
      {
        title: "Tổng quan",
        href: "/dashboard",
        icon: LayoutDashboard,
      },
    ],
  },
  {
    heading: "Tri thức & Nội dung",
    items: [
      {
        title: "Kho tri thức",
        href: "/knowledge",
        icon: BookOpen,
      },
    ],
  },
  {
    heading: "Trợ lý & Tương tác",
    items: [
      {
        title: "Trợ lý AI",
        href: "/assistants",
        icon: Bot,
      },
      {
        title: "Hội thoại",
        href: "/chat",
        icon: MessagesSquare,
      },
    ],
  },
  {
    heading: "Hạ tầng AI",
    items: [
      {
        title: "Nhà cung cấp",
        href: "/modelops",
        icon: Server,
      },
      {
        title: "Embedding",
        href: "/modelops/embedding",
        icon: Binary,
      },
      {
        title: "Reranker",
        href: "/modelops/reranker",
        icon: ArrowUpDown,
      },
      {
        title: "OCR",
        href: "/modelops/ocr",
        icon: ScanText,
      },
      {
        title: "Thống kê Token",
        href: "/modelops/usage",
        icon: BarChart3,
      },
    ],
  },
  {
    heading: "Hệ thống",
    items: [
      {
        title: "Tác vụ",
        href: "/operations",
        icon: Workflow,
      },
      {
        title: "Cài đặt",
        href: "/settings",
        icon: Settings,
      },
    ],
  },
];

export function AppSidebar({
  mobile = false,
  onNavigate,
}: {
  mobile?: boolean;
  onNavigate?: () => void;
}) {
  const { pathname, search } = useLocation();
  const { sidebarCollapsed: desktopCollapsed } = useUiStore();
  const sidebarCollapsed = !mobile && desktopCollapsed;
  const searchSection =
    typeof (search as Record<string, unknown> | undefined)?.section === "string"
      ? String((search as Record<string, unknown>).section)
      : undefined;
  const isModelOpsDetail =
    pathname.startsWith("/modelops/") &&
    !pathname.startsWith("/modelops/embedding") &&
    !pathname.startsWith("/modelops/reranker") &&
    !pathname.startsWith("/modelops/ocr") &&
    !pathname.startsWith("/modelops/usage");

  return (
    <aside
      className={cn(
        "relative flex h-full flex-col border-r bg-background transition-all duration-200 select-none",
        mobile ? "w-full" : sidebarCollapsed ? "w-16" : "w-64",
      )}
    >
      {/* Sidebar Header: Workspace Switcher (KTX parity - no bottom border) */}
      <div
        className={cn(
          "flex px-3 pt-2.5 pb-1",
          sidebarCollapsed && "justify-center px-0",
        )}
      >
        <WorkspaceSwitcher collapsed={sidebarCollapsed} />
      </div>

      {/* Navigation Links */}
      <div className="flex-1 overflow-y-auto px-3 py-3 space-y-5">
        {navigationSections.map((section, idx) => (
          <div key={section.heading || idx}>
            {section.heading && !sidebarCollapsed && (
              <div className="mb-1.5 px-2.5 type-metadata font-semibold tracking-[0.08em] uppercase text-muted-foreground/80">
                {section.heading}
              </div>
            )}
            <nav className="space-y-0.5">
              {section.items.map((item) => {
                const Icon = item.icon;
                const isActive =
                  item.href === "/modelops"
                    ? pathname === "/modelops" ||
                      (isModelOpsDetail &&
                        (!searchSection || searchSection === "chat"))
                    : item.href === "/modelops/embedding"
                      ? pathname.startsWith("/modelops/embedding") ||
                        (isModelOpsDetail && searchSection === "embedding")
                      : item.href === "/modelops/reranker"
                        ? pathname.startsWith("/modelops/reranker") ||
                          (isModelOpsDetail && searchSection === "rerank")
                        : item.href === "/modelops/ocr"
                          ? pathname.startsWith("/modelops/ocr") ||
                            (isModelOpsDetail && searchSection === "ocr")
                          : pathname === item.href ||
                            pathname.startsWith(`${item.href}/`);

                return (
                  <Link
                    key={item.href}
                    to={item.href}
                    onClick={onNavigate}
                    title={sidebarCollapsed ? item.title : undefined}
                    className={cn(
                      "relative flex h-[var(--sidebar-item-height)] w-full items-center gap-2.5 rounded-md px-2.5 text-left text-sm font-medium text-muted-foreground no-underline transition-colors hover:bg-accent hover:text-accent-foreground",
                      isActive &&
                        "bg-accent font-semibold text-accent-foreground before:absolute before:inset-y-2 before:-left-[9px] before:w-0.5 before:rounded-full before:bg-primary",
                      sidebarCollapsed && "justify-center px-0 before:hidden",
                    )}
                  >
                    <Icon className="size-4 shrink-0" />
                    {!sidebarCollapsed && (
                      <span className="truncate">{item.title}</span>
                    )}
                  </Link>
                );
              })}
            </nav>
          </div>
        ))}
      </div>

      {/* Sidebar Footer: Account Info (KTX parity - collapse button lives on Topbar) */}
      <div className="border-t px-3 py-2.5 flex items-center">
        {!sidebarCollapsed ? (
          <div className="flex items-center gap-2.5 overflow-hidden px-1.5">
            <div className="size-8 shrink-0 rounded-full bg-secondary text-secondary-foreground flex items-center justify-center text-xs font-semibold">
              QN
            </div>
            <div className="flex flex-col min-w-0">
              <span className="truncate text-sm font-semibold text-foreground">
                Quản trị viên
              </span>
              <span className="truncate text-xs text-muted-foreground">
                dev@qnu.edu.vn
              </span>
            </div>
          </div>
        ) : (
          <div className="mx-auto size-8 rounded-full bg-secondary text-secondary-foreground flex items-center justify-center text-xs font-semibold">
            QN
          </div>
        )}
      </div>
    </aside>
  );
}
