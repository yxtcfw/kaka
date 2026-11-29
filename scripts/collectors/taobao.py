"""淘宝 suggest 联想词适配器（UTF-8 JSONP，无 key）。

响应形如：cb({"result":[["流量卡无限量全国通用","1000"],["流量卡19元月租","200"],...]});
词条在 result[*][0]（第二项是热度，丢弃）。用 load_json_like 兼容
纯 JSON 与 JSONP 两种包裹，不执行回调、不 eval。
"""
from __future__ import annotations

from urllib.parse import quote

from ._json import load_json_like
from .base import BaseCollector, CollectError


class TaobaoCollector(BaseCollector):
    name = "taobao"
    source = "taobao-suggest"
    endpoint = "https://suggest.taobao.com/sug"

    def build_url(self, query: str) -> str:
        callback = str(self.config.get("callback") or "autoskillcb")
        return (
            f"{self.endpoint}?code=utf-8&q={quote(query)}"
            f"&callback={quote(callback)}"
        )

    def parse(self, raw: str) -> list:
        data = load_json_like(raw, "淘宝")
        seq = data.get("result") if isinstance(data, dict) else data
        if not isinstance(seq, list):
            raise CollectError("淘宝响应缺少 result 数组")
        out = []
        for row in seq:
            if isinstance(row, (list, tuple)) and row:
                value = row[0]
            elif isinstance(row, str):
                value = row
            elif isinstance(row, dict):
                value = (
                    row.get("term") or row.get("word") or row.get("name")
                )
            else:
                value = ""
            value = str(value or "").strip()
            if value:
                out.append(value)
        if not out:
            raise CollectError("淘宝无有效词条")
        return out
