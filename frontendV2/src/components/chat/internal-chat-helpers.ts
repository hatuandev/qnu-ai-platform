import type { Conversation, ConversationTurn } from "@/api/conversations";

export const DRAFT_VALUE = "__draft__";
export const DEFAULT_MODEL_VALUE = "__default__";
const MODEL_OVERRIDE_STORAGE_KEY = "qnu.chat.modelOverrides.v1";

export const FALLBACK_STARTER_PROMPTS = [
  "Trong kho tri thức hiện có những văn bản, quyết định nào đang được áp dụng?",
  "Tóm tắt các quy định quan trọng nhất liên quan đến lĩnh vực của trợ lý này.",
];

export const STREAM_STAGE_LABEL: Record<string, string> = {
  retrieval: "Đang tìm kiếm tài liệu & xếp hạng nguồn...",
  context: "Đang mở rộng ngữ cảnh & đối soát bảng biểu...",
  generation: "Đang tạo câu trả lời...",
  appeal: "Đang rà soát & đối chiếu lại bằng chứng...",
  validation: "Đang đối soát dẫn chứng & hoàn tất...",
  verification: "Đang kiểm chứng căn cứ câu trả lời...",
};

export function readStoredModelOverrides(): Record<string, string> {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.localStorage.getItem(MODEL_OVERRIDE_STORAGE_KEY);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return {};
    }
    return Object.fromEntries(
      Object.entries(parsed).filter(
        (entry): entry is [string, string] =>
          typeof entry[0] === "string" &&
          typeof entry[1] === "string" &&
          entry[1].trim().length > 0,
      ),
    );
  } catch {
    return {};
  }
}

export function writeStoredModelOverrides(map: Record<string, string>): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(
      MODEL_OVERRIDE_STORAGE_KEY,
      JSON.stringify(map),
    );
  } catch {
    // Ignore storage quota or private browsing errors.
  }
}

export function formatRelativeDay(isoString: string): string {
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return "";
  const now = new Date();
  const isSameDay =
    date.getDate() === now.getDate() &&
    date.getMonth() === now.getMonth() &&
    date.getFullYear() === now.getFullYear();
  if (isSameDay) {
    return date.toLocaleTimeString("vi-VN", {
      hour: "2-digit",
      minute: "2-digit",
    });
  }
  return date.toLocaleDateString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
  });
}

export function formatTime(isoString: string): string {
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString("vi-VN", {
    hour: "2-digit",
    minute: "2-digit",
  });
}

export interface ConversationDateGroup {
  key: string;
  label: string;
  items: Conversation[];
}

export function groupConversationsByDate(
  conversations: readonly Conversation[],
  now: Date = new Date(),
): ConversationDateGroup[] {
  const startOfToday = new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate(),
  ).getTime();
  const msPerDay = 24 * 60 * 60 * 1000;
  const startOfYesterday = startOfToday - msPerDay;
  const startOfLast7Days = startOfToday - 6 * msPerDay;

  const buckets: Record<string, ConversationDateGroup> = {
    today: { key: "today", label: "Hôm nay", items: [] },
    yesterday: { key: "yesterday", label: "Hôm qua", items: [] },
    last7: { key: "last7", label: "7 ngày qua", items: [] },
    older: { key: "older", label: "Trước đó", items: [] },
  };

  for (const conv of conversations) {
    const raw = conv.updated_at || conv.created_at;
    const ts = raw ? new Date(raw).getTime() : Number.NaN;
    if (Number.isNaN(ts)) {
      buckets.older.items.push(conv);
    } else if (ts >= startOfToday) {
      buckets.today.items.push(conv);
    } else if (ts >= startOfYesterday) {
      buckets.yesterday.items.push(conv);
    } else if (ts >= startOfLast7Days) {
      buckets.last7.items.push(conv);
    } else {
      buckets.older.items.push(conv);
    }
  }

  return [
    buckets.today,
    buckets.yesterday,
    buckets.last7,
    buckets.older,
  ].filter((group) => group.items.length > 0);
}

export function turnAnswerText(turn: ConversationTurn): string | null {
  if (!turn.result) return null;
  if (turn.result.status === "direct_reply") {
    const ans = turn.result.answer?.trim();
    return ans && ans !== "{}" ? ans : null;
  }
  const text =
    turn.result.statements.length > 0
      ? turn.result.statements.map((statement) => statement.text).join("\n")
      : (turn.result.answer ?? "");
  const trimmed = text.trim();
  return trimmed && trimmed !== "{}" ? trimmed : null;
}
