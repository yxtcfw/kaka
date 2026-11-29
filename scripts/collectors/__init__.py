"""平台适配器注册表与工厂。未知平台显式报错，不静默降级。"""
from __future__ import annotations

from typing import Optional

from .baidu import BaiduCollector
from .base import BaseCollector, CollectError
from .bing import BingCollector
from .google import GoogleCollector
from .guard import (
    GuardDenied, GuardError, GuardTimeout, create_fetch_guard,
    normalize_response, parse_robots, robots_allowed,
)
from .so360 import So360Collector
from .sogou import SogouCollector
from .taobao import TaobaoCollector

REGISTRY = {
    cls.name: cls
    for cls in (
        BaiduCollector, BingCollector, So360Collector,
        SogouCollector, GoogleCollector, TaobaoCollector,
    )
}


class UnknownPlatformError(ValueError):
    """请求了未注册的平台。"""


def list_platforms() -> list:
    return sorted(REGISTRY)


def get_collector(name: str, config: Optional[dict] = None) -> BaseCollector:
    key = str(name or "").strip().lower()
    if key not in REGISTRY:
        raise UnknownPlatformError(
            f"未知采集平台：{name}（可选：{', '.join(list_platforms())}）"
        )
    return REGISTRY[key](config)


__all__ = [
    "BaseCollector", "CollectError", "UnknownPlatformError",
    "REGISTRY", "get_collector", "list_platforms",
    "GuardDenied", "GuardError", "GuardTimeout", "create_fetch_guard",
    "normalize_response", "parse_robots", "robots_allowed",
]
