"""必应 AS/Suggestions 适配器（HTML 片段为主，兼容 JSON 响应）。"""
from __future__ import annotations

import json
from html.parser import HTMLParser
from urllib.parse import quote

from .base import BaseCollector, CollectError


class _BingSuggestParser(HTMLParser):
    """抓取必应 suggest 返回的 <li class="b_suggest"> 内文本。"""

    def __init__(self) -> None:
        super().__init__()
        self.terms: list = []
        self._capture = False
        self._buf: list = []
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        cls = str(attrs.get("class") or "")
        if tag == "li" and "b_suggest" in cls and not self._capture:
            self._capture = True
            self._depth = 1
            self._buf = []

    def handle_data(self, data):
        if self._capture:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if self._capture and tag == "li":
            self._depth -= 1
            if self._depth <= 0:
                text = "".join(self._buf).strip()
                if text:
                    self.terms.append(text)
                self._capture = False
                self._buf = []
                self._depth = 0


class BingCollector(BaseCollector):
    name = "bing"
    source = "bing-suggest"
    endpoint = "https://www.bing.com/AS/Suggestions"

    def build_url(self, query: str) -> str:
        market = str(self.config.get("mkt") or "zh-CN")
        return (
            f"{self.endpoint}?pt=page.home&qs=n&form=QBRE"
            f"&mkt={quote(market)}&q={quote(query)}"
        )

    def parse(self, raw: str) -> list:
        text = str(raw or "").strip()
        if not text:
            raise CollectError("bing 响应为空")

        if text[0] in "[{":
            try:
                data = json.loads(text)
            except (ValueError, TypeError) as exc:
                raise CollectError(f"bing JSON 解析失败：{exc}")
            if isinstance(data, list):
                seq = data
            elif isinstance(data, dict):
                seq = data.get("suggestions") or data.get("results") or []
            else:
                seq = []
            out = []
            for row in seq:
                if isinstance(row, str):
                    out.append(row.strip())
                elif isinstance(row, dict):
                    value = (
                        row.get("txt") or row.get("text")
                        or row.get("query") or row.get("name")
                    )
                    if value:
                        out.append(str(value).strip())
            out = [x for x in out if x]
            if not out:
                raise CollectError("bing JSON 无有效词条")
            return out

        parser = _BingSuggestParser()
        parser.feed(text)
        out = [x.strip() for x in parser.terms if x.strip()]
        if not out:
            raise CollectError("bing HTML 无有效词条")
        return out
