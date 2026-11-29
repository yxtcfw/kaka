"""360 搜索 suggest 适配器（JSON）。"""
from __future__ import annotations

from urllib.parse import quote

from ._json import load_json_like, terms_from
from .base import BaseCollector


class So360Collector(BaseCollector):
    name = "so360"
    source = "so360-suggest"
    endpoint = "https://suggestion.so.com/s"

    def build_url(self, query: str) -> str:
        src = str(self.config.get("src") or "input")
        return f"{self.endpoint}?q={quote(query)}&src={quote(src)}"

    def parse(self, raw: str) -> list:
        data = load_json_like(raw, "360")
        return terms_from(data, ("result", "s", "data", "words"), "360")
