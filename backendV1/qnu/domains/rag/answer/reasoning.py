"""IRAC 4-step reasoning extraction and separation for QNU RAG (Slice 4).

Extracts internal reasoning from <phan_tich>...</phan_tich> blocks into structured
trace logs for audit and evaluation, leaving clean, direct answers for end users.
"""

from __future__ import annotations

import re

CLOSED_TAG_RE = re.compile(
    r"<(phan_tich|think)>(.*?)</\1>", re.DOTALL | re.IGNORECASE
)
OPEN_TAG_RE = re.compile(r"<(?:phan_tich|think)>", re.IGNORECASE)
ORPHAN_CLOSE_TAG_RE = re.compile(r"</(?:phan_tich|think)>", re.IGNORECASE)
STRIP_TAGS_RE = re.compile(r"</?(?:phan_tich|think)>", re.IGNORECASE)
JSON_START_RE = re.compile(
    r"(\{\s*\"(?:status|statements|lookups|assessment|message)\"\s*:[\s\S]*\})",
    re.IGNORECASE,
)
CONCLUSION_LINE_RE = re.compile(
    r"(?:^|\n)\s*(?:4[.)]|(?:4\s*\.\s*)?(?:kết\s+luận|conclusion)\b)[^\n]*\n",
    re.IGNORECASE,
)


def split_reasoning_and_answer(raw_output: str) -> tuple[str, str]:
    """Split raw model output into internal IRAC/think reasoning and clean user answer.

    Supports both <phan_tich>...</phan_tich> and <think>...</think> blocks, multiple
    blocks, unclosed opening tags, and orphan closing tags without swallowing the answer.
    """
    if not raw_output:
        return "", ""

    # Case 1: One or more closed <phan_tich>...</phan_tich> / <think>...</think> blocks
    closed_matches = list(CLOSED_TAG_RE.finditer(raw_output))
    if closed_matches:
        internal_reasoning = "\n\n".join(
            m.group(2).strip() for m in closed_matches if m.group(2).strip()
        )
        clean_user_answer = CLOSED_TAG_RE.sub("", raw_output).strip()
        clean_user_answer = STRIP_TAGS_RE.sub("", clean_user_answer).strip()
        return internal_reasoning, clean_user_answer

    # Case 2: Unclosed <phan_tich> or <think> tag (model forgot or truncated closing tag)
    open_match = OPEN_TAG_RE.search(raw_output)
    if open_match:
        after_open = raw_output[open_match.end() :]
        # Check if there is a JSON contract payload (regardless of top-level key order)
        json_match = JSON_START_RE.search(after_open)
        if json_match:
            internal_reasoning = after_open[: json_match.start()].strip()
            clean_user_answer = json_match.group(1).strip()
            return internal_reasoning, clean_user_answer

        # Check if there is an IRAC step 4 (Conclusion) line
        concl_match = CONCLUSION_LINE_RE.search(after_open)
        if concl_match:
            split_pos = concl_match.end()
            internal_reasoning = after_open[:split_pos].strip()
            clean_user_answer = after_open[split_pos:].strip()
            if clean_user_answer:
                return internal_reasoning, clean_user_answer

        # If after_open has double newlines, take the last paragraph/block as user answer
        blocks = [b.strip() for b in after_open.split("\n\n") if b.strip()]
        if len(blocks) >= 2:
            internal_reasoning = "\n\n".join(blocks[:-1])
            clean_user_answer = blocks[-1]
            return internal_reasoning, clean_user_answer

        # Fallback to avoid empty user answer: do NOT swallow everything
        clean_user_answer = STRIP_TAGS_RE.sub("", raw_output).strip()
        return "", clean_user_answer

    # Case 2b: Orphan </think> tag emitted without opening tag (e.g. Qwen3 template prefill)
    orphan_think = re.search(r"</think>", raw_output, re.IGNORECASE)
    if orphan_think:
        before = raw_output[: orphan_think.start()].strip()
        after = STRIP_TAGS_RE.sub("", raw_output[orphan_think.end() :]).strip()
        if after:
            return before, after

    # Case 3: No reasoning tags at all
    clean_user_answer = STRIP_TAGS_RE.sub("", raw_output).strip()
    return "", clean_user_answer
