"""Executable protocol metadata shared with the admin UI, not model marketing claims."""

from pydantic import BaseModel


class ProviderTransport(BaseModel):
    provider_type: str
    label: str
    protocols: dict[str, str]
    discovery: bool
    structured_output: str = "not_supported"
    streaming: bool = False
    responses_api: bool = False
    tools: bool = False
    image_input: list[str] = []
    multi_item_input: list[str] = []
    metadata_basis: str = "adapter_contract"


TRANSPORTS = (
    ProviderTransport(
        provider_type="vllm",
        label="vLLM",
        protocols={
            "chat": "chat_completions",
            "embedding": "openai_dense",
            "rerank": "rerank",
            "ocr": "nemotron_chat_completions",
        },
        discovery=True,
        streaming=True,
        image_input=["ocr_png"],
        multi_item_input=["embedding", "rerank"],
        structured_output="json_schema_guided",
    ),
    ProviderTransport(
        provider_type="sglang",
        label="SGLang",
        protocols={
            "chat": "chat_completions",
            "embedding": "openai_dense",
            "rerank": "rerank",
            "ocr": "nemotron_chat_completions",
        },
        discovery=True,
        streaming=True,
        image_input=["ocr_png"],
        multi_item_input=["embedding", "rerank"],
        structured_output="json_schema_guided",
    ),
    ProviderTransport(
        provider_type="llama_cpp",
        label="llama.cpp (llama-server)",
        protocols={
            "chat": "chat_completions",
            "embedding": "openai_dense",
            "rerank": "rerank",
        },
        discovery=True,
        streaming=True,
        multi_item_input=["embedding", "rerank"],
        structured_output="json_schema_gbnf",
    ),
    ProviderTransport(
        provider_type="ollama",
        label="Ollama",
        protocols={"chat": "chat_completions"},
        discovery=True,
        streaming=True,
        structured_output="json_schema_native",
    ),
    ProviderTransport(
        provider_type="openai_compatible",
        label="OpenAI compatible",
        protocols={
            "chat": "chat_completions",
            "embedding": "openai_dense",
            "rerank": "rerank",
            "ocr": "nemotron_chat_completions",
        },
        discovery=True,
        streaming=True,
        image_input=["ocr_png"],
        multi_item_input=["embedding", "rerank"],
        structured_output="request_supported_provider_unverified",
    ),
    ProviderTransport(
        provider_type="mineru",
        label="MinerU PDF OCR",
        protocols={"ocr": "mineru_tasks"},
        discovery=False,
        multi_item_input=["ocr_pdf_pages"],
    ),
    ProviderTransport(
        provider_type="mistral",
        label="Mistral OCR",
        protocols={"ocr": "mistral_ocr"},
        discovery=True,
        image_input=["ocr_png"],
        multi_item_input=["ocr_pdf_pages"],
    ),
    ProviderTransport(
        provider_type="local",
        label="Local / vLLM",
        protocols={
            "chat": "chat_completions",
            "embedding": "openai_dense",
            "rerank": "rerank",
            "ocr": "nemotron_chat_completions",
        },
        discovery=True,
        streaming=True,
        image_input=["ocr_png"],
        multi_item_input=["embedding", "rerank"],
        structured_output="json_schema_guided",
    ),
    ProviderTransport(
        provider_type="llamacpp",
        label="llama.cpp",
        protocols={"chat": "chat_completions"},
        discovery=True,
        streaming=True,
        structured_output="json_schema_gbnf",
    ),
    ProviderTransport(
        provider_type="gemini", label="Gemini (chưa có adapter)", protocols={}, discovery=False
    ),
)


def transport_for(provider_type: str) -> ProviderTransport:
    normalized = "llama_cpp" if provider_type == "llama-cpp" else provider_type
    for item in TRANSPORTS:
        if item.provider_type == normalized:
            return item
    return next(item for item in TRANSPORTS if item.provider_type == "openai_compatible")
