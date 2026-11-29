"""搜狗 suggest 适配器（JSON / JSONP 兼容）。"""
from __future__ import annotations

from urllib.parse import quote

from ._json import load_json_like, terms_from
from .base import BaseCollector


class SogouCollector(BaseCollector):
    name = "sogou"
    source = "sogou-suggest"
    endpoint = "https://suggest.sogou.com/commgetsuggest"

    def build_url(self, query: str) -> str:
        return f"{self.endpoint}?query={quote(query)}"

    def parse(self, raw: str) -> list:
        data = load_json_like(raw, "搜狗")
        return terms_from(data, ("result", "s", "words", "data"), "搜狗")
