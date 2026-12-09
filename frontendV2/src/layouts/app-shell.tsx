import type React from "react";
import { BackgroundTasksBar } from "@/components/knowledge/background-tasks-bar";
import { AppSidebar } from "./app-sidebar";
import { AppTopbar } from "./app-topbar";

export function AppShell({ children }: { children: React.ReactNode }) {
  return (
    <div className="app-shell relative flex h-dvh w-full overflow-hidden bg-background text-foreground antialiased">
      {/* Sidebar */}
      <div className="hidden md:flex shrink-0 h-full">
        <AppSidebar />
      </div>

      {/* Main Container */}
      <div className="flex flex-1 flex-col min-w-0 min-h-0 overflow-hidden">
        {/* Topbar */}
        <AppTopbar />

        {/* Content Viewport */}
        <main className="relative flex-1 min-h-0 overflow-y-auto overflow-x-hidden">
          {children}
        </main>

        {/* Global Background Tasks Bar */}
        <BackgroundTasksBar />
      </div>
    </div>
  );
}
