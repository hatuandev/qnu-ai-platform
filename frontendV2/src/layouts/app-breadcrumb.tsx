import { Link, useLocation } from "@tanstack/react-router";
import { Fragment } from "react";
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from "@/components/ui/breadcrumb";
import { useUiStore } from "@/lib/ui-store";

type BreadcrumbEntry = {
  label: string;
  to?: string;
};

function getModelOpsSectionMeta(section?: string | null): {
  label: string;
  to: string;
} {
  switch (section) {
    case "embedding":
      return { label: "Embedding", to: "/modelops/embedding" };
    case "rerank":
    case "reranker":
      return { label: "Reranker", to: "/modelops/reranker" };
    case "ocr":
      return { label: "OCR", to: "/modelops/ocr" };
    default:
      return { label: "Nhà cung cấp", to: "/modelops" };
  }
}

function getRouteCrumbs(
  pathname: string,
  searchStr: string,
  workspaceName?: string,
): BreadcrumbEntry[] {
  const rootLabel = workspaceName || "QNU AI Platform";
  const crumbs: BreadcrumbEntry[] = [{ label: rootLabel, to: "/dashboard" }];

  if (pathname === "/dashboard" || pathname === "") {
    crumbs.push({ label: "Tổng quan" });
    return crumbs;
  }

  if (pathname.startsWith("/knowledge")) {
    crumbs.push({ label: "Kho tri thức", to: "/knowledge" });

    if (pathname !== "/knowledge") {
      crumbs.push({ label: "Chi tiết tài liệu" });
    }
    return crumbs;
  }

  if (pathname.startsWith("/assistants")) {
    crumbs.push({ label: "Trợ lý AI" });
    return crumbs;
  }

  if (pathname.startsWith("/chat")) {
    crumbs.push({ label: "Hội thoại & RAG" });
    return crumbs;
  }

  if (pathname.startsWith("/operations")) {
    crumbs.push({ label: "Tác vụ & Vận hành" });
    return crumbs;
  }

  if (pathname.startsWith("/modelops")) {
    if (pathname === "/modelops" || pathname === "/modelops/") {
      crumbs.push({ label: "Nhà cung cấp" });
      return crumbs;
    }
    if (pathname.startsWith("/modelops/embedding")) {
      crumbs.push({ label: "Embedding" });
      return crumbs;
    }
    if (pathname.startsWith("/modelops/reranker")) {
      crumbs.push({ label: "Reranker" });
      return crumbs;
    }
    if (pathname.startsWith("/modelops/ocr")) {
      crumbs.push({ label: "OCR" });
      return crumbs;
    }
    if (pathname.startsWith("/modelops/usage")) {
      crumbs.push({ label: "Thống kê Token" });
      return crumbs;
    }
    const sectionParam = new URLSearchParams(searchStr).get("section");
    const parent = getModelOpsSectionMeta(sectionParam);
    crumbs.push({ label: parent.label, to: parent.to });
    crumbs.push({ label: "Chi tiết kết nối" });
    return crumbs;
  }

  if (pathname.startsWith("/settings")) {
    crumbs.push({ label: "Cài đặt" });
    return crumbs;
  }

  // Fallback for any other path
  const segments = pathname.split("/").filter(Boolean);
  for (let i = 0; i < segments.length; i++) {
    const segment = segments[i];
    const to = `/${segments.slice(0, i + 1).join("/")}`;
    crumbs.push({
      label: segment.charAt(0).toUpperCase() + segment.slice(1),
      to: i < segments.length - 1 ? to : undefined,
    });
  }

  return crumbs;
}

export function AppBreadcrumb() {
  const { pathname, searchStr } = useLocation();
  const activeWorkspace = useUiStore((s) => s.activeWorkspace);
  const crumbs = getRouteCrumbs(pathname, searchStr, activeWorkspace?.name);

  return (
    <Breadcrumb className="min-w-0">
      <BreadcrumbList className="type-supporting gap-1.5 text-muted-foreground">
        {crumbs.map((crumb, index) => {
          const isLast = index === crumbs.length - 1;

          return (
            <Fragment
              key={crumb.to ? `link-${crumb.to}` : `page-${crumb.label}`}
            >
              <BreadcrumbItem
                className={isLast ? "min-w-0" : "hidden md:inline-flex"}
              >
                {isLast || !crumb.to ? (
                  <BreadcrumbPage className="font-medium text-foreground truncate max-w-[200px] sm:max-w-[320px]">
                    {crumb.label}
                  </BreadcrumbPage>
                ) : (
                  <BreadcrumbLink asChild>
                    <Link
                      to={crumb.to}
                      className="text-muted-foreground hover:text-foreground transition-colors truncate max-w-[160px] sm:max-w-[240px]"
                    >
                      {crumb.label}
                    </Link>
                  </BreadcrumbLink>
                )}
              </BreadcrumbItem>

              {!isLast && (
                <BreadcrumbSeparator className="hidden md:inline-flex text-muted-foreground" />
              )}
            </Fragment>
          );
        })}
      </BreadcrumbList>
    </Breadcrumb>
  );
}
