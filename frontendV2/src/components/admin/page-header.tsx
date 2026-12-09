import type * as React from "react";
import { cn } from "@/lib/utils";

export function PageHeader({
  eyebrow,
  title,
  description,
  actions,
  size = "default",
  className,
  titleClassName,
}: {
  eyebrow?: string;
  title: React.ReactNode;
  description?: React.ReactNode;
  actions?: React.ReactNode;
  size?: "default" | "compact";
  className?: string;
  titleClassName?: string;
}) {
  const defaultTitleClass =
    size === "compact"
      ? "font-semibold text-[15px] leading-snug tracking-tight sm:text-[17px] line-clamp-2 sm:line-clamp-1"
      : "type-page-title";

  return (
    <div
      className={cn(
        "flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between",
        className,
      )}
    >
      <div className="min-w-0">
        <div className="type-metadata mb-1.5 font-semibold uppercase tracking-[0.12em] text-muted-foreground">
          {eyebrow ?? "Quản trị"}
        </div>
        <h1 className={cn("m-0", titleClassName ?? defaultTitleClass)}>
          {title}
        </h1>
        {description ? (
          <p className="mt-1.5 max-w-2xl text-[length:var(--font-size-body)] leading-6 text-muted-foreground">
            {description}
          </p>
        ) : null}
      </div>
      {actions ? (
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          {actions}
        </div>
      ) : null}
    </div>
  );
}
