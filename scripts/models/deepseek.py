"""models.deepseek —— DeepSeek 直连插件（备用供应商）。

OpenAI 兼容协议；密钥经 env DEEPSEEK_API_KEYS 注入。
模型名用当前有效版本 deepseek-v4-flash —— 旧名 deepseek-chat / deepseek-reasoner
已于 2026-07-24 弃用，不照抄生产仓过时配置。
"""
from __future__ import annotations

from .openai_compat import OpenAICompatModel


class DeepSeekModel(OpenAICompatModel):
    provider = "deepseek"
    default_base_url = "https://api.deepseek.com"


__all__ = ["DeepSeekModel"]
