from __future__ import annotations

from .base import LLMProvider

_REGISTRY: dict[str, str] = {
    "mock": "javis.llm.mock:MockProvider",
    "anthropic": "javis.llm.anthropic:AnthropicProvider",
    "openai_compat": "javis.llm.openai_compat:OpenAICompatProvider",
    "openai_responses": "javis.llm.openai_responses:OpenAIResponsesProvider",
}


def register(name: str, dotted: str) -> None:
    """注册自定义 Provider，例如 register("my", "mypkg.llm:MyProvider")。"""
    _REGISTRY[name] = dotted


def create_provider(cfg: dict) -> LLMProvider:
    import importlib

    name = cfg.get("provider", "mock")
    if name not in _REGISTRY:
        raise ValueError(f"未知的 provider: {name}，可选: {list(_REGISTRY)}")
    mod, _, cls = _REGISTRY[name].partition(":")
    return getattr(importlib.import_module(mod), cls)(cfg)
