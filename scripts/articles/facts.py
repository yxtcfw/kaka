"""articles.facts —— Fact Sheet 与素材包。

事实层由 nav 详情页正文（`data/nav-details.json` 的 `pages[].body/intro`）与
清洗后的结构化字段（`data/clean/key-facts.json`）共同组成；不存在 sources 集合、
分级、approved 闸或 L3 限定语。模型自行调研只作表达参考、不落盘，不进事实层。
所有抽取只取原文与干净字段，不换算、不补全、不编造。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from tree.store import load_json

DEFAULT_FACT_CONFIG = {
    "schema": "fact-sheet/v1",
    # 骨架默认字段为空：实例仓在 config/fact-sheet.json 按自身主题定义 fields。
    "fields": {},
    # 结构化字段从 key-facts.json 读取；骨架默认空，实例仓在 config/fact-sheet.json 定义。
    "structuredFields": {},
    "comparisonCards": 3,
    "navPagesPerNode": 3,
    "minFactsPerNode": 0,
    "maxFactChars": 240,
    "pitfallKeys": [],
    "surprisingKeys": [],
    # nav 标签反解结构化规格：骨架默认为空，实例仓按自身主题在 fact-sheet.json
    # 填 tagPatterns: [{"key": ..., "pattern": "正则"}]，代码不写任何行业字段。
    "tagPatterns": [],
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


def _tag_patterns(cfg: dict) -> tuple[tuple[str, re.Pattern], ...]:
    """从配置编译标签反解规则；非法正则跳过，不阻断其它规则。"""
    patterns = []
    for item in (cfg.get("tagPatterns") or []):
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        raw = str(item.get("pattern") or "").strip()
        if not key or not raw:
            continue
        try:
            patterns.append((key, re.compile(raw)))
        except re.error:
            continue
    return tuple(patterns)


def specs_from_tags(tags: Any, cfg: dict | None = None) -> dict[str, str]:
    """v3 六字段：按 config 的 tagPatterns 从标签反解规格，代码零行业字段。"""
    specs: dict[str, str] = {}
    rules = _tag_patterns(cfg or DEFAULT_FACT_CONFIG)
    if not rules:
        return specs
    for tag in (tags or []):
        text = str(tag or "").strip()
        for key, pattern in rules:
            match = pattern.match(text)
            if match:
                specs[key] = match.group(1)
                break
    return specs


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

DEFAULT_MANUAL_REFERENCE = {
    "enabled": False,
    "origin": "manual",
    "maxPerNode": 3,
    "maxChars": 1600,
    "sourceLabel": "人工稿",
}


def load_manual_reference_config(root: Any, cfg: dict | None = None) -> dict:
    """读取人工稿参考配置；未配置时关闭，不擅自把人工稿当事实。"""
    ref = dict(DEFAULT_MANUAL_REFERENCE)
    fact_cfg = cfg if isinstance(cfg, dict) else load_fact_config(root)
    loaded = fact_cfg.get("manualReferences")
    if isinstance(loaded, dict):
        ref.update(loaded)
    return ref


def manual_reference_for_node(
    root: Any,
    node_id: str,
    *,
    cfg: dict | None = None,
    articles_doc: Any = None,
    exclude: Any = None,
) -> dict:
    """按 questionId 取人工稿作参考答案：只抽原文，每条带 sourceId 可溯源。

    返回 {enabled, articleIds, facts, digest}；纯函数、零写盘。
    """
    ref = load_manual_reference_config(root, cfg)
    result: dict[str, Any] = {"enabled": bool(ref.get("enabled")),
                              "articleIds": [], "facts": [], "digest": ""}
    if not result["enabled"] or not str(node_id or "").strip():
        return result
    doc = articles_doc if articles_doc is not None else load_json(
        Path(root) / "data" / "articles.json", {})
    rows = (doc.get("articles") or []) if isinstance(doc, dict) else []
    origins = {str(x) for x in ([ref.get("origin")] if ref.get("origin") else [])}
    origins.update(str(x) for x in (ref.get("origins") or []))
    selected = []
    for row in rows:
        if not isinstance(row, dict) or str(row.get("origin") or "") not in origins:
            continue
        if str(node_id) not in [str(x) for x in (row.get("questionId") or [])]:
            continue
        selected.append(row)
    max_per_node = max(0, int(ref.get("maxPerNode") or 0))
    selected = selected[:max_per_node]
    excluded = [str(x) for x in (exclude or [])]
    max_chars = max(0, int(ref.get("maxChars") or 0))
    label = str(ref.get("sourceLabel") or "人工稿")
    facts: list[dict] = []
    excerpts: list[str] = []
    for article in selected:
        article_id = str(article.get("id") or "")
        body = str(article.get("body") or "")
        for word in excluded:
            if word:
                body = re.sub(re.escape(word), " ", body, flags=re.I)
        pair_facts = _pairs_from(body, specs_from_tags(
            article.get("tags") or [], cfg), cfg or DEFAULT_FACT_CONFIG)
        for fact in pair_facts:
            item = dict(fact)
            item["sourceId"] = article_id
            item["sourceKind"] = "manual-article"
            facts.append(item)
        seen: set[str] = set()
        for token in NUMERIC_PATTERN.findall(body):
            value = re.sub(r"\s+", "", str(token))
            if not value or value in seen:
                continue
            seen.add(value)
            facts.append({
                "factId": f"m-{article_id}-{len(facts) + 1}",
                "field": "numeric_quote", "label": "原文数字",
                "value": value, "sourceId": article_id,
                "sourceKind": "manual-article",
            })
        excerpts.append(f"# {article.get('title') or article_id}（{label}：{article_id}）\n"
                        + body[:max_chars])
    result.update(articleIds=[str(a.get("id") or "") for a in selected],
                  facts=facts, digest="\n\n".join(excerpts)[:max_chars * max_per_node])
    return result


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


_KEY_FACT_UNITS = {
    "monthlyFee": "元/月", "generalFlow": "GB", "directedFlow": "GB", "voiceMinutes": "分钟",
}


def _key_fact_value(key: str, value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "、".join(str(x) for x in value)
    if isinstance(value, dict):
        return ""
    text = str(value).strip()
    if not text:
        return ""
    if key == "costPerformance":
        try:
            return f"{float(text):.2f}"
        except ValueError:
            return text
    unit = _KEY_FACT_UNITS.get(key)
    return f"{text}{unit}" if unit and unit not in text else text


def _structured_key_facts(key_doc: Any, cfg: dict) -> list[dict]:
    mapping = cfg.get("structuredFields") or {}
    if not isinstance(mapping, dict) or not mapping:
        return []
    facts: list[dict] = []
    for item in ((key_doc or {}).get("items") or []):
        if not isinstance(item, dict):
            continue
        nav_id = str(item.get("navId") or "")
        if not nav_id:
            continue
        title = str(item.get("title") or "")
        for key, label in mapping.items():
            value = _key_fact_value(str(key), item.get(key))
            if not value:
                continue
            facts.append({
                "factId": f"kf-{nav_id}-{key}",
                "field": str(key), "label": str(label), "value": value,
                "navId": nav_id, "navTitle": title, "source": "key-facts",
            })
    return facts


def build_fact_sheet(details_doc: Any, nav_doc: Any, cfg: dict | None = None,
                     key_doc: Any = None) -> dict:
    """从 nav 详情页与干净事实层确定性抽取事实；无详情页时正文事实为空。"""
    cfg = cfg or DEFAULT_FACT_CONFIG
    card_by_nav = {str(c.get("navId") or ""): c for c in ((nav_doc or {}).get("items") or [])
                   if isinstance(c, dict)}
    pages = [p for p in ((details_doc or {}).get("pages") or []) if isinstance(p, dict)]
    facts: list[dict] = []
    for page in pages:
        nav_id = str(page.get("navId") or "")
        card = card_by_nav.get(nav_id) or {}
        text = "\n".join([str(page.get("body") or ""), _intro_text(page.get("intro"))])
        for pair in _pairs_from(text, specs_from_tags(card.get("tags") or [], cfg), cfg):
            facts.append({
                "factId": f"f-{nav_id}-{pair['field']}",
                "field": pair["field"], "label": pair["label"], "value": pair["value"],
                "navId": nav_id,
                "navTitle": str(page.get("title") or card.get("title") or ""),
            })
    structured = _structured_key_facts(key_doc, cfg)
    all_facts = facts + structured
    sources = ["nav-details"] + (["key-facts"] if structured else [])
    return {
        "schema": "fact-sheet/v1", "factLayer": "nav-details",
        "factSources": sources, "keyFactCount": len(structured),
        "facts": all_facts,
    }


def rank_nav_pages_for_node(node: dict, nav_doc: Any, details_doc: Any,
                            cfg: dict | None = None) -> list[dict]:
    """按节点关键词给 nav 详情页打分；正文为空的页面不入选。"""
    cfg = cfg or DEFAULT_FACT_CONFIG
    keywords = [str(k) for k in (node.get("keywords") or []) if len(str(k)) >= 2]
    topic = str(node.get("topic") or node.get("label") or "")
    terms = list(dict.fromkeys([topic] + keywords))
    card_by_nav = {str(c.get("navId") or ""): c for c in ((nav_doc or {}).get("items") or [])
                   if isinstance(c, dict)}
    weights = {"title": 6, "body": 1, "intro": 2, "category": 3, "tags": 2}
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
        tags = card.get("tags") or []
        category = tags[0] if tags else ""
        tag_text = " ".join(str(t) for t in tags)
        title = str(page.get("title") or card.get("title") or "")
        score = 0
        for term in terms:
            if term and term in title:
                score += weights["title"]
            if term and term in str(category):
                score += weights["category"]
            if term and term in body:
                score += weights["body"]
            if term and term in intro:
                score += weights["intro"]
            if term and term in tag_text:
                score += weights["tags"]
        ranked.append({
            "navId": nav_id, "title": title,
            "url": str(page.get("url") or card.get("url") or ""),
            "outbound": str(page.get("outbound") or card.get("url") or ""),
            "body": body, "intro": intro, "tags": tags, "score": score,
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
        source = str(fact.get("navId") or fact.get("sourceId") or "")
        prefix = "[结构化]" if fact.get("source") == "key-facts" else ""
        lines.append(f"{prefix}{fact.get('field')}({source}): {fact.get('value')}" if source
                     else f"{prefix}{fact.get('field')}: {fact.get('value')}")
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
    "DEFAULT_FACT_CONFIG", "DEFAULT_MANUAL_REFERENCE", "load_fact_config",
    "load_manual_reference_config", "manual_reference_for_node",
    "build_fact_sheet", "numeric_facts_from_pages", "rank_nav_pages_for_node",
    "build_material_pack", "fact_sheet_digest",
]
