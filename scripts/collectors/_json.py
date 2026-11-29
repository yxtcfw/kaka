"""JSON / JSONP 响应统一解析helper（仅标准库）。"""
from __future__ import annotations

import json

from .base import CollectError


def load_json_like(raw: str, label: str):
    """接受纯 JSON 或 JSONP（回调包裹），返回解析后的对象。"""
    text = str(raw or "").strip()
    if not text:
        raise CollectError(f"{label} 响应为空")
    if text[0] in "[{":
        try:
            return json.loads(text)
        except (ValueError, TypeError) as exc:
            raise CollectError(f"{label} JSON 解析失败：{exc}")
    # JSONP：callback({...}); —— 取首个 {/[ 到末尾 }/]
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    if not starts:
        raise CollectError(f"{label} 响应不是 JSON/JSONP")
    begin = min(starts)
    ends = [i for i in (text.rfind("}"), text.rfind("]")) if i > begin]
    if not ends:
        raise CollectError(f"{label} JSONP 缺少闭合括号")
    end = max(ends) + 1
    try:
        return json.loads(text[begin:end])
    except (ValueError, TypeError) as exc:
        raise CollectError(f"{label} JSONP 解析失败：{exc}")


def terms_from(data, keys, label: str) -> list:
    """从 dict/list 中按候选键提取字符串词条数组。"""
    if isinstance(data, list):
        seq = data
    elif isinstance(data, dict):
        seq = None
        for key in keys:
            if data.get(key):
                seq = data.get(key)
                break
        if seq is None:
            raise CollectError(f"{label} 响应缺少词条字段 {keys}")
    else:
        raise CollectError(f"{label} 响应结构未知")

    if not isinstance(seq, list):
        raise CollectError(f"{label} 词条字段不是数组")
    out = []
    for row in seq:
        if isinstance(row, str):
            value = row.strip()
        elif isinstance(row, dict):
            value = ""
            for key in ("term", "word", "txt", "text", "query", "name"):
                if row.get(key):
                    value = str(row[key]).strip()
                    break
        else:
            value = ""
        if value:
            out.append(value)
    if not out:
        raise CollectError(f"{label} 无有效词条")
    return out
