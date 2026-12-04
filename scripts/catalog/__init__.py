"""商品目录数据源适配器包（通用框架 + 垂直包）。

- base.py：CatalogSource 基类，定义接入契约
- registry.py：配置驱动注册表（config/catalog-sources.json）
- flowcard.py：流量卡推广目录垂直实现（示例源）

编排层只 import 本包，不 import 具体源。
"""
from .base import CatalogError, CatalogSource
from .registry import (
    UnknownSourceError, default_source, get_source, list_sources, load_config,
)

__all__ = [
    "CatalogError", "CatalogSource", "UnknownSourceError",
    "get_source", "list_sources", "default_source", "load_config",
]
