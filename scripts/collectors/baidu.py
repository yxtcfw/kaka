"""百度 su 联想词适配器（无 key，UTF-8 JSONP）。

响应形如：cb({q:"...",p:false,s:["词1","词2"]});
键无引号，不能用裸 json.loads；用带引号/转义感知的扫描器只取 s 数组，
避免词条里含 "]" 时被截断。参考生产仓 lib/suggest.js 的 parseSuggestArray。
"""
from __future__ import annotations

import json
import re
from urllib.parse import quote

from .base import BaseCollector, CollectError


class BaiduCollector(BaseCollector):
    name = "baidu"
    source = "baidu-suggest"
    endpoint = "https://suggestion.baidu.com/su"

    def build_url(self, query: str) -> str:
        callback = str(self.config.get("callback") or "autoskillcb")
        return f"{self.endpoint}?wd={quote(query)}&cb={callback}&ie=utf-8"

    def parse(self, raw: str) -> list:
        text = str(raw or "")
        match = re.search(r"\bs\s*:\s*\[", text)
        if not match:
            raise CollectError("suggest 响应缺少 s 数组")

        i = match.end()
        start = i
        quoted = False
        escaped = False
        depth = 1
        while i < len(text):
            ch = text[i]
            if escaped:
                escaped = False
                i += 1
                continue
            if ch == "\\" and quoted:
                escaped = True
                i += 1
                continue
            if ch == '"':
                quoted = not quoted
                i += 1
                continue
            if quoted:
                i += 1
                continue
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    break
            i += 1

        if depth != 0 or quoted:
            raise CollectError("suggest 响应 s 数组不完整")
        try:
            arr = json.loads("[" + text[start:i] + "]")
        except (ValueError, TypeError) as exc:
            raise CollectError(f"suggest s 数组解析失败：{exc}")
        if not isinstance(arr, list):
            raise CollectError("suggest s 不是数组")
        return [x.strip() for x in arr if isinstance(x, str) and x.strip()]
