"""品类产出契约基类（vertical pack）。仅 Python3 标准库。

build_site.py 的通用层只负责：文章页、文章列表、JSON-LD、SEO、分类页、状态页。
nav 卡片 / 详情页 / 榜单 / 专题 / 地区页是「品类产出」——由 vertical 实现。

换品类 = 新增一个 vertical/<name>.py + 在 config/vertical.json 注册一行，
build_site.py 零改动；未注册 vertical 时只产文章页，不生成空壳 nav/地区页。
"""
from __future__ import annotations

import abc
from pathlib import Path
from typing import Any, Callable


class VerticalError(RuntimeError):
    """vertical 契约不满足，显式报错，不静默降级。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


FrontMatterFn = Callable[[dict], str]


class Vertical(abc.ABC):
    """品类产出基类。子类实现 render() 即可接入通用构建层。"""

    name: str = ""
    schema: str = "vertical/v1"

    def __init__(self, config: dict | None = None):
        self.config = dict(config or {})

    @abc.abstractmethod
    def render(self, root: Path, target: Path, report: dict, *,
               jsonld_pages: dict[str, dict],
               front_matter_fn: FrontMatterFn) -> None:
        """写品类页面：nav 页/榜单/地区/卡片运行时等；只写 content/generated/。

        约束：
        - 不改 data/ 里的 A 类源数据（只能写 B 类 *-runtime.json）
        - 无正文 nav 不建空壳页
        - 所有写路径由 root/target 派生（测试可注入临时仓）
        """
        raise NotImplementedError

    def prune_stale_outputs(self, root: Path, destination: Path, report: dict) -> None:
        """Hugo 不清输出目录：品类旧页面需在构建后显式清理。默认空实现。"""
        return None


def load_lexicon(root: Any) -> dict:
    """读领域词表；缺失/非法返回空结构，调用方按内置兜底处理。"""
    import json

    try:
        doc = json.loads((Path(root) / "config" / "lexicon.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}
