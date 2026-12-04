"""品类产出包（通用框架 + 垂直包）。

- base.py：Vertical 基类，定义构建期渲染契约
- registry.py：配置驱动注册表（config/vertical.json）
- flowcard.py：流量卡导购站垂直实现（示例品类）
"""
from .base import Vertical, VerticalError, load_lexicon
from .registry import (
    UnknownVerticalError, default_vertical, get_vertical, list_verticals, load_config,
)

__all__ = [
    "Vertical", "VerticalError", "UnknownVerticalError", "load_lexicon",
    "get_vertical", "list_verticals", "default_vertical", "load_config",
]
