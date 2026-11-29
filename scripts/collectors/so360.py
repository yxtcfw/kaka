"""360 搜索 suggest 适配器（JSONP/JSON）。

主端点 sug.so.360.cn/suggest 返回 JSONP，词条在 result[*].word；
旧端点 suggestion.so.com/s 返回 result/s/data/words，保留作字段兼容回退。
"""
from __future__ import annotations

from urllib.parse import quote

from ._json import load_json_like, terms_from
from .base import BaseCollector


class So360Collector(BaseCollector):
    name = "so360"
    source = "so360-suggest"
    endpoint = "https://sug.so.360.cn/suggest"

    def build_url(self, query: str) -> str:
        callback = str(self.config.get("callback") or "autoskillcb")
        return (
            f"{self.endpoint}?encodein=utf-8&encodeout=utf-8"
            f"&format=json&word={quote(query)}&callback={quote(callback)}"
        )

    def parse(self, raw: str) -> list:
        data = load_json_like(raw, "360")
        # 新端点 result[*].word；旧端点 result.s.data.words 兼容回退
        return terms_from(
            data, ("result", "s", "data", "words"), "360"
        )
