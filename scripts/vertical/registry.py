"""品类注册表。清单来自 config/vertical.json（A 类，人工决策）。

未知品类显式报错；adapter 名限定小写字母/数字/下划线且必须在 vertical 包内。
新增品类 = 新增 vertical/<name>.py + 注册一行，不改 build_site。
"""
from __future__ import annotations

import importlib
import json
import re
import sys
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree.store import load_json  # noqa: E402

from .base import Vertical, VerticalError  # noqa: E402

CONFIG_REL = "config/vertical.json"
_ADAPTER_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


class UnknownVerticalError(VerticalError):
    """请求了未注册的品类。"""


def load_config(root: Any) -> dict:
    return load_json(Path(root) / CONFIG_REL, {}) or {}


def list_verticals(root: Any) -> list[str]:
    return sorted(str(k) for k in (load_config(root).get("verticals") or {}))


def default_vertical(root: Any) -> str | None:
    value = load_config(root).get("default")
    return str(value) if value else None


def get_vertical(name: str, root: Any) -> Vertical:
    key = str(name or "").strip()
    entry = (load_config(root).get("verticals") or {}).get(key)
    if not isinstance(entry, dict):
        raise UnknownVerticalError(
            f"未知品类：{key or '<空>'}（可选：{', '.join(list_verticals(root)) or '无'}）"
        )
    adapter = str(entry.get("adapter") or "").strip()
    if not _ADAPTER_RE.fullmatch(adapter):
        raise VerticalError(f"品类 {key} 的 adapter 名非法：{adapter!r}")
    try:
        module = importlib.import_module(f"vertical.{adapter}")
    except ImportError as exc:
        raise VerticalError(f"品类 {key} 的 adapter 模块不可加载：vertical.{adapter}") from exc
    cls = getattr(module, "VERTICAL_CLASS", None)
    if not isinstance(cls, type) or not issubclass(cls, Vertical):
        raise VerticalError(f"品类 {key} 的 adapter 未导出 VERTICAL_CLASS（Vertical 子类）")
    options = dict(entry.get("options") or {})
    config_file = entry.get("configFile")
    if config_file:
        options.update(load_json(Path(root) / str(config_file), {}) or {})
    return cls(options)


__all__ = [
    "Vertical", "VerticalError", "UnknownVerticalError",
    "load_config", "list_verticals", "default_vertical", "get_vertical",
]
