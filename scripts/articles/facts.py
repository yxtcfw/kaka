"""articles.facts —— Fact Sheet 与素材包（N5：nav 详情页唯一事实层）。

唯一事实层是 nav 详情页正文（`data/nav-details.json` 的 `pages[].body/intro`）；
不存在 sources 集合、分级、approved 闸或 L3 限定语。模型自行调研只作表达参考、不落盘，
不进事实层。所有抽取只取原文，不换算、不补全、不编造。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from tree.store import load_json

DEFAULT_FACT_CONFIG = {
    "schema": "fact-sheet/v1",
    "fields": {
        "monthly_fee": {"keys": ["月租费用", "套餐资费", "nowPrice"], "label": "月租"},
        "general_data": {"keys": ["通用流量", "tyLiuliang"], "label": "通用流量"},
        "activation_fee": {"keys": ["首充要求", "优惠说明"], "label": "首充要求"},
        "age_range": {"keys": ["年龄要求", "age"], "label": "年龄要求"},
        "contract_months": {"keys": ["合约期限"], "label": "合约期限"},
        "excluded_regions": {"keys": ["禁发地区"], "label": "禁发地区"},
        "overage_rate": {"keys": ["超出资费", "套外资费"], "label": "套外资费"},
    },
    "comparisonCards": 3,
    "navPagesPerNode": 3,
    "minFactsPerNode": 0,
    "maxFactChars": 240,
    "pitfallKeys": ["首充要求", "优惠说明"],
    "surprisingKeys": ["超出资费", "套外资费"],
}


def load_fact_config(root: Any) -> dict:
    cfg = dict(DEFAULT_FACT_CONFIG)
    loaded = load_json(Path(root) / "config" / "fact-sheet.json", {})
    if isinstance(loaded, dict):
        cfg.update(loaded)
    return cfg


def _intro_text(intro: Any) -> str:
    if isinstance(intro, list):
        return "\n".join(str((x or {}).get("text") or "") for x in intro if isinstance(x, dict)).strip()
    return str(intro or "")


def _pairs_from(text: str, specs: dict, cfg: dict) -> list[dict]:
    pairs: list[dict] = []
    fields = cfg.get("fields") or DEFAULT_FACT_CONFIG["fields"]
    max_chars = int(cfg.get("maxFactChars") or 240)
    for field, definition in (fields.items() if isinstance(fields, dict) else []):
        value = ""
        if not isinstance(definition, dict):
            continue
        for key in definition.get("keys") or []:
            key = str(key)
            if isinstance(specs, dict) and key in specs:
                value = str(specs[key])
                break
            match = re.search(r"(?:^|\n)" + re.escape(key) + r"\s*[：:]\s*([^\n]+)", str(text))
            if match and match.group(1).strip():
                value = match.group(1).strip()
                break
        if not value or len(value) > max_chars:
            continue
        pairs.append({"field": field, "label": str(definition.get("label") or field), "value": value})
    return pairs


NUMERIC_PATTERN = re.compile(r"\d+(?:\.\d+)?\s*(?:元|GB|G|个月|周岁|分钟|条|%)")


def numeric_facts_from_pages(pages: Any, exclude: Any = None,
                             pattern: Any = None, max_per_page: int = 40) -> list[dict]:
    """从选中 nav 详情页正文抽取全部原文数字，作为可审计的数字白名单。

    门禁的 numberAlignment 只认事实层；结构化字段只覆盖 7 类，正文里其余真实数字
    （如 100分钟/48个月）此前会被误判为“无出处”。本函数把同一个事实层里的数字
    逐条带 navId 收进白名单，不换算、不补全，也不放宽门禁。
    """
    rx = pattern if hasattr(pattern, "findall") else NUMERIC_PATTERN
    excluded = [str(x) for x in (exclude or [])]
    facts: list[dict] = []
    for page in (pages or []):
        if not isinstance(page, dict):
            continue
        nav_id = str(page.get("navId") or "")
        text = "\n".join([str(page.get("body") or ""), _intro_text(page.get("intro"))])
        for word in excluded:
            if word:
                text = re.sub(re.escape(word), " ", text, flags=re.I)
        seen: list[str] = []
        for token in rx.findall(text):
            value = re.sub(r"\s+", "", str(token))
            if value and value not in seen:
                seen.append(value)
        for index, value in enumerate(seen[:int(max_per_page or 40)]):
            facts.append({
                "factId": f"n-{nav_id}-{index + 1}",
                "field": "numeric_quote", "label": "原文数字",
                "value": value, "navId": nav_id,
            })
    return facts


def build_fact_sheet(details_doc: Any, nav_doc: Any, cfg: dict | None = None) -> dict:
    """从 nav 详情页确定性抽取事实；无详情页时返回空事实表，不回退到别处。"""
    cfg = cfg or DEFAULT_FACT_CONFIG
    card_by_nav = {str(c.get("navId") or ""): c for c in ((nav_doc or {}).get("items") or [])
                   if isinstance(c, dict)}
    pages = [p for p in ((details_doc or {}).get("pages") or []) if isinstance(p, dict)]
    facts: list[dict] = []
    for page in pages:
        nav_id = str(page.get("navId") or "")
        card = card_by_nav.get(nav_id) or {}
        text = "\n".join([str(page.get("body") or ""), _intro_text(page.get("intro"))])
        for pair in _pairs_from(text, card.get("specs") or {}, cfg):
            facts.append({
                "factId": f"f-{nav_id}-{pair['field']}",
                "field": pair["field"], "label": pair["label"], "value": pair["value"],
                "navId": nav_id,
                "navTitle": str(page.get("title") or card.get("title") or ""),
            })
    return {"schema": "fact-sheet/v1", "factLayer": "nav-details", "facts": facts}


def rank_nav_pages_for_node(node: dict, nav_doc: Any, details_doc: Any,
                            cfg: dict | None = None) -> list[dict]:
    """按节点关键词给 nav 详情页打分；正文为空的页面不入选。"""
    cfg = cfg or DEFAULT_FACT_CONFIG
    keywords = [str(k) for k in (node.get("keywords") or []) if len(str(k)) >= 2]
    topic = str(node.get("topic") or node.get("label") or "")
    terms = list(dict.fromkeys([topic] + keywords))
    card_by_nav = {str(c.get("navId") or ""): c for c in ((nav_doc or {}).get("items") or [])
                   if isinstance(c, dict)}
    weights = {"title": 6, "body": 1, "intro": 2, "category": 3, "specs": 2}
    ranked = []
    for page in ((details_doc or {}).get("pages") or []):
        if not isinstance(page, dict):
            continue
        body = str(page.get("body") or "")
        intro = _intro_text(page.get("intro"))
        if not body.strip() and not intro.strip():
            continue
        nav_id = str(page.get("navId") or "")
        card = card_by_nav.get(nav_id) or {}
        spec_text = json.dumps(card.get("specs") or {}, ensure_ascii=False)
        title = str(page.get("title") or card.get("title") or "")
        score = 0
        for term in terms:
            if term and term in title:
                score += weights["title"]
            if term and term in str(card.get("category") or ""):
                score += weights["category"]
            if term and term in body:
                score += weights["body"]
            if term and term in intro:
                score += weights["intro"]
            if term and term in spec_text:
                score += weights["specs"]
        ranked.append({
            "navId": nav_id, "title": title,
            "url": str(page.get("url") or card.get("url") or ""),
            "outbound": str(page.get("outbound") or card.get("promoUrl") or card.get("url") or ""),
            "body": body, "intro": intro, "specs": card.get("specs") or {}, "score": score,
        })
    ranked.sort(key=lambda x: (-x["score"], x["navId"]))
    return ranked


def build_material_pack(node: dict, ranked: list[dict], fact_sheet: dict,
                        cfg: dict | None = None) -> dict:
    """素材包：同类详情页对比 + 一个具体的坑 + 一个反常识数字；用户原话恒为空。"""
    cfg = cfg or DEFAULT_FACT_CONFIG
    count = int(cfg.get("comparisonCards") or 3)
    pool = ranked[:count]
    by_nav: dict[str, list[dict]] = {}
    for fact in (fact_sheet or {}).get("facts") or []:
        key = str(fact.get("navId") or "")
        if key:
            by_nav.setdefault(key, []).append(fact)

    def facts_for(page: dict) -> list[dict]:
        seen: dict[str, dict] = {}
        for fact in by_nav.get(str(page.get("navId") or "")) or []:
            seen.setdefault(str(fact.get("factId")), fact)
        return list(seen.values())

    comparisons = [{
        "title": p.get("title") or "", "navId": p.get("navId") or "",
        "facts": [f for f in facts_for(p) if f.get("field") in
                  ("monthly_fee", "general_data", "age_range", "excluded_regions")][:6],
    } for p in pool]

    def pick(keys: list[str]) -> dict | None:
        for page in ranked[:8]:
            found = next((f for f in facts_for(page)
                          if f.get("field") in keys or f.get("label") in keys), None)
            if found:
                return dict(found, navTitle=page.get("title") or "")
        return None

    return {
        "comparisons": comparisons,
        "pitfall": pick(list(cfg.get("pitfallKeys") or [])),
        "surprisingNumber": pick(list(cfg.get("surprisingKeys") or [])),
        "userQuotes": [],
        "_comment": "全部素材来自 nav 详情页事实层；模型自行调研只作表达参考、不落盘，不进事实层。",
    }


def fact_sheet_digest(facts: list[dict], pack: dict | None,
                      cfg: dict | None = None, max_chars: int = 4000) -> str:
    """事实层摘要：每条事实只带 navId 溯源，不带分级与限定语。"""
    lines = []
    for fact in (facts or [])[:60]:
        nav_id = str(fact.get("navId") or "")
        lines.append(f"{fact.get('field')}({nav_id}): {fact.get('value')}" if nav_id
                     else f"{fact.get('field')}: {fact.get('value')}")
    pack = pack or {}
    if pack.get("comparisons"):
        lines.append("同类详情页对比：" + " | ".join(
            f"{c.get('title')}[{c.get('navId')}]" for c in pack["comparisons"]))
    for key, label in (("pitfall", "具体的坑"), ("surprisingNumber", "反常识数字")):
        item = pack.get(key)
        if item:
            lines.append(f"{label}({item.get('navId')}): {item.get('label')}={item.get('value')}")
    return "\n".join(lines)[:max_chars]


__all__ = [
    "DEFAULT_FACT_CONFIG", "load_fact_config", "build_fact_sheet",
    "numeric_facts_from_pages", "rank_nav_pages_for_node",
    "build_material_pack", "fact_sheet_digest",
]
