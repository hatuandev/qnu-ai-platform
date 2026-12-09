import type { CompilationDraftResponse } from "@/api/compilation/types";
import {
  type buildCitationMap,
  createUniqueKeyTracker,
} from "@/lib/knowledge-studio-helpers";

export type EditableParagraph = {
  id: string;
  text: string;
  citations: string[];
};

export type EditableSection = {
  id: string;
  heading: string;
  paragraphs: EditableParagraph[];
};

export type EditableDraft = {
  title: string;
  sections: EditableSection[];
  unknowns: string[];
};

export type CitationIndexMap = ReturnType<typeof buildCitationMap>;

const CJK_RUN_SPLIT_RE =
  /([\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+|\ufffd+)/g;
const CJK_CHAR_RE = /[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/;
const ISOLATED_FOREIGN_SYMBOL_RE = /^[\u0370-\u03ff\u0400-\u04ff\ufffd]{1,3}$/;
const LATIN_CHAR_RE = /[A-Za-zÀ-ỹà-ỹđĐ]/g;

export function hasForeignNoise(text: string): boolean {
  const trimmed = text.trim();
  return (
    CJK_CHAR_RE.test(text) ||
    text.includes("\ufffd") ||
    ISOLATED_FOREIGN_SYMBOL_RE.test(trimmed)
  );
}

export function renderHighlightedCjkText(text: string, highlight: boolean) {
  if (!highlight || !hasForeignNoise(text)) return text;
  if (ISOLATED_FOREIGN_SYMBOL_RE.test(text.trim())) {
    return (
      <mark className="rounded-xs bg-amber-500/20 px-0.5 text-amber-950 dark:text-amber-100 ring-1 ring-amber-500/40">
        {text}
      </mark>
    );
  }
  const nextKey = createUniqueKeyTracker();
  const parts = text.split(CJK_RUN_SPLIT_RE);
  return parts.map((part) =>
    CJK_CHAR_RE.test(part) || part.includes("\ufffd") ? (
      <mark
        key={nextKey(part)}
        className="rounded-xs bg-amber-500/20 px-0.5 text-amber-950 dark:text-amber-100 ring-1 ring-amber-500/40"
      >
        {part}
      </mark>
    ) : (
      part
    ),
  );
}

/**
 * Pre-compute deterministic collision-free React keys when draft headings,
 * fallback messages, table rows, or cells repeat verbatim.
 */
export function buildRenderedDraft(
  draftData: CompilationDraftResponse | null | undefined,
  citationIndexMap: CitationIndexMap,
) {
  if (!draftData) return null;
  const nextUnknownKey = createUniqueKeyTracker();
  const nextSectionKey = createUniqueKeyTracker();
  const nextParaKey = createUniqueKeyTracker();
  const nextTableKey = createUniqueKeyTracker();
  const pageSet = new Set<number>();
  let totalLatin = 0;
  let totalCjk = 0;
  const cjkPagesMap = new Map<number | null, number>();

  const countScripts = (txt: string) => {
    const latinMatches = txt.match(LATIN_CHAR_RE);
    if (latinMatches) totalLatin += latinMatches.length;
    if (CJK_CHAR_RE.test(txt)) {
      for (const ch of txt) {
        if (CJK_CHAR_RE.test(ch)) totalCjk += 1;
      }
      return true;
    }
    return hasForeignNoise(txt);
  };

  const resolveCitationsPage = (cits: string[]): number | null => {
    for (const c of cits) {
      const p = citationIndexMap.get(c)?.page;
      if (typeof p === "number" && p > 0) return p;
    }
    return null;
  };

  const sections = (draftData.sections ?? []).map((section) => {
    const sectionKey = nextSectionKey(section.heading || "section");
    return {
      key: sectionKey,
      heading: section.heading,
      paragraphs: (section.paragraphs ?? []).map((para) => {
        const uniqueCitations = Array.from(new Set(para.citations || []));
        const page = resolveCitationsPage(uniqueCitations);
        if (page !== null) pageSet.add(page);
        const hasCjk = countScripts(para.text);
        if (hasCjk) {
          cjkPagesMap.set(page, (cjkPagesMap.get(page) ?? 0) + 1);
        }
        return {
          key: nextParaKey(
            `${sectionKey}:${para.citations?.[0] ?? ""}:${para.text.slice(0, 64)}`,
          ),
          text: para.text,
          uniqueCitations,
          page,
          hasCjk,
        };
      }),
    };
  });

  const sourceTables = (draftData.source_tables ?? []).map((tbl) => {
    const tableKey = nextTableKey(tbl.citation || "table");
    const nextRowKey = createUniqueKeyTracker();
    const page = citationIndexMap.get(tbl.citation)?.page ?? null;
    if (page !== null) pageSet.add(page);
    let tableHasCjk = false;
    const rows = (tbl.table?.rows ?? []).map((row) => {
      const rowKey = nextRowKey(
        `${tableKey}:${row.map((cell) => cell.text).join("|")}`,
      );
      const nextCellKey = createUniqueKeyTracker();
      return {
        key: rowKey,
        cells: row.map((cell) => {
          const cellHasCjk = countScripts(cell.text);
          if (cellHasCjk) tableHasCjk = true;
          return {
            ...cell,
            hasCjk: cellHasCjk,
            key: nextCellKey(
              `${rowKey}:${cell.text}:${cell.row_span}:${cell.col_span}`,
            ),
          };
        }),
      };
    });
    if (tableHasCjk) {
      cjkPagesMap.set(page, (cjkPagesMap.get(page) ?? 0) + 1);
    }
    return {
      key: tableKey,
      citation: tbl.citation,
      page,
      hasCjk: tableHasCjk,
      rows,
    };
  });

  const isForeignCjkDoc =
    cjkPagesMap.size > 0 &&
    totalLatin >= 20 &&
    (totalCjk === 0 || totalCjk / (totalLatin + totalCjk) < 0.08);
  const foreignCjkPages = isForeignCjkDoc
    ? Array.from(cjkPagesMap.entries())
        .map(([page, count]) => ({ page, count }))
        .sort((a, b) => (a.page ?? 999999) - (b.page ?? 999999))
    : [];
  const foreignCjkCount = foreignCjkPages.reduce(
    (sum, item) => sum + item.count,
    0,
  );

  return {
    unknowns: (draftData.unknowns ?? []).map((text) => ({
      key: nextUnknownKey(text),
      text,
    })),
    sections,
    sourceTables,
    pages: Array.from(pageSet).sort((a, b) => a - b),
    isForeignCjkDoc,
    foreignCjkPages,
    foreignCjkCount,
  };
}

export type RenderedDraft = NonNullable<ReturnType<typeof buildRenderedDraft>>;
