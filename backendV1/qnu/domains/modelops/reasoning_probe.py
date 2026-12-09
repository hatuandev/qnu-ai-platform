"""Safe capability probe to detect and verify reasoning/thinking disable parameters."""

from __future__ import annotations

from dataclasses import dataclass

from qnu.adapters.providers.openai_compatible import (
    OpenAICompatibleChatModel,
    normalize_protocol,
    resolve_cloudflare_endpoint,
)
from qnu.domains.modelops.reasoning import ReasoningDirective, ReasoningPolicy
from qnu.ports.chat_model import ChatMessage, ChatRequest


@dataclass(frozen=True, slots=True)
class _Candidate:
    mode: str
    parameter: str
    value: bool | str
    level: str


_OFF_CANDIDATES: tuple[_Candidate, ...] = (
    _Candidate("effort", "reasoning_effort", "none", "off"),
    _Candidate("effort", "reasoning_effort", "minimal", "off"),
    _Candidate("chat_template_kwarg", "enable_thinking", False, "off"),
    _Candidate("toggle", "enable_thinking", False, "off"),
)

_LOW_CANDIDATES_BY_MODE: dict[tuple[str, str], _Candidate] = {
    ("effort", "reasoning_effort"): _Candidate("effort", "reasoning_effort", "low", "low"),
    ("chat_template_kwarg", "enable_thinking"): _Candidate(
        "chat_template_kwarg", "enable_thinking", True, "low"
    ),
    ("toggle", "enable_thinking"): _Candidate("toggle", "enable_thinking", True, "low"),
}


async def _try_probe(
    adapter: OpenAICompatibleChatModel,
    *,
    endpoint: str,
    model_name: str,
    api_key: str | None,
    protocol: str,
    timeout_seconds: float,
    candidate: _Candidate,
) -> bool:
    directive = ReasoningDirective(
        mode=candidate.mode,
        parameter=candidate.parameter,
        value=candidate.value,
        level=candidate.level,
        policy_sha256="probe",
    )
    req = ChatRequest(
        endpoint=endpoint,
        model=model_name,
        max_output_tokens=64,
        timeout_seconds=timeout_seconds,
        api_key=api_key,
        json_mode=False,
        reasoning=directive,
        protocol=protocol,
    )
    try:
        res = await adapter.complete([ChatMessage("user", "1+1=?")], req)
        return bool((res.content or "").strip())
    except Exception:
        return False


async def probe_reasoning_policy(
    *,
    endpoint: str,
    model_name: str,
    api_key: str | None,
    protocol: str = "openai_compatible",
    timeout_seconds: float = 10.0,
    client: OpenAICompatibleChatModel | None = None,
) -> ReasoningPolicy:
    """Probe verified parameters to disable/minimize model thinking without guessing."""
    adapter = client or OpenAICompatibleChatModel()
    resolved_endpoint, resolved_key = resolve_cloudflare_endpoint(endpoint, api_key)
    proto = normalize_protocol(protocol)

    off_winner: _Candidate | None = None
    for cand in _OFF_CANDIDATES:
        if await _try_probe(
            adapter,
            endpoint=resolved_endpoint,
            model_name=model_name,
            api_key=resolved_key,
            protocol=proto,
            timeout_seconds=timeout_seconds,
            candidate=cand,
        ):
            off_winner = cand
            break

    if off_winner is not None:
        low_cand = _LOW_CANDIDATES_BY_MODE.get((off_winner.mode, off_winner.parameter))
        low_value: bool | str | None = None
        if low_cand is not None and await _try_probe(
            adapter,
            endpoint=resolved_endpoint,
            model_name=model_name,
            api_key=resolved_key,
            protocol=proto,
            timeout_seconds=timeout_seconds,
            candidate=low_cand,
        ):
            low_value = low_cand.value
        return ReasoningPolicy(
            mode=off_winner.mode,  # type: ignore[arg-type]
            parameter=off_winner.parameter,
            off_value=off_winner.value,
            low_value=low_value,
            level="off",
            verified=True,
            note=f"Live-probed {off_winner.parameter}={off_winner.value!r} ({off_winner.mode}).",
        )

    low_only = _LOW_CANDIDATES_BY_MODE[("effort", "reasoning_effort")]
    if await _try_probe(
        adapter,
        endpoint=resolved_endpoint,
        model_name=model_name,
        api_key=resolved_key,
        protocol=proto,
        timeout_seconds=timeout_seconds,
        candidate=low_only,
    ):
        return ReasoningPolicy(
            mode="effort",
            parameter="reasoning_effort",
            off_value="low",
            low_value="low",
            level="low",
            verified=True,
            note="Live-probed reasoning_effort='low' as minimum supported thinking level.",
        )

    return ReasoningPolicy(mode="server_default")
