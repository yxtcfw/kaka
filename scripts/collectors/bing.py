"""必应 suggest 适配器。

主端点 api.bing.com/qsonhs.aspx 返回 JSONP，词条在
AS.Results[*].Suggests[*].Txt；旧端点 www.bing.com/AS/Suggestions 返回 HTML
片段（li.b_suggest），保留作兼容回退。两者都不执行回调、不 eval。
"""
from __future__ import annotations

import json
from html.parser import HTMLParser
from urllib.parse import quote

from ._json import load_json_like
from .base import BaseCollector, CollectError


class _BingSuggestParser(HTMLParser):
    """抓取必应 suggest 返回的 <li class="b_suggest"> 内文本（旧端点回退）。"""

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


def _terms_from_as(data) -> list:
    """从新端点 JSON 的 AS.Results[*].Suggests[*].Txt 提取词条。"""
    out = []
    if not isinstance(data, dict):
        return out
    results = ((data.get("AS") or {}).get("Results")) if isinstance(data.get("AS"), dict) else None
    if not isinstance(results, list):
        return out
    for group in results:
        suggests = group.get("Suggests") if isinstance(group, dict) else None
        if not isinstance(suggests, list):
            continue
        for row in suggests:
            if isinstance(row, dict):
                value = row.get("Txt") or row.get("txt")
            elif isinstance(row, str):
                value = row
            else:
                value = ""
            value = str(value or "").strip()
            if value:
                out.append(value)
    return out


def _terms_from_generic(data) -> list:
    """兼容旧 JSON（suggestions/results/数组）。"""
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
            value = row.get("txt") or row.get("text") or row.get("query") or row.get("name")
            if value:
                out.append(str(value).strip())
    return [x for x in out if x]


class BingCollector(BaseCollector):
    name = "bing"
    source = "bing-suggest"
    endpoint = "https://api.bing.com/qsonhs.aspx"

    def build_url(self, query: str) -> str:
        callback = str(self.config.get("callback") or "autoskillcb")
        return (
            f"{self.endpoint}?q={quote(query)}"
            f"&type=cb&cb={quote(callback)}"
        )

    def parse(self, raw: str) -> list:
        text = str(raw or "").strip()
        if not text:
            raise CollectError("bing 响应为空")

        is_json_like = text[0] in "[{" or (
            "{" in text and ("(" in text or text[0].isalpha())
        )
        if is_json_like:
            # 新端点 JSONP/JSON：优先取 AS.Results[*].Suggests[*].Txt
            data = load_json_like(text, "bing")
            out = _terms_from_as(data)
            if not out:
                out = _terms_from_generic(data)
            if out:
                return out

        # 回退：旧端点 HTML 片段
        parser = _BingSuggestParser()
        parser.feed(text)
        out = [x.strip() for x in parser.terms if x.strip()]
        if out:
            return out
        raise CollectError("bing 无有效词条")
