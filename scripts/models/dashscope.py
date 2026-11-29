"""models.dashscope —— 阿里云百炼兼容模式（默认关闭的第三供应商位）。

保留占位用于验证「跨供应商降级」链路；config/model.config.json 中 enabled:false，
不参与默认轮换。模型 qwen-plus。
"""
from __future__ import annotations

from .openai_compat import OpenAICompatModel


class DashScopeModel(OpenAICompatModel):
    provider = "dashscope"
    default_base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"


__all__ = ["DashScopeModel"]
