import { AlertTriangle, Table as TableIcon } from "lucide-react";
import { toast } from "sonner";
import type { CompilationDraftResponse } from "@/api/compilation/types";
import type { SourceSummaryResponse } from "@/api/knowledge";
import { CitationBadge } from "@/components/knowledge/citation-badge";
import {
  type CitationIndexMap,
  type RenderedDraft,
  renderHighlightedCjkText,
} from "@/components/knowledge/source-studio-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { displayDocumentTitle } from "@/lib/knowledge-studio-helpers";
import { cn } from "@/lib/utils";

export function SourceStudioDetailsTab({
  summary,
}: {
  summary: SourceSummaryResponse | undefined;
}) {
  return (
    <div className="space-y-4 text-xs">
      <div className="p-4 rounded-xl border border-border/70 bg-card space-y-3">
        <div className="font-semibold text-foreground text-sm">
          Tình trạng phục vụ Trợ lý AI
        </div>
        <div className="grid grid-cols-2 gap-3 text-xs">
          <div>
            <span className="text-muted-foreground">
              Phiên bản đang phục vụ:
            </span>
            <div className="font-mono font-medium mt-0.5">
              {summary?.serving?.served_revision_no
                ? `v${summary.serving.served_revision_no}`
                : "Chưa phục vụ"}
            </div>
          </div>
          <div>
            <span className="text-muted-foreground">
              Phiên bản đang chuẩn bị:
            </span>
            <div className="font-mono font-medium mt-0.5">
              {summary?.serving?.preparing_revision_no
                ? `v${summary.serving.preparing_revision_no}`
                : "Không có"}
            </div>
          </div>
        </div>
      </div>

      <div className="p-4 rounded-xl border border-border/70 bg-card space-y-2">
        <div className="font-semibold text-foreground">
          Lịch sử các lượt chuẩn bị & biên soạn
        </div>
        {summary?.derivations && summary.derivations.length > 0 ? (
          <div className="space-y-2 pt-1">
            {summary.derivations.map((d, i) => (
              <div
                key={d.compilation_run_id || i}
                className="p-2.5 rounded-lg border border-border/60 bg-muted/20 flex items-center justify-between text-xs"
              >
                <div>
                  <div className="font-medium">
                    Lượt biên soạn #{d.compilation_generation}
                  </div>
                  <div className="text-xs text-muted-foreground font-mono">
                    Mã: {d.compilation_run_id}
                  </div>
                </div>
                <Badge
                  variant={d.is_serving ? "default" : "secondary"}
                  className="text-xs h-4"
                >
                  {d.is_serving ? "Đang phục vụ" : d.compilation_status}
                </Badge>
              </div>
            ))}
          </div>
        ) : (
          <div className="text-muted-foreground text-xs py-2">
            Chưa có lượt biên soạn nào được ghi nhận.
          </div>
        )}
      </div>
    </div>
  );
}

export function SourceStudioDocumentCanvas({
  draftData,
  renderedDraft,
  citationIndexMap,
  sourceId,
  sourceTitle,
  sourceFileName,
  activeRevisionId,
  contentPageFilter,
  pageJumpInput,
  onChangeContentPageFilter,
  onChangePageJumpInput,
  onJumpToContentPage,
  onSelectPreviewPage,
}: {
  draftData: CompilationDraftResponse;
  renderedDraft: RenderedDraft | null;
  citationIndexMap: CitationIndexMap;
  sourceId: string;
  sourceTitle: string;
  sourceFileName: string;
  activeRevisionId: string | null | undefined;
  contentPageFilter: number | null;
  pageJumpInput: string;
  onChangeContentPageFilter: (page: number | null) => void;
  onChangePageJumpInput: (value: string) => void;
  onJumpToContentPage: (page: number) => void;
  onSelectPreviewPage: (page: number) => void;
}) {
  const contentPages = renderedDraft?.pages ?? [];
  const visibleSections = (renderedDraft?.sections ?? [])
    .map((section) => ({
      ...section,
      paragraphs:
        contentPageFilter === null
          ? section.paragraphs
          : section.paragraphs.filter(
              (para) => para.page === contentPageFilter,
            ),
    }))
    .filter((section) => section.paragraphs.length > 0);
  const visibleTables =
    contentPageFilter === null
      ? (renderedDraft?.sourceTables ?? [])
      : (renderedDraft?.sourceTables ?? []).filter(
          (tbl) => tbl.page === contentPageFilter,
        );
  let lastRenderedPage: number | null = null;
  const anchoredPages = new Set<number>();

  return (
    <article className="bg-card border border-border/60 rounded-xl p-6 sm:p-10 shadow-xs max-w-3xl w-full mx-auto select-text space-y-6">
      {/* Page Navigation & Filter Bar */}
      {contentPages.length > 1 && (
        <div className="sticky top-0 z-10 -mx-2 px-2 py-2 bg-card/95 backdrop-blur-xs border-b border-border/50 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <span className="font-medium text-foreground">Trang:</span>
            <select
              value={
                contentPageFilter === null ? "all" : String(contentPageFilter)
              }
              onChange={(e) => {
                const val = e.target.value;
                if (val === "all") {
                  onChangeContentPageFilter(null);
                  return;
                }
                const p = Number(val);
                if (Number.isInteger(p) && p > 0) {
                  onChangeContentPageFilter(p);
                  onSelectPreviewPage(p);
                }
              }}
              aria-label="Lọc theo trang"
              className="h-8 rounded-md border border-border/70 bg-background px-2 text-xs text-foreground focus:outline-hidden focus:ring-1 focus:ring-primary"
            >
              <option value="all">Tất cả ({contentPages.length} trang)</option>
              {contentPages.map((p) => (
                <option key={p} value={String(p)}>
                  Trang {p}
                </option>
              ))}
            </select>
            {contentPageFilter !== null && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => onChangeContentPageFilter(null)}
                className="h-8 px-2 text-xs text-muted-foreground hover:text-foreground"
              >
                Hiện tất cả
              </Button>
            )}
          </div>

          <form
            className="flex items-center gap-1.5"
            onSubmit={(e) => {
              e.preventDefault();
              const parsed = Number(pageJumpInput.trim());
              if (Number.isInteger(parsed) && contentPages.includes(parsed)) {
                onJumpToContentPage(parsed);
                onChangePageJumpInput("");
              } else {
                toast.info(
                  `Không tìm thấy trang ${pageJumpInput.trim()} trong nội dung biên soạn.`,
                );
              }
            }}
          >
            <input
              type="number"
              min={contentPages[0]}
              max={contentPages[contentPages.length - 1]}
              value={pageJumpInput}
              onChange={(e) => onChangePageJumpInput(e.target.value)}
              placeholder="Tới trang..."
              aria-label="Nhập số trang cần nhảy tới"
              className="h-8 w-24 rounded-md border border-border/70 bg-background px-2 text-xs text-foreground placeholder:text-muted-foreground focus:outline-hidden focus:ring-1 focus:ring-primary"
            />
            <Button
              type="submit"
              variant="outline"
              size="sm"
              disabled={!pageJumpInput.trim()}
              className="h-8 px-2.5 text-xs"
            >
              Đi tới
            </Button>
          </form>
        </div>
      )}

      {/* Foreign CJK Warning Banner (Vietnamese-dominant docs only) */}
      {renderedDraft && renderedDraft.foreignCjkCount > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-500/35 bg-amber-500/8 px-3.5 py-2.5 text-xs text-amber-900 dark:text-amber-200">
          <AlertTriangle className="size-4 shrink-0 text-amber-600 dark:text-amber-400" />
          <span className="font-medium">
            Phát hiện {renderedDraft.foreignCjkCount} vị trí chứa ký tự ngoại
            lai/rác OCR:
          </span>
          <div className="flex flex-wrap items-center gap-1.5">
            {renderedDraft.foreignCjkPages.map((hit) =>
              hit.page !== null ? (
                <button
                  key={`cjk-p-${hit.page}`}
                  type="button"
                  onClick={() => {
                    if (hit.page !== null) {
                      onChangeContentPageFilter(hit.page);
                      onSelectPreviewPage(hit.page);
                    }
                  }}
                  className="inline-flex items-center rounded-md border border-amber-500/40 bg-background px-2 py-0.5 text-xs font-medium text-amber-900 dark:text-amber-200 hover:bg-amber-500/15 transition-colors"
                >
                  Trang {hit.page}
                  {hit.count > 1 ? ` (${hit.count})` : ""}
                </button>
              ) : (
                <span
                  key="cjk-p-unknown"
                  className="inline-flex items-center rounded-md bg-amber-500/15 px-2 py-0.5 text-xs font-medium"
                >
                  {hit.count} đoạn
                </span>
              ),
            )}
          </div>
        </div>
      )}

      {/* Document Title Header */}
      {displayDocumentTitle(draftData.title) !==
        displayDocumentTitle(sourceTitle) && (
        <header className="border-b border-border/50 pb-4">
          <h2 className="text-xl font-bold tracking-tight text-foreground">
            {displayDocumentTitle(draftData.title)}
          </h2>
        </header>
      )}

      {/* Unknowns Callout if any */}
      {draftData.unknowns && draftData.unknowns.length > 0 && (
        <div className="p-4 rounded-lg border border-amber-500/30 bg-amber-500/5 text-amber-900 dark:text-amber-200 text-xs space-y-1.5">
          <div className="flex items-center gap-1.5 font-semibold text-amber-800 dark:text-amber-300">
            <AlertTriangle className="size-4" />
            <span>Dữ kiện cần làm rõ:</span>
          </div>
          <ul className="list-disc list-inside space-y-1 pl-1 text-[13px] text-amber-950 dark:text-amber-100">
            {renderedDraft?.unknowns.map((u) => (
              <li key={u.key}>{u.text}</li>
            ))}
          </ul>
        </div>
      )}

      {/* Sections & Paragraphs with Page Dividers */}
      <div className="space-y-6">
        {visibleSections.map((section) => (
          <div key={section.key} className="space-y-3">
            <h3 className="font-medium text-sm text-muted-foreground border-b border-border/40 pb-1.5 mt-6 first:mt-0">
              {section.heading}
            </h3>

            <div className="space-y-3">
              {section.paragraphs.map((para) => {
                const showPageDivider =
                  para.page !== null && para.page !== lastRenderedPage;
                const isFirstAnchor =
                  para.page !== null && !anchoredPages.has(para.page);
                if (para.page !== null) {
                  lastRenderedPage = para.page;
                  if (isFirstAnchor) {
                    anchoredPages.add(para.page);
                  }
                }
                return (
                  <div key={para.key} className="space-y-2">
                    {showPageDivider && para.page !== null && (
                      <div
                        id={
                          isFirstAnchor
                            ? `content-page-${para.page}`
                            : undefined
                        }
                        className="flex items-center gap-2 pt-2 scroll-mt-14"
                      >
                        <button
                          type="button"
                          onClick={() => {
                            if (para.page !== null) {
                              onSelectPreviewPage(para.page);
                            }
                          }}
                          title={`Xem trang ${para.page} trên tệp gốc`}
                          className="inline-flex items-center rounded-md bg-muted/70 px-2 py-0.5 text-xs font-medium text-muted-foreground hover:bg-primary/10 hover:text-primary transition-colors"
                        >
                          Trang {para.page}
                        </button>
                        <div className="h-px flex-1 bg-border/50" />
                      </div>
                    )}
                    <p className="text-[15px] leading-relaxed text-foreground/90 font-normal">
                      <span>
                        {renderHighlightedCjkText(
                          para.text,
                          Boolean(renderedDraft?.isForeignCjkDoc),
                        )}
                      </span>
                      {para.uniqueCitations.map((c) => {
                        const citInfo = citationIndexMap.get(c);
                        const idx = citInfo?.index ?? 1;
                        return (
                          <CitationBadge
                            key={c}
                            index={idx}
                            rawKey={c}
                            sourceFile={
                              citInfo?.sourceId === sourceId &&
                              citInfo?.revisionId === activeRevisionId
                                ? sourceFileName
                                : undefined
                            }
                            location={citInfo?.location}
                          />
                        );
                      })}
                    </p>
                  </div>
                );
              })}
            </div>
          </div>
        ))}
      </div>

      {/* Source Tables with Page & Citation Badges */}
      {visibleTables.length > 0 && (
        <div className="space-y-4 pt-6 border-t border-border/50">
          <div className="flex items-center gap-2 font-semibold text-sm text-foreground">
            <TableIcon className="size-4 text-primary" />
            <span>Bảng dữ liệu trích xuất từ tệp gốc</span>
          </div>

          {visibleTables.map((tbl) => {
            const citInfo = citationIndexMap.get(tbl.citation);
            const citIdx = citInfo?.index ?? 1;
            const isFirstAnchor =
              tbl.page !== null && !anchoredPages.has(tbl.page);
            if (tbl.page !== null && isFirstAnchor) {
              anchoredPages.add(tbl.page);
            }

            return (
              <div
                key={tbl.key}
                id={
                  isFirstAnchor && tbl.page !== null
                    ? `content-page-${tbl.page}`
                    : undefined
                }
                className="rounded-lg border border-border/70 overflow-hidden shadow-2xs space-y-1 bg-background scroll-mt-14"
              >
                <div className="bg-muted/40 px-3 py-1.5 text-xs text-muted-foreground border-b border-border/60 flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="font-medium text-foreground">
                      Bảng dữ liệu
                    </span>
                    {tbl.page !== null && (
                      <button
                        type="button"
                        onClick={() => {
                          if (tbl.page !== null) {
                            onSelectPreviewPage(tbl.page);
                          }
                        }}
                        title={`Xem trang ${tbl.page} trên tệp gốc`}
                        className="rounded bg-background px-1.5 py-0.5 text-xs font-medium text-muted-foreground border border-border/60 hover:text-primary hover:border-primary/40 transition-colors"
                      >
                        Trang {tbl.page}
                      </button>
                    )}
                  </div>
                  <CitationBadge
                    index={citIdx}
                    rawKey={tbl.citation}
                    sourceFile={
                      citInfo?.sourceId === sourceId &&
                      citInfo?.revisionId === activeRevisionId
                        ? sourceFileName
                        : undefined
                    }
                    location={citInfo?.location}
                  />
                </div>
                <div className="overflow-x-auto p-2">
                  <table className="w-full text-xs text-left border-collapse">
                    <tbody>
                      {tbl.rows.map((row) => (
                        <tr
                          key={row.key}
                          className="border-b border-border/40 last:border-0 hover:bg-muted/30"
                        >
                          {row.cells.map((cell) => {
                            const CellTag = cell.header ? "th" : "td";
                            return (
                              <CellTag
                                key={cell.key}
                                rowSpan={cell.row_span || 1}
                                colSpan={cell.col_span || 1}
                                className={cn(
                                  "p-2.5 border border-border/40 text-foreground/90",
                                  cell.header &&
                                    "bg-muted/50 font-semibold text-foreground",
                                )}
                              >
                                {renderHighlightedCjkText(
                                  cell.text,
                                  Boolean(renderedDraft?.isForeignCjkDoc),
                                )}
                              </CellTag>
                            );
                          })}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </article>
  );
}
