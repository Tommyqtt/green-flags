"""Shared helpers for MCP tool surfaces."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from media_crawler_mcp.errors import AdapterError

T = TypeVar("T")


async def invoke_adapter(operation: Callable[[], Awaitable[T]]) -> T | dict[str, Any]:
    """Run an adapter call and serialize typed failures for MCP transport."""

    try:
        return await operation()
    except AdapterError as exc:
        return exc.as_dict()
