"""Token counting proxy for eval comparisons."""

from __future__ import annotations

import tiktoken

TOKENIZER_NAME = "cl100k_base"

_enc: tiktoken.Encoding | None = None


def _encoding() -> tiktoken.Encoding:
    global _enc
    if _enc is None:
        _enc = tiktoken.get_encoding(TOKENIZER_NAME)
    return _enc


def count_tokens(text: str) -> int:
    if not text:
        return 0
    return len(_encoding().encode(text))


def tokenizer_info() -> dict[str, str]:
    return {"tokenizer": TOKENIZER_NAME, "note": "tiktoken proxy; not necessarily the model tokenizer"}