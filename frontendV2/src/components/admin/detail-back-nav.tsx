import { Link } from "@tanstack/react-router";
import { ArrowLeft } from "lucide-react";
import type * as React from "react";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

type DetailBackNavProps = {
  backLabel: string;
  to: string;
  params?: Record<string, string>;
  search?: Record<string, unknown>;
  currentLabel: string;
  currentTooltip?: string;
  bordered?: boolean;
  actions?: React.ReactNode;
  trailing?: React.ReactNode;
  className?: string;
  backLinkClassName?: string;
  onBackDragOver?: React.DragEventHandler<HTMLAnchorElement>;
  onBackDragLeave?: React.DragEventHandler<HTMLAnchorElement>;
  onBackDrop?: React.DragEventHandler<HTMLAnchorElement>;
};

export function DetailBackNav({
  backLabel,
  to,
  params,
  search,
  currentLabel,
  currentTooltip,
  bordered = true,
  actions,
  trailing,
  className,
  backLinkClassName,
  onBackDragOver,
  onBackDragLeave,
  onBackDrop,
}: DetailBackNavProps) {
  const currentSpan = (
    <span className="min-w-0 truncate font-semibold text-foreground">
      {currentLabel}
    </span>
  );

  return (
    <div
      className={cn(
        "flex items-center justify-between gap-4",
        bordered && "border-b pb-3.5",
        className,
      )}
    >
      <div className="flex min-w-0 items-center gap-2 text-xs text-muted-foreground">
        <Link
          to={to}
          params={params}
          search={search}
          onDragOver={onBackDragOver}
          onDragLeave={onBackDragLeave}
          onDrop={onBackDrop}
          className={cn(
            "inline-flex shrink-0 items-center gap-1.5 font-medium transition-colors hover:text-foreground",
            backLinkClassName,
          )}
        >
          <ArrowLeft className="size-3.5" />
          <span>{backLabel}</span>
        </Link>
        <span aria-hidden="true" className="shrink-0">
          /
        </span>
        {currentTooltip ? (
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger asChild>{currentSpan}</TooltipTrigger>
              <TooltipContent side="bottom" align="start">
                <p className="max-w-md break-words">{currentTooltip}</p>
              </TooltipContent>
            </Tooltip>
          </TooltipProvider>
        ) : (
          currentSpan
        )}
        {trailing ? (
          <div className="flex shrink-0 items-center gap-2">{trailing}</div>
        ) : null}
      </div>

      {actions ? (
        <div className="flex shrink-0 items-center gap-2">{actions}</div>
      ) : null}
    </div>
  );
}
