"""models.openrouter —— OpenRouter 插件（主选供应商）。

OpenAI 兼容协议。默认模型 openrouter/free —— 官方 Free Models Router，
从免费池自动选模型、零计费风险；响应体 model 字段会回传实际命中的模型供留痕。
密钥经 env OPENROUTER_API_KEYS 注入（JSON 数组/逗号/换行多条），由 keypad 轮换冷却。
"""
from __future__ import annotations

from .openai_compat import OpenAICompatModel


class OpenRouterModel(OpenAICompatModel):
    provider = "openrouter"
    default_base_url = "https://openrouter.ai/api/v1"


__all__ = ["OpenRouterModel"]
