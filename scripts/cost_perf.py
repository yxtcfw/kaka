#!/usr/bin/env python3
"""流量卡性价比计算：通用流量 ÷ 月租（G/元），越高越划算。

纯函数、零网络、零模型、不写盘：只从卡片 v5 spec 读 monthlyFee / generalFlow，
缺任一字段或值非正时返回 None（不伪造 0、不猜默认值）。数值型字符串按
float 解析，兼容 "29" / "29.0" / "29元" 等转录写法。

排序规则（rank_cards）：性价比降序，缺值排末尾，并列按 navId 升序，稳定可复现。
"""
from __future__ import annotations

import re
from typing import Any


def _positive_number(value: Any) -> float | None:
    """从值中取第一个正数；无法解析或 <=0 返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    text = str(value or "")
    matched = re.search(r"\d+(?:\.\d+)?", text)
    if not matched:
        return None
    try:
        number = float(matched.group())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _from_keyfacts(card: dict, label: str) -> Any:
    """从 keyFacts 按 label 取值；多条取第一条非空。"""
    for fact in (card.get("keyFacts") or []):
        if isinstance(fact, dict) and str(fact.get("label") or "") == label:
            value = fact.get("value")
            if value not in (None, "", "—"):
                return value
    return None


def _from_tags(card: dict, kind: str) -> float | None:
    """从 tags 兜底：月租 N元/月、通用 NG通用。命中第一个合法值。"""
    pattern = r"^(\d+(?:\.\d+)?)元/月$" if kind == "fee" else r"^(\d+(?:\.\d+)?)G通用$"
    for tag in (card.get("tags") or []):
        matched = re.match(pattern, str(tag or ""))
        if matched:
            return _positive_number(matched.group(1))
    return None


def _resolve_fee_flow(card: dict) -> tuple[float | None, float | None]:
    """解析月租与通用流量：v5 spec → keyFacts → tags，三处都缺则为 None。"""
    spec = card.get("spec") if isinstance(card.get("spec"), dict) else {}
    fee = _positive_number(spec.get("monthlyFee"))
    flow = _positive_number(spec.get("generalFlow"))
    if fee is None:
        fee = _positive_number(_from_keyfacts(card, "月租"))
    if fee is None:
        fee = _from_tags(card, "fee")
    if flow is None:
        flow = _positive_number(_from_keyfacts(card, "通用"))
    if flow is None:
        flow = _from_tags(card, "flow")
    return fee, flow


def cost_performance(card: dict) -> float | None:
    """返回 G/元（保留 2 位）；缺月租/流量或值非正时返回 None。

    取值优先级：v5 spec → keyFacts → tags（N元/月 / NG通用），覆盖只有派生
    事实或只有标签的存量卡；三处都缺则不伪造。
    """
    if not isinstance(card, dict):
        return None
    fee, flow = _resolve_fee_flow(card)
    if fee is None or flow is None:
        return None
    return round(flow / fee, 2)


def enrich_card(card: dict) -> dict:
    """就地补齐 spec 的月租/通用（兜底解析值）并写入 costPerformance。

    只补缺字段、不覆盖 v5 spec 原值；缺值不写字段，不伪造。写回月租/通用
    是为了榜单按 spec 字段筛选子集时，存量卡（无 spec、只有 tags）也能进榜。
    """
    fee, flow = _resolve_fee_flow(card)
    value = round(flow / fee, 2) if (fee is not None and flow is not None) else None
    spec = card.get("spec")
    if not isinstance(spec, dict):
        if value is None and fee is None and flow is None:
            return card
        spec = {}
        card["spec"] = spec
    if fee is not None and spec.get("monthlyFee") in (None, ""):
        spec["monthlyFee"] = str(int(fee)) if fee == int(fee) else str(fee)
    if flow is not None and spec.get("generalFlow") in (None, ""):
        spec["generalFlow"] = str(int(flow)) if flow == int(flow) else str(flow)
    if value is not None:
        spec["costPerformance"] = value
    return card


def rank_cards(cards: list[dict]) -> list[dict]:
    """性价比降序；缺值排末尾，同值按 navId 升序。不改动原列表。"""
    decorated: list[tuple[int, float | None, str, dict]] = []
    for idx, card in enumerate(cards):
        value = cost_performance(card)
        nav_id = str(card.get("navId") or "") if isinstance(card, dict) else ""
        decorated.append((idx, value, nav_id, card))
    # 缺值末尾：降序取负用 -inf 占位（取负后变 +inf 排最后）；并列 navId 再 idx 保证稳定。
    decorated.sort(key=lambda t: (-(t[1] if t[1] is not None else float("-inf")),
                                  t[2], t[0]))
    return [item[3] for item in decorated]
