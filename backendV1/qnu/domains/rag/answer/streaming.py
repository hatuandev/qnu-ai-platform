"""Incremental JSON answer text extractor for real-time SSE streaming.

Extracts decoded text deltas from ``statements[].text`` (and ``message`` on
abstention) while the LLM streams a strict ``ModelAnswer`` JSON payload.
Never emits raw JSON keys, brackets, or ``<phan_tich>`` internal reasoning.
"""

from __future__ import annotations

import re

_INLINE_TAG_RE = re.compile(r"^\[[Ee]\d+(?:\s*,\s*[Ee]\d+)*\]$")
_THINK_OPEN_TAGS = ("<phan_tich>", "<think>")
_THINK_CLOSE_MAP = {"<phan_tich>": "</phan_tich>", "<think>": "</think>"}
_SIMPLE_ESCAPES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}


class JsonAnswerTextStreamExtractor:
    """Streaming state machine extracting human-readable prose from ModelAnswer JSON."""

    def __init__(self, *, stream_abstention_message: bool = True) -> None:
        self._stream_abstention_message = stream_abstention_message
        self._started = False
        self._prefix_tail = ""
        self._thinking_close_tag: str | None = None
        self._stack: list[dict] = []
        self._in_string = False
        self._escape = False
        self._unicode_buf: list[str] | None = None
        self._high_surrogate: int | None = None
        self._string_role: str | None = None  # "key" | "status" | "stream_text" | "ignore"
        self._key_buf: list[str] = []
        self._status_buf: list[str] = []
        self._status: str | None = None
        self._pending_key: str | None = None
        self._emitted_statements = 0
        self._emitted_any_text = False
        self._in_statement_text = False
        self._cite_buf: list[str] | None = None

    def feed(self, chunk: str) -> str:
        """Consume a raw LLM token chunk and return any newly decoded user-visible text."""
        if not chunk:
            return ""
        out: list[str] = []
        for ch in chunk:
            if not self._started:
                self._prefix_tail = (self._prefix_tail + ch)[-24:]
                low_tail = self._prefix_tail.lower()
                if self._thinking_close_tag is not None:
                    if low_tail.endswith(self._thinking_close_tag):
                        self._thinking_close_tag = None
                        self._prefix_tail = ""
                    continue
                matched_open = next((t for t in _THINK_OPEN_TAGS if low_tail.endswith(t)), None)
                if matched_open is not None:
                    self._thinking_close_tag = _THINK_CLOSE_MAP[matched_open]
                    self._prefix_tail = ""
                    continue
                if ch == "{":
                    self._started = True
                    self._stack.append({"type": "object", "expect": "key_or_end", "key": None})
                continue

            if self._in_string:
                self._consume_string_char(ch, out)
                continue

            if ch in " \t\r\n":
                continue

            if ch == '"':
                self._start_string(out)
            elif ch == "{":
                self._push_container("object")
            elif ch == "[":
                self._push_container("array")
            elif ch in "}]":
                if self._stack:
                    self._stack.pop()
                self._mark_value_done()
            elif ch == ":":
                if self._stack and self._stack[-1]["type"] == "object":
                    self._stack[-1]["expect"] = "value"
            elif ch == ",":
                if self._stack:
                    top = self._stack[-1]
                    if top["type"] == "object":
                        top["expect"] = "key_or_end"
                        top["key"] = None
                    elif top["type"] == "array":
                        top["expect"] = "value_or_end"
            else:
                # Primitive literal token (true/false/null/number) — no action needed.
                pass

        return "".join(out)

    def _current_path(self) -> tuple[str, ...]:
        return tuple(
            frame["key"]
            for frame in self._stack
            if frame["type"] == "object" and frame.get("key") is not None
        )

    def _is_in_statements_array_item(self) -> bool:
        # Stack shape: root object (key="statements") -> array -> statement object
        return (
            len(self._stack) == 3
            and self._stack[0]["type"] == "object"
            and self._stack[0].get("key") == "statements"
            and self._stack[1]["type"] == "array"
            and self._stack[2]["type"] == "object"
        )

    def _start_string(self, out: list[str]) -> None:
        self._in_string = True
        self._escape = False
        self._unicode_buf = None
        self._high_surrogate = None
        if not self._stack:
            self._string_role = "ignore"
            return
        top = self._stack[-1]
        if top["type"] == "object" and top["expect"] == "key_or_end":
            self._string_role = "key"
            self._key_buf.clear()
            return
        # Value string
        if len(self._stack) == 1 and top["type"] == "object" and top.get("key") == "status":
            self._string_role = "status"
            self._status_buf.clear()
            return
        if self._is_in_statements_array_item() and top.get("key") == "text":
            if self._emitted_statements > 0:
                out.append("\n\n")
            self._string_role = "stream_text"
            self._in_statement_text = True
            return
        if (
            len(self._stack) == 1
            and top["type"] == "object"
            and top.get("key") == "message"
            and self._stream_abstention_message
            and self._status != "answered"
            and not self._emitted_any_text
        ):
            self._string_role = "stream_text"
            self._in_statement_text = False
            return
        self._string_role = "ignore"

    def _push_container(self, kind: str) -> None:
        expect = "key_or_end" if kind == "object" else "value_or_end"
        self._stack.append({"type": kind, "expect": expect, "key": None})

    def _mark_value_done(self) -> None:
        if self._stack and self._stack[-1]["type"] == "object":
            self._stack[-1]["expect"] = "comma_or_end"

    def _flush_cite_buf(self, out: list[str]) -> None:
        if self._cite_buf:
            out.append("".join(self._cite_buf))
            self._emitted_any_text = True
            self._cite_buf = None

    def _emit_decoded(self, decoded: str, out: list[str]) -> None:
        if self._string_role == "key":
            self._key_buf.append(decoded)
        elif self._string_role == "status":
            self._status_buf.append(decoded)
        elif self._string_role == "stream_text":
            for c in decoded:
                if self._cite_buf is not None:
                    self._cite_buf.append(c)
                    if c == "]":
                        token = "".join(self._cite_buf)
                        self._cite_buf = None
                        if _INLINE_TAG_RE.fullmatch(token):
                            if out and out[-1].endswith(" "):
                                out[-1] = out[-1][:-1]
                            continue
                        out.append(token)
                        self._emitted_any_text = True
                    elif len(self._cite_buf) > 24 or c not in "Ee0123456789, ":
                        self._flush_cite_buf(out)
                elif c == "[":
                    self._cite_buf = ["["]
                else:
                    out.append(c)
                    self._emitted_any_text = True

    def _consume_string_char(self, ch: str, out: list[str]) -> None:
        if self._unicode_buf is not None:
            self._unicode_buf.append(ch)
            if len(self._unicode_buf) == 4:
                hex_str = "".join(self._unicode_buf)
                self._unicode_buf = None
                try:
                    code = int(hex_str, 16)
                except ValueError:
                    return
                if 0xD800 <= code <= 0xDBFF:
                    self._high_surrogate = code
                elif 0xDC00 <= code <= 0xDFFF and self._high_surrogate is not None:
                    combined = (
                        0x10000
                        + ((self._high_surrogate - 0xD800) << 10)
                        + (code - 0xDC00)
                    )
                    self._high_surrogate = None
                    self._emit_decoded(chr(combined), out)
                else:
                    self._high_surrogate = None
                    self._emit_decoded(chr(code), out)
            return

        if self._escape:
            self._escape = False
            if ch == "u":
                self._unicode_buf = []
                return
            self._high_surrogate = None
            self._emit_decoded(_SIMPLE_ESCAPES.get(ch, ch), out)
            return

        if ch == "\\":
            self._escape = True
            return

        if ch == '"':
            self._flush_cite_buf(out)
            self._in_string = False
            if self._string_role == "key" and self._stack and self._stack[-1]["type"] == "object":
                self._stack[-1]["key"] = "".join(self._key_buf)
                self._stack[-1]["expect"] = "colon"
            elif self._string_role == "status":
                self._status = "".join(self._status_buf)
                self._mark_value_done()
            else:
                if self._string_role == "stream_text" and self._in_statement_text:
                    self._emitted_statements += 1
                    self._in_statement_text = False
                self._mark_value_done()
            self._string_role = None
            return

        self._high_surrogate = None
        self._emit_decoded(ch, out)
