"""Google complete/search 适配器（国内不可达，作为可选降级源）。

响应形如：["主题词",["主题词后缀一","主题词后缀二"],["",""]]
第 2 项为词条数组。默认在配置中关闭，仅显式启用且网络可达时才采集。
"""
from __future__ import annotations

from urllib.parse import quote

from ._json import load_json_like
from .base import BaseCollector, CollectError


class GoogleCollector(BaseCollector):
    name = "google"
    source = "google-suggest"
    endpoint = "https://suggestqueries.google.com/complete/search"
    enabled_default = False

    def __init__(self, config=None):
        super().__init__(config)
        if "enabled" not in (config or {}):
            self.enabled = self.enabled_default

    def build_url(self, query: str) -> str:
        hl = str(self.config.get("hl") or "zh-CN")
        return (
            f"{self.endpoint}?client=firefox&hl={quote(hl)}&q={quote(query)}"
        )

    def parse(self, raw: str) -> list:
        data = load_json_like(raw, "Google")
        if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
            raise CollectError("Google 响应缺少词条数组")
        out = [str(x).strip() for x in data[1] if str(x).strip()]
        if not out:
            raise CollectError("Google 无有效词条")
        return out
