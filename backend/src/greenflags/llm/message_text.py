"""Normalize LangChain / LiteLLM message content to plain text."""

from __future__ import annotations

from typing import Any


def message_text(response: Any) -> str:
    """Extract assistant text from an LLM response.

    DeepSeek V4 (and other multimodal/thinking models) may return
    ``AIMessage.content`` as a list of blocks instead of a string.
    """
    content = getattr(response, "content", response)
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            text = _block_text(block)
            if text:
                parts.append(text)
        return "".join(parts)
    return str(content)


def _block_text(block: Any) -> str:
    if isinstance(block, str):
        return block
    if isinstance(block, dict):
        block_type = str(block.get("type") or "").lower()
        if block_type in {"thinking", "reasoning"}:
            return ""
        text = block.get("text")
        if isinstance(text, str):
            return text
        nested = block.get("content")
        if isinstance(nested, str):
            return nested
        return ""
    text = getattr(block, "text", None)
    return text if isinstance(text, str) else ""
