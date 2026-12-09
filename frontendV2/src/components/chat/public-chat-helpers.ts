import { ApiProblemError } from "@/api/client";
import type { PublicCitation, PublicDocumentDraft } from "@/api/publications";

export type PublicMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  citations?: PublicCitation[];
  tone?: "normal" | "insufficient" | "error";
  documentDraft?: PublicDocumentDraft | null;
};

export type StoredThread = {
  id: string;
  title: string;
  updatedAt: number;
  messages: PublicMessage[];
};

export const MAX_STORED_THREADS = 20;
// Exactly 3 visible lines at text-sm leading-6 (24px * 3) + py-2 (16px) = 88px
export const COMPOSER_MAX_HEIGHT_PX = 88;

export const STREAM_STAGE_LABELS: Record<string, string> = {
  retrieval: "Đang tìm thông tin trong tài liệu...",
  context: "Đang tổng hợp tài liệu liên quan...",
  rerank: "Đang chọn lọc dẫn chứng phù hợp...",
  generation: "Đang soạn câu trả lời...",
  validation: "Đang kiểm tra độ chính xác...",
  verification: "Đang kiểm tra độ chính xác...",
  appeal: "Đang đối chiếu bổ sung tài liệu...",
};

function threadsStorageKey(slug: string): string {
  return `qnu_public_chat_threads_v1:${slug}`;
}

export function loadStoredThreads(slug: string): StoredThread[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.localStorage.getItem(threadsStorageKey(slug));
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter(
        (item): item is StoredThread =>
          Boolean(item) &&
          typeof item === "object" &&
          typeof (item as Record<string, unknown>).id === "string" &&
          typeof (item as Record<string, unknown>).title === "string" &&
          typeof (item as Record<string, unknown>).updatedAt === "number" &&
          Array.isArray((item as Record<string, unknown>).messages),
      )
      .slice(0, MAX_STORED_THREADS);
  } catch {
    return [];
  }
}

export function saveStoredThreads(slug: string, threads: StoredThread[]): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(
      threadsStorageKey(slug),
      JSON.stringify(threads.slice(0, MAX_STORED_THREADS)),
    );
  } catch {
    // Ignore storage quota / private mode errors
  }
}

export function newMessageId(): string {
  return crypto.randomUUID();
}

export function turnErrorMessage(err: unknown): string {
  if (err instanceof ApiProblemError) {
    if (err.code === "public_chat_session_expired") {
      return "Phiên trò chuyện đã hết hạn. Hãy gửi lại câu hỏi để mở phiên mới.";
    }
    if (err.code === "public_chat_session_limit") {
      return "Bạn đã dùng hết số lượt hỏi của phiên này. Bấm Phiên mới để bắt đầu lại.";
    }
    if (err.code === "public_chat_rate_limited") {
      return "Bạn thao tác hơi nhanh. Vui lòng đợi ít phút rồi thử lại.";
    }
    if (err.code === "public_chat_budget_exhausted") {
      return "Trợ lý đã chạm giới hạn phục vụ trong ngày. Vui lòng quay lại sau.";
    }
    if (err.code === "public_chatbot_unavailable") {
      return "Trợ lý đang tạm ngưng phục vụ. Vui lòng quay lại sau.";
    }
    if (err.code === "public_chat_bot_detected") {
      return "Yêu cầu không hợp lệ.";
    }
    if (err.code === "public_chat_too_fast") {
      return "Bạn gửi tin quá nhanh. Vui lòng thử lại sau ít giây.";
    }
    if (err.code === "public_chat_model_unavailable") {
      return "Mô hình AI bạn chọn vừa ngừng hiển thị. Hệ thống đã chuyển về mô hình mặc định, bạn hãy gửi lại câu hỏi nhé.";
    }
    if (err.code === "answer_context_budget_exceeded") {
      return "Nội dung liên quan đến câu hỏi quá dài để tổng hợp trong một lượt. Bạn hãy hỏi cụ thể hơn theo từng mục nhé.";
    }
    if (err.status === 0) {
      return "Không kết nối được máy chủ. Vui lòng kiểm tra mạng và thử lại.";
    }
    if (err.status >= 500) {
      return "Trợ lý gặp sự cố khi tạo câu trả lời. Vui lòng thử lại sau ít phút.";
    }
    return err.message;
  }
  return "Không gửi được câu hỏi. Vui lòng thử lại.";
}

export function isRetryable(err: unknown): boolean {
  return (
    err instanceof ApiProblemError &&
    (err.status === 0 ||
      err.status >= 500 ||
      err.code === "public_chat_too_fast" ||
      err.code === "public_chat_session_expired" ||
      err.code === "public_chat_model_unavailable")
  );
}

export function stripPublicCitations(text: string): string {
  return text
    .replace(/[ \t]*\[\d+(?:\s*,\s*\d+)*\]/g, "")
    .replace(/[ \t]+([.,;:!?])/g, "$1")
    .trim();
}

export function getSuggestedPrompts(
  lastQuestion: string,
  lastAnswer: string,
  starterPrompts: string[],
  hasKnowledge: boolean,
): string[] {
  if (!hasKnowledge) {
    return starterPrompts.slice(0, 3);
  }
  const q = lastQuestion.toLowerCase();
  const a = lastAnswer.toLowerCase();

  if (
    q.includes("ngành") ||
    q.includes("tổ hợp") ||
    q.includes("môn") ||
    a.includes("tổ hợp")
  ) {
    return [
      "Chỉ tiêu tuyển sinh của ngành này là bao nhiêu?",
      "Điểm chuẩn trúng tuyển các năm gần nhất?",
      "Hồ sơ và quy trình đăng ký xét tuyển ra sao?",
    ];
  }
  if (
    q.includes("học phí") ||
    q.includes("học bổng") ||
    q.includes("tiền") ||
    a.includes("học phí")
  ) {
    return [
      "Có những chính sách miễn giảm học phí nào?",
      "Điều kiện xét nhận học bổng khuyến khích?",
      "Thời hạn và hình thức nộp học phí của trường?",
    ];
  }
  if (
    q.includes("phương thức") ||
    q.includes("xét tuyển") ||
    a.includes("phương thức")
  ) {
    return [
      "Ngưỡng đảm bảo chất lượng đầu vào (điểm sàn) là bao nhiêu?",
      "Trường có xét học bạ THPT không?",
      "Thời gian nộp hồ sơ xét tuyển sớm là khi nào?",
    ];
  }

  if (starterPrompts.length > 0) {
    return starterPrompts.slice(0, 3);
  }
  return [
    "Trường Đại học Quy Nhơn đào tạo những khối ngành nào?",
    "Thông tin liên hệ Ban Tuyển sinh của trường?",
    "Ký túc xá và cơ sở vật chất dành cho sinh viên?",
  ];
}
