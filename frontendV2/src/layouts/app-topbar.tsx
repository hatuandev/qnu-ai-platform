import { Bell, Menu, Moon, PanelLeft, Search, Sun, User } from "lucide-react";
import { useState } from "react";
import { isSsoEnabled, logoutSso } from "@/api/sso";
import { logoutDevSession } from "@/components/dev/dev-session-gate";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet";
import { useUiStore } from "@/lib/ui-store";
import { AppBreadcrumb } from "./app-breadcrumb";
import { AppCommandMenu } from "./app-command-menu";
import { AppSidebar } from "./app-sidebar";

export function AppTopbar() {
  const [navigationOpen, setNavigationOpen] = useState(false);
  const [commandOpen, setCommandOpen] = useState(false);
  const { theme, setTheme, devActor, toggleSidebar } = useUiStore();

  const handleLogout = () => {
    if (isSsoEnabled()) {
      void logoutSso();
      return;
    }
    logoutDevSession();
  };

  return (
    <header className="sticky top-0 z-30 flex h-[var(--topbar-height)] shrink-0 items-center gap-1.5 border-b bg-background/95 px-3 backdrop-blur sm:gap-3 sm:px-4 lg:px-5">
      {/* Left: Sidebar Trigger + Route Breadcrumb (KTX parity) */}
      <div className="flex items-center gap-1.5 min-w-0">
        <Sheet open={navigationOpen} onOpenChange={setNavigationOpen}>
          <SheetTrigger asChild>
            <Button
              variant="ghost"
              size="icon"
              className="md:hidden shrink-0 size-8 text-muted-foreground hover:text-foreground"
              aria-label="Mở menu điều hướng"
            >
              <Menu className="size-4" />
            </Button>
          </SheetTrigger>
          <SheetContent className="p-0 md:hidden" side="left">
            <SheetHeader className="sr-only">
              <SheetTitle>Điều hướng</SheetTitle>
              <SheetDescription>
                Chọn chức năng trong hệ thống.
              </SheetDescription>
            </SheetHeader>
            <AppSidebar mobile onNavigate={() => setNavigationOpen(false)} />
          </SheetContent>
        </Sheet>
        <Button
          variant="ghost"
          size="icon"
          onClick={toggleSidebar}
          className="hidden md:inline-flex shrink-0 size-8 text-muted-foreground hover:text-foreground"
          aria-label="Mở hoặc thu gọn thanh bên"
        >
          <PanelLeft className="size-4" />
        </Button>
        <AppBreadcrumb />
      </div>

      {/* Right: Compact Search, Theme, Notifications, User */}
      <div className="ml-auto flex items-center gap-1.5 shrink-0">
        <Button
          variant="outline"
          size="icon"
          className="size-8.5 rounded-lg border-border/70 text-muted-foreground hover:text-foreground lg:hidden"
          onClick={() => setCommandOpen(true)}
          aria-label="Tìm kiếm (Ctrl+K)"
        >
          <Search className="size-4" />
        </Button>
        <Button
          variant="outline"
          size="sm"
          className="hidden h-8.5 items-center gap-2.5 rounded-lg border-border/70 bg-muted/20 px-3 text-xs font-normal text-muted-foreground hover:bg-muted/40 hover:text-foreground lg:flex"
          onClick={() => setCommandOpen(true)}
        >
          <Search className="size-3.5 shrink-0 text-muted-foreground/80" />
          <span className="font-normal text-foreground/80">Tìm kiếm</span>
          <kbd className="pointer-events-none inline-flex h-5 select-none items-center justify-center rounded border border-border/80 bg-background px-1.5 font-mono text-xs font-medium leading-none text-muted-foreground shadow-2xs">
            Ctrl+K
          </kbd>
        </Button>

        <Button
          variant="ghost"
          size="icon"
          className="size-8.5 text-muted-foreground hover:text-foreground"
          onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
          aria-label="Đổi giao diện Sáng / Tối"
        >
          {theme === "dark" ? (
            <Sun className="size-4" />
          ) : (
            <Moon className="size-4" />
          )}
        </Button>

        <Button
          variant="ghost"
          size="icon"
          className="size-8.5 text-muted-foreground hover:text-foreground"
          aria-label="Thông báo"
        >
          <Bell className="size-4" />
        </Button>

        {/* User Menu */}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              variant="ghost"
              size="icon"
              className="size-8.5 rounded-full hover:bg-muted"
              aria-label="Mở menu tài khoản"
            >
              <div className="size-7 rounded-full bg-primary/10 text-primary flex items-center justify-center font-medium text-xs">
                <User className="size-3.5" />
              </div>
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-52">
            <div className="flex flex-col space-y-1 p-2">
              <p className="text-sm font-medium text-foreground leading-none">
                {devActor?.display_name || "Quản trị viên dev"}
              </p>
              <p className="text-xs text-muted-foreground leading-none font-mono">
                {devActor?.username || devActor?.email || "dev@qnu.edu.vn"}
              </p>
            </div>
            <DropdownMenuSeparator />
            <DropdownMenuItem className="text-sm">
              Hồ sơ cá nhân
            </DropdownMenuItem>
            <DropdownMenuItem className="text-sm">
              Khóa API & Quyền
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              className="text-sm text-destructive"
              onClick={handleLogout}
            >
              Đăng xuất
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      <AppCommandMenu open={commandOpen} onOpenChange={setCommandOpen} />
    </header>
  );
}
