"""
LLM factory with LiteLLM-based tier routing.

Tier routing:
  Premium   → anthropic/claude-3-5-sonnet  (Synthesizer in demo mode)
  Standard  → deepseek/deepseek-v4-flash   (Planner, Reflector)
  Cheap     → deepseek/deepseek-v4-flash   (Filter, bulk ops)
  Embedding → bge-large-zh-v1.5 (local) or openai/text-embedding-3-large
"""

from __future__ import annotations

from typing import Any

from langchain_litellm import ChatLiteLLM

from greenflags.config import get_settings

settings = get_settings()


def _build_litellm(model: str, **kwargs: Any) -> ChatLiteLLM:
    """Create a LangChain-compatible ChatLiteLLM instance."""
    extra: dict[str, Any] = {}

    if model.startswith("deepseek/"):
        extra["api_key"] = settings.deepseek_api_key
    elif model.startswith("dashscope/"):
        extra["api_key"] = settings.qwen_api_key
    elif model.startswith("anthropic/"):
        extra["api_key"] = settings.anthropic_api_key
    elif model.startswith("openai/"):
        extra["api_key"] = settings.openai_api_key

    return ChatLiteLLM(model=model, **extra, **kwargs)


def get_llm(model: str, **kwargs: Any) -> ChatLiteLLM:
    """Return a ChatLiteLLM instance for the given model string.

    Model strings follow LiteLLM format: "provider/model-name"
    e.g. "deepseek/deepseek-v4-flash", "anthropic/claude-3-5-sonnet-20241022"
    """
    return _build_litellm(model, **kwargs)


# Convenience accessors per agent tier
def get_planner_llm() -> ChatLiteLLM:
    return get_llm(settings.llm_planner_model)


def get_filter_llm() -> ChatLiteLLM:
    return get_llm(settings.llm_filter_model)


def get_synthesizer_llm() -> ChatLiteLLM:
    return get_llm(settings.llm_synthesizer_model)


def get_reflector_llm() -> ChatLiteLLM:
    return get_llm(settings.llm_reflector_model)


def get_judge_llm() -> ChatLiteLLM:
    return get_llm(settings.llm_judge_model)
