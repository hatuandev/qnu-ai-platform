import { Cpu, ScanText, Server, Zap } from "lucide-react";
import type {
  Capability,
  Connection,
  ConnectionFamily,
} from "@/api/modelops/types";
import { type EngineProtocolId, normalizeEngineProtocol } from "./constants";

export type ProviderBrandId =
  | "cloudflare"
  | "gemini"
  | "openrouter"
  | "nvidia"
  | "mistral"
  | "openai"
  | "anthropic"
  | "ollama"
  | "vllm"
  | "llama_cpp"
  | "mineru"
  | "custom";

export type BuiltInProviderPreset = {
  id:
    | "cloudflare"
    | "gemini"
    | "openrouter"
    | "nvidia"
    | "mineru"
    | "openai"
    | "anthropic";
  name: string;
  shortLabel: string;
  family: ConnectionFamily;
  apiType: EngineProtocolId;
  defaultUrl: string;
  urlHostMatch: string;
  requiresAccountId?: boolean;
  getKeyUrl: string;
  bannerText: string;
  keyPlaceholder: string;
  keyHint: string;
  supportedCapabilities: readonly Capability[];
  suggestedModelsByCapability: Partial<Record<Capability, readonly string[]>>;
};

export const BUILT_IN_PROVIDERS: readonly BuiltInProviderPreset[] = [
  {
    id: "cloudflare",
    name: "Cloudflare Workers AI",
    shortLabel: "Cloudflare",
    family: "openai",
    apiType: "openai_compatible",
    defaultUrl:
      "https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/v1",
    urlHostMatch: "api.cloudflare.com",
    requiresAccountId: true,
    getKeyUrl: "https://dash.cloudflare.com/profile/api-tokens",
    bannerText:
      "Workers AI miễn phí — cần Cloudflare Account ID và API Token (có thể thêm nhiều tài khoản để xoay vòng).",
    keyPlaceholder: "Cloudflare API Token (Workers AI)",
    keyHint: "Tạo tại Cloudflare Dashboard → My Profile → API Tokens.",
    supportedCapabilities: ["chat", "embedding", "rerank", "ocr"],
    suggestedModelsByCapability: {
      chat: [
        "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        "@cf/qwen/qwen2.5-coder-32b-instruct",
        "@cf/deepseek-ai/deepseek-r1-distill-qwen-32b",
        "@cf/mistralai/mistral-small-3.1-24b-instruct",
        "@cf/meta/llama-3.1-8b-instruct-fast",
        "@cf/meta/llama-3.2-3b-instruct",
        "@cf/qwen/qwq-32b",
      ],
      embedding: [
        "@cf/baai/bge-m3",
        "@cf/baai/bge-large-en-v1.5",
        "@cf/baai/bge-base-en-v1.5",
      ],
      rerank: ["@cf/baai/bge-reranker-base"],
      ocr: ["@cf/moondream/moondream3.1-9B-A2B"],
    },
  },
  {
    id: "gemini",
    name: "Google Gemini",
    shortLabel: "Gemini",
    family: "gemini",
    apiType: "openai_compatible",
    defaultUrl: "https://generativelanguage.googleapis.com/v1beta/openai",
    urlHostMatch: "generativelanguage.googleapis.com",
    getKeyUrl: "https://aistudio.google.com/apikey",
    bannerText:
      "Google AI Studio miễn phí — hỗ trợ nhiều API Key xoay vòng tự động qua chuẩn OpenAI Compatible.",
    keyPlaceholder: "AIza...",
    keyHint: "Tạo khóa miễn phí tại Google AI Studio.",
    supportedCapabilities: ["chat", "embedding", "ocr"],
    suggestedModelsByCapability: {
      chat: [
        "gemini-3-flash-preview",
        "gemini-4-hydrogen",
        "gemini-flash-lite-latest",
        "gemini-3.1-flash-lite-preview",
        "gemini-3.5-flash-lite",
      ],
      embedding: [
        "gemini-embedding-001",
        "gemini-embedding-2",
        "gemini-embedding-2-preview",
      ],
      ocr: ["gemini-3-flash-preview", "gemini-flash-lite-latest"],
    },
  },
  {
    id: "openrouter",
    name: "OpenRouter",
    shortLabel: "OpenRouter",
    family: "openai",
    apiType: "openai_compatible",
    defaultUrl: "https://openrouter.ai/api/v1",
    urlHostMatch: "openrouter.ai",
    getKeyUrl: "https://openrouter.ai/settings/keys",
    bannerText:
      "OpenRouter cung cấp nhiều model miễn phí (:free) — thêm nhiều API Key để tăng hạn mức xoay vòng.",
    keyPlaceholder: "sk-or-v1-...",
    keyHint: "Hỗ trợ nhiều model :free tại openrouter.ai/keys.",
    supportedCapabilities: ["chat", "ocr"],
    suggestedModelsByCapability: {
      chat: [
        "meta-llama/llama-3.3-70b-instruct:free",
        "qwen/qwen3-32b:free",
        "deepseek/deepseek-r1:free",
        "google/gemma-3-27b-it:free",
        "mistralai/mistral-small-3.1-24b-instruct:free",
      ],
      ocr: ["google/gemma-3-27b-it:free", "qwen/qwen2.5-vl-72b-instruct:free"],
    },
  },
  {
    id: "nvidia",
    name: "NVIDIA NIM",
    shortLabel: "NVIDIA",
    family: "openai",
    apiType: "openai_compatible",
    defaultUrl: "https://integrate.api.nvidia.com/v1",
    urlHostMatch: "integrate.api.nvidia.com",
    getKeyUrl: "https://build.nvidia.com/settings/api-keys",
    bannerText:
      "NVIDIA NIM miễn phí cho nhà phát triển — hỗ trợ nhiều API Key (nvapi-...) xoay vòng trên cùng 1 điểm kết nối.",
    keyPlaceholder: "nvapi-...",
    keyHint: "Tạo khóa miễn phí tại build.nvidia.com.",
    supportedCapabilities: ["chat", "embedding", "rerank", "ocr"],
    suggestedModelsByCapability: {
      chat: [
        "meta/llama-3.3-70b-instruct",
        "qwen/qwen2.5-72b-instruct",
        "deepseek-ai/deepseek-r1",
        "mistralai/mistral-small-3.1-24b-instruct",
      ],
      embedding: [
        "baai/bge-m3",
        "nvidia/llama-3.2-nv-embedqa-1b-v2",
        "nvidia/nv-embedqa-e5-v5",
      ],
      rerank: [
        "nvidia/llama-3.2-nv-rerankqa-1b-v2",
        "nvidia/nv-rerankqa-mistral-4b-v3",
      ],
      ocr: [
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        "nvidia/nemotron-3.5-super-vl-120b-a12b",
      ],
    },
  },
  {
    id: "mineru",
    name: "MinerU Cloud",
    shortLabel: "MinerU",
    family: "openai",
    apiType: "mineru",
    defaultUrl: "https://mineru.net/api/v4",
    urlHostMatch: "mineru.net",
    getKeyUrl: "https://mineru.net/apiManage/token",
    bannerText:
      "MinerU Cloud OCR — bóc tách PDF, bảng biểu và công thức toán với nhiều API Token xoay vòng. Chỉ dùng cho tài liệu công khai.",
    keyPlaceholder: "sk-...",
    keyHint: "Tạo API Token tại mineru.net/apiManage/token.",
    supportedCapabilities: ["ocr"],
    suggestedModelsByCapability: {
      ocr: ["vlm", "pipeline"],
    },
  },
  {
    id: "openai",
    name: "OpenAI",
    shortLabel: "OpenAI",
    family: "openai",
    apiType: "openai_compatible",
    defaultUrl: "https://api.openai.com/v1",
    urlHostMatch: "api.openai.com",
    getKeyUrl: "https://platform.openai.com/api-keys",
    bannerText:
      "OpenAI API chính thức — hỗ trợ nhiều API Key (sk-...) xoay vòng tự động cho các mô hình GPT và Embedding.",
    keyPlaceholder: "sk-proj-...",
    keyHint: "Tạo khóa tại platform.openai.com/api-keys.",
    supportedCapabilities: ["chat", "embedding", "ocr"],
    suggestedModelsByCapability: {
      chat: ["gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4.1-mini", "o3-mini"],
      embedding: ["text-embedding-3-small", "text-embedding-3-large"],
      ocr: ["gpt-4o", "gpt-4.1", "gpt-4o-mini"],
    },
  },
  {
    id: "anthropic",
    name: "Anthropic Claude",
    shortLabel: "Claude",
    family: "anthropic",
    apiType: "openai_compatible",
    defaultUrl: "https://api.anthropic.com/v1",
    urlHostMatch: "api.anthropic.com",
    getKeyUrl: "https://console.anthropic.com/settings/keys",
    bannerText:
      "Anthropic Claude API chính thức — hỗ trợ nhiều API Key (sk-ant-...) xoay vòng qua endpoint tương thích OpenAI.",
    keyPlaceholder: "sk-ant-api03-...",
    keyHint: "Tạo khóa tại console.anthropic.com/settings/keys.",
    supportedCapabilities: ["chat", "ocr"],
    suggestedModelsByCapability: {
      chat: [
        "claude-sonnet-4-5",
        "claude-opus-4-1",
        "claude-3-7-sonnet-latest",
        "claude-3-5-sonnet-latest",
        "claude-3-5-haiku-latest",
      ],
      ocr: ["claude-sonnet-4-5", "claude-3-7-sonnet-latest"],
    },
  },
];

export function getBuiltInProvidersForSection(
  section: Capability,
): readonly BuiltInProviderPreset[] {
  return BUILT_IN_PROVIDERS.filter((preset) =>
    preset.supportedCapabilities.includes(section),
  );
}

export function getBuiltInSuggestedModels(
  preset: BuiltInProviderPreset | null,
  capability: Capability,
): readonly string[] {
  if (!preset) return [];
  return preset.suggestedModelsByCapability[capability] ?? [];
}

const NON_CHAT_MODEL_PATTERN =
  /(embed|rerank|imagen|veo|tts|audio|transcribe|live|aqa|robotics|computer-use|deep-research|whisper|stable-diffusion|flux|melotts|deepgram|-image($|-))/i;

const VLM_OCR_MODEL_PATTERN =
  /(ocr|mineru|moondream|gemini|qwen[^/]*vl|llama[^/]*vision|nemotron[^/]*(?:omni|vl)|pixtral|internvl|gpt-4o|gpt-4\.1|gpt-5|gpt-6|claude|glm[^/]*v|gemma[^/]*3|kimi[^/]*vl)/i;

/**
 * Filter discovered model IDs so Chat, Embedding, Rerank and OCR sections stay
 * cleanly separated when browsing or quick-importing from `/models`.
 */
export function matchesModelCapability(
  modelId: string,
  capability: Capability,
): boolean {
  const id = modelId.trim().toLowerCase();
  if (!id) return false;
  if (capability === "rerank") {
    return id.includes("rerank");
  }
  if (capability === "embedding") {
    return (
      !id.includes("rerank") &&
      (id.includes("embed") || /bge-(m3|large|base|small)/i.test(id))
    );
  }
  if (capability === "ocr") {
    return !NON_CHAT_MODEL_PATTERN.test(id) && VLM_OCR_MODEL_PATTERN.test(id);
  }
  return !NON_CHAT_MODEL_PATTERN.test(id);
}

export function getBuiltInConnectionName(
  preset: BuiltInProviderPreset,
  section: Capability,
): string {
  if (section === "embedding") return `${preset.name} (Embedding)`;
  if (section === "rerank") return `${preset.name} (Reranker)`;
  if (section === "ocr") return `${preset.name} (OCR)`;
  return preset.name;
}

export function buildCloudflareAiUrl(accountId: string): string {
  const cleaned = accountId.trim();
  return `https://api.cloudflare.com/client/v4/accounts/${cleaned || "{ACCOUNT_ID}"}/ai/v1`;
}

export function extractCloudflareAccountId(baseUrl: string): string {
  const match = baseUrl.match(/\/accounts\/([^/]+)\/ai\/v1/i);
  if (!match || match[1] === "{ACCOUNT_ID}") return "";
  return match[1];
}

export function matchBuiltInPreset(
  conn: Pick<Connection, "base_url" | "family" | "name">,
): BuiltInProviderPreset | null {
  const url = (conn.base_url || "").toLowerCase();
  for (const preset of BUILT_IN_PROVIDERS) {
    if (url.includes(preset.urlHostMatch)) return preset;
  }
  if (conn.family === "gemini") {
    return BUILT_IN_PROVIDERS.find((p) => p.id === "gemini") ?? null;
  }
  if (conn.family === "anthropic") {
    return BUILT_IN_PROVIDERS.find((p) => p.id === "anthropic") ?? null;
  }
  return null;
}

export function detectProviderBrand(
  conn: Pick<
    Connection,
    "base_url" | "family" | "api_type" | "provider_type" | "name"
  >,
): ProviderBrandId {
  const preset = matchBuiltInPreset(conn);
  if (preset) return preset.id;

  const url = (conn.base_url || "").toLowerCase();
  if (url.includes("api.openai.com")) return "openai";
  if (url.includes("api.anthropic.com") || conn.family === "anthropic") {
    return "anthropic";
  }

  const proto = normalizeEngineProtocol(conn.api_type, conn.provider_type);
  if (proto === "ollama") return "ollama";
  if (proto === "vllm" || proto === "sglang") return "vllm";
  if (proto === "llama_cpp") return "llama_cpp";
  if (proto === "mineru") return "mineru";
  if (proto === "mistral") return "mistral";
  return "custom";
}

export function ProviderBrandIcon({
  brand,
  size = 20,
  className,
}: {
  brand: ProviderBrandId;
  size?: number;
  className?: string;
}) {
  switch (brand) {
    case "cloudflare":
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          aria-hidden="true"
          className={className}
        >
          <path
            d="M16.51 15.88l.63-2.16c.14-.48.08-.92-.16-1.24-.22-.29-.59-.46-1.03-.48l-8.43-.11a.18.18 0 0 1-.14-.07.19.19 0 0 1-.02-.16c.04-.11.15-.19.27-.2l8.51-.11c1.01-.05 2.11-.87 2.49-1.87l.48-1.27c.02-.06.03-.12.01-.18A5.46 5.46 0 0 0 8.81 7.36a2.47 2.47 0 0 0-3.42 2.48 3.55 3.55 0 0 0-3.39 3.54c0 .31.04.62.12.91.03.11.13.19.25.19h13.84c.14 0 .26-.09.3-.23v-.37z"
            fill="#F38020"
          />
          <path
            d="M19.63 9.75l-.24-.01a.19.19 0 0 0-.18.13l-.33 1.15c-.14.48-.08.92.16 1.24.22.29.59.46 1.03.48l1.79.11c.06 0 .11.03.14.07.03.05.04.11.02.16-.04.11-.15.19-.27.2l-1.86.11c-1.02.05-2.11.87-2.49 1.87l-.14.36c-.03.07.02.15.1.15h6.41c.08 0 .15-.05.17-.13.11-.41.17-.85.17-1.3 0-2.54-2.01-4.59-4.48-4.59z"
            fill="#FAAE40"
          />
        </svg>
      );
    case "gemini":
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          aria-hidden="true"
          className={className}
        >
          <defs>
            <linearGradient
              id="qnu-gemini-grad"
              x1="2"
              y1="2"
              x2="22"
              y2="22"
              gradientUnits="userSpaceOnUse"
            >
              <stop offset="0%" stopColor="#4285F4" />
              <stop offset="55%" stopColor="#9B72CB" />
              <stop offset="100%" stopColor="#D96570" />
            </linearGradient>
          </defs>
          <path
            d="M12 2C12.3 7.4 16.6 11.7 22 12C16.6 12.3 12.3 16.6 12 22C11.7 16.6 7.4 12.3 2 12C7.4 11.7 11.7 7.4 12 2Z"
            fill="url(#qnu-gemini-grad)"
          />
        </svg>
      );
    case "openrouter":
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          aria-hidden="true"
          className={className}
        >
          <path
            d="M4 12h5.5l4-5.5H20M20 6.5l-2.5-2.5M20 6.5L17.5 9M9.5 12l4 5.5H20M20 17.5L17.5 15M20 17.5L17.5 20"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );
    case "nvidia":
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          aria-hidden="true"
          className={className}
        >
          <rect width="24" height="24" rx="5" fill="#76B900" />
          <path
            d="M10.2 8.2C13.6 8.2 16.5 10.3 17.8 12.2C16.6 14 14 15.8 10.6 15.8C8.4 15.8 6.5 14.5 5.6 12.6C6.7 10.8 8.3 9.7 10.3 9.7C12.1 9.7 13.4 10.6 14.1 11.9C13.3 12.9 12.1 13.7 10.5 13.7C9.3 13.7 8.4 13 8 12.2C8.6 11.5 9.5 11.1 10.4 11.1C11.1 11.1 11.7 11.4 12.1 11.9L13.1 11.2C12.4 10.2 11.4 9.7 10.2 9.7"
            stroke="#FFFFFF"
            strokeWidth="1.6"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );
    case "mistral":
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          aria-hidden="true"
          className={className}
        >
          <path d="M3 4h3.6v3.6H3V4Zm14.4 0H21v3.6h-3.6V4Z" fill="#FFD800" />
          <path
            d="M3 7.6h7.2v3.6H3V7.6Zm10.8 0H21v3.6h-7.2V7.6Z"
            fill="#FFAF00"
          />
          <path d="M3 11.2h18v3.6H3v-3.6Z" fill="#FF8205" />
          <path
            d="M3 14.8h3.6v3.6H3v-3.6Zm7.2 0h3.6v3.6h-3.6v-3.6Zm7.2 0H21v3.6h-3.6v-3.6Z"
            fill="#FA500F"
          />
          <path
            d="M3 18.4h7.2V22H3v-3.6Zm10.8 0H21V22h-7.2v-3.6Z"
            fill="#E10500"
          />
        </svg>
      );
    case "openai":
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          aria-hidden="true"
          className={className}
        >
          <circle
            cx="12"
            cy="12"
            r="8.5"
            stroke="currentColor"
            strokeWidth="1.75"
          />
          <path
            d="M12 3.5v17M4.6 7.8l14.8 8.4M19.4 7.8L4.6 16.2"
            stroke="currentColor"
            strokeWidth="1.4"
            strokeLinecap="round"
          />
        </svg>
      );
    case "anthropic":
      return (
        <span
          className="font-bold tracking-tighter leading-none"
          style={{ fontSize: Math.max(12, size - 6) }}
        >
          A\
        </span>
      );
    case "vllm":
      return <Zap className={className ?? "size-5"} />;
    case "ollama":
    case "llama_cpp":
      return <Cpu className={className ?? "size-5"} />;
    case "mineru":
      return <ScanText className={className ?? "size-5"} />;
    default:
      return <Server className={className ?? "size-5"} />;
  }
}
