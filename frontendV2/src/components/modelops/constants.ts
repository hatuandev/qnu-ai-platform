import type {
  Capability,
  ConnectionFamily,
  ModelProvider,
} from "@/api/modelops/types";

export const CAPABILITY_SECTION_ROUTES: Record<
  Capability,
  "/modelops" | "/modelops/embedding" | "/modelops/reranker" | "/modelops/ocr"
> = {
  chat: "/modelops",
  embedding: "/modelops/embedding",
  rerank: "/modelops/reranker",
  ocr: "/modelops/ocr",
};

export function isValidCapability(value: unknown): value is Capability {
  return (
    value === "chat" ||
    value === "embedding" ||
    value === "rerank" ||
    value === "ocr"
  );
}

/**
 * Filter registered models on a provider detail page to the active capability
 * section (chat, embedding, rerank, ocr) so mixed connections stay cleanly scoped.
 */
export function filterModelsBySection(
  models: ModelProvider[],
  section?: Capability,
): ModelProvider[] {
  if (!section) return models;
  return models.filter((m) => m.capabilities.includes(section));
}

export type FamilyMeta = {
  id: ConnectionFamily;
  label: string;
  defaultUrl: string;
  prefix: string;
  description: string;
};

export const CONNECTION_FAMILIES: Record<ConnectionFamily, FamilyMeta> = {
  openai: {
    id: "openai",
    label: "OpenAI Compatible",
    defaultUrl: "https://api.openai.com/v1",
    prefix: "openai",
    description:
      "Tương thích chuẩn OpenAI v1 (OpenAI, DeepSeek, Groq, Together, vLLM, Ollama...)",
  },
  gemini: {
    id: "gemini",
    label: "Google Gemini",
    defaultUrl: "https://generativelanguage.googleapis.com/v1beta/openai",
    prefix: "google",
    description: "Google Gemini API qua cổng tương thích OpenAI hoặc Vertex",
  },
  anthropic: {
    id: "anthropic",
    label: "Anthropic Claude",
    defaultUrl: "https://api.anthropic.com/v1",
    prefix: "anthropic",
    description: "Giao thức Anthropic Messages API (Claude 3.5 Sonnet / Haiku)",
  },
  qnu: {
    id: "qnu",
    label: "Server AI QNU",
    defaultUrl: "http://100.105.13.53:8000/v1",
    prefix: "qnu",
    description: "Cụm máy chủ GPU nội bộ trường Đại học Quy Nhơn",
  },
  custom: {
    id: "custom",
    label: "Tùy biến (Custom)",
    defaultUrl: "",
    prefix: "custom",
    description: "Endpoint API máy chủ AI riêng hoặc dịch vụ proxy nội bộ",
  },
};

export type EngineProtocolId =
  | "vllm"
  | "sglang"
  | "llama_cpp"
  | "ollama"
  | "openai_compatible"
  | "mineru"
  | "mistral";

export type EngineProtocolMeta = {
  id: EngineProtocolId;
  label: string;
  shortLabel: string;
  defaultUrl: string;
  structuredOutput: string;
  description: string;
  capabilities: Capability[];
};

export const ENGINE_PROTOCOLS: Record<EngineProtocolId, EngineProtocolMeta> = {
  vllm: {
    id: "vllm",
    label: "vLLM",
    shortLabel: "vLLM",
    defaultUrl: "http://127.0.0.1:8000/v1",
    structuredOutput: "Guided JSON Schema",
    description:
      "Engine GPU hiệu năng cao hỗ trợ Chat, Embedding, Reranker và Guided JSON Schema.",
    capabilities: ["chat", "embedding", "rerank", "ocr"],
  },
  sglang: {
    id: "sglang",
    label: "SGLang",
    shortLabel: "SGLang",
    defaultUrl: "http://127.0.0.1:30000/v1",
    structuredOutput: "Guided JSON Schema",
    description:
      "Engine RadixAttention tối ưu Prefix Cache và Structured Output.",
    capabilities: ["chat", "embedding", "rerank", "ocr"],
  },
  llama_cpp: {
    id: "llama_cpp",
    label: "llama.cpp (llama-server)",
    shortLabel: "llama.cpp",
    defaultUrl: "http://127.0.0.1:8080/v1",
    structuredOutput: "GBNF JSON Schema",
    description:
      "Máy chủ llama-server nội bộ với GBNF JSON Schema nghiêm ngặt và prompt cache.",
    capabilities: ["chat", "embedding", "rerank"],
  },
  ollama: {
    id: "ollama",
    label: "Ollama",
    shortLabel: "Ollama",
    defaultUrl: "http://127.0.0.1:11434/v1",
    structuredOutput: "Native JSON Schema",
    description: "Runtime mô hình cục bộ triển khai nhanh qua OpenAI v1 API.",
    capabilities: ["chat", "embedding"],
  },
  openai_compatible: {
    id: "openai_compatible",
    label: "OpenAI Compatible",
    shortLabel: "OpenAI API",
    defaultUrl: "https://api.openai.com/v1",
    structuredOutput: "JSON Schema / JSON Object",
    description:
      "Endpoint chuẩn OpenAI v1 (OpenAI, DeepSeek, Groq, gateway riêng).",
    capabilities: ["chat", "embedding", "rerank", "ocr"],
  },
  mineru: {
    id: "mineru",
    label: "MinerU PDF OCR",
    shortLabel: "MinerU OCR",
    defaultUrl: "http://127.0.0.1:8004",
    structuredOutput: "Bóc tách bố cục PDF",
    description: "Dịch vụ OCR chuyên dụng cho PDF, bảng biểu và công thức.",
    capabilities: ["ocr"],
  },
  mistral: {
    id: "mistral",
    label: "Mistral OCR",
    shortLabel: "Mistral OCR",
    defaultUrl: "https://api.mistral.ai",
    structuredOutput: "Bóc tách Markdown PDF/Ảnh",
    description:
      "Mistral Document OCR (/v1/files + /v1/ocr) cho PDF và hình ảnh nhiều trang.",
    capabilities: ["ocr"],
  },
};

export function normalizeEngineProtocol(
  apiType?: string | null,
  providerType?: string | null,
): EngineProtocolId {
  const raw = (apiType || providerType || "openai_compatible")
    .trim()
    .toLowerCase()
    .replace("-", "_");
  if (raw === "llamacpp" || raw === "llama_cpp") return "llama_cpp";
  if (raw === "vllm" || raw === "local") return "vllm";
  if (raw === "sglang") return "sglang";
  if (raw === "ollama") return "ollama";
  if (raw === "mineru") return "mineru";
  if (raw === "mistral") return "mistral";
  return "openai_compatible";
}

export const CAPABILITY_LABELS: Record<
  Capability,
  { label: string; description: string; badgeColor: string }
> = {
  chat: {
    label: "Hội thoại (Chat)",
    description: "Hỏi đáp, suy luận, trợ lý AI & sinh câu trả lời RAG",
    badgeColor:
      "bg-emerald-500/10 text-emerald-700 dark:text-emerald-400 border-emerald-500/20",
  },
  embedding: {
    label: "Biểu diễn (Embedding)",
    description:
      "Tạo vector văn bản phục vụ tìm kiếm ngữ nghĩa trong kho tri thức",
    badgeColor:
      "bg-blue-500/10 text-blue-700 dark:text-blue-400 border-blue-500/20",
  },
  rerank: {
    label: "Tái xếp hạng (Rerank)",
    description: "Đánh giá lại độ liên quan của các đoạn trích sau tìm kiếm",
    badgeColor:
      "bg-purple-500/10 text-purple-700 dark:text-purple-400 border-purple-500/20",
  },
  ocr: {
    label: "Bóc tách (OCR)",
    description: "Trích xuất văn bản và cấu trúc bảng từ hình ảnh / PDF scan",
    badgeColor:
      "bg-amber-500/10 text-amber-700 dark:text-amber-400 border-amber-500/20",
  },
};
