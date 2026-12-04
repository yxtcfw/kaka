"""数据源注册表与工厂。源清单来自 config/catalog-sources.json（A 类，人工决策）。

未知源显式报错，不静默降级；adapter 模块名只允许小写字母/数字/下划线且必须位于
catalog 包内，避免配置注入任意模块。新增品类 = 加一个 catalog/<name>.py +
在 catalog-sources.json 注册一行，流水线代码零改动。
"""
from __future__ import annotations

import importlib
import re
import sys
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree.store import load_json  # noqa: E402

from .base import CatalogError, CatalogSource  # noqa: E402

CONFIG_REL = "config/catalog-sources.json"
_ADAPTER_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


class UnknownSourceError(CatalogError):
    """请求了未注册的数据源。"""


def load_config(root: Any) -> dict:
    """读源清单；缺文件/非法 JSON 返回空结构（调用方按「无源」处理并显式报错）。"""
    return load_json(Path(root) / CONFIG_REL, {}) or {}


def list_sources(root: Any) -> list[str]:
    """已注册源名（排序）。"""
    return sorted(str(k) for k in (load_config(root).get("sources") or {}))


def get_source(name: str, root: Any, config: dict | None = None) -> CatalogSource:
    """按名称加载源实例。config 覆盖注册项里的 adapterConfig 文件。"""
    key = str(name or "").strip()
    sources = load_config(root).get("sources") or {}
    entry = sources.get(key)
    if not isinstance(entry, dict):
        raise UnknownSourceError(
            f"未知数据源：{key or '<空>'}（可选：{', '.join(list_sources(root)) or '无'}）"
        )
    adapter = str(entry.get("adapter") or "").strip()
    if not _ADAPTER_RE.fullmatch(adapter):
        raise CatalogError(f"数据源 {key} 的 adapter 名非法：{adapter!r}")
    try:
        module = importlib.import_module(f"catalog.{adapter}")
    except ImportError as exc:
        raise CatalogError(f"数据源 {key} 的 adapter 模块不可加载：catalog.{adapter}") from exc
    cls = getattr(module, "SOURCE_CLASS", None)
    if not isinstance(cls, type) or not issubclass(cls, CatalogSource):
        raise CatalogError(f"数据源 {key} 的 adapter 未导出 SOURCE_CLASS（CatalogSource 子类）")
    cfg = dict(config or {})
    if not cfg:
        config_file = str(entry.get("configFile") or "").strip()
        if config_file:
            # configFile 可写文件名（相对 config/）或完整相对路径
            path = Path(root) / (config_file if "/" in config_file
                                 else str(Path("config") / config_file))
            cfg = load_json(path, {}) or {}
        else:
            cfg = dict(entry.get("options") or {})
    return cls(cfg)


def default_source(root: Any) -> str | None:
    """配置里的默认源名；未配置返回 None（由编排层决定跳过，不猜）。"""
    value = load_config(root).get("default")
    return str(value) if value else None


__all__ = [
    "CatalogError", "CatalogSource", "UnknownSourceError",
    "load_config", "list_sources", "get_source", "default_source",
]
