#!/usr/bin/env python3
"""声明式合集页规则引擎（纯函数 + 构建期写页，零客户端 JS）。

规则只来自 config/collections.json；脚本不含任何主题字段或行业词。
每条规则支持：
- filter[]：字段存在 / 正则匹配 / 等值 / 包含 / 标签匹配等条件的 AND 组合；
- value：从 tags / keyFacts / 普通字段抽取数值（正则捕获 + cast，支持 span 派生）；
- sort：方向、缺值策略（skip / last / first）与条数上限。

字段缺失时不伪造数值；缺值策略为 skip 时该条目不进入榜单。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from make_material_pack import build_scene_for_nav_ids  # noqa: E402
from tree.store import load_json  # noqa: E402

CONFIG_REL = "config/collections.json"
DEFAULT_LIMIT = 12


def load_specs(root: Any) -> list[dict]:
    """读 A 类合集配置；文件缺失或空集合返回空列表（不生成任何合集页）。"""
    doc = load_json(Path(root) / CONFIG_REL, {}) or {}
    if not isinstance(doc, dict):
        return []
    return [s for s in (doc.get("collections") or [])
            if isinstance(s, dict) and str(s.get("slug") or "").strip()]


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            out.extend(_strings(item))
        return out
    return []


def _field_value(card: dict, field: str) -> list[str]:
    """点号路径读取嵌套字段（如 spec.costPerformance）；数值统一转字符串。

    缺失或不可读返回空列表，绝不填默认值。顶层字段与旧行为一致。
    """
    if not field:
        return []
    node: Any = card
    for part in field.split("."):
        if not isinstance(node, dict):
            return []
        node = node.get(part)
    if node is None:
        return []
    if isinstance(node, (list, tuple)):
        return _strings(node)
    return [str(node)]


def _values(card: dict, source: str, field: str = "", label: str = "") -> list[str]:
    """按来源取值：tags / keyFacts / 普通字段（支持点号路径与数值字段）。"""
    source = (source or "field").lower()
    if source == "tags":
        return _strings(card.get(field or "tags"))
    if source == "keyfacts":
        wanted = str(label or field or "")
        out: list[str] = []
        for fact in (card.get("keyFacts") or []):
            if isinstance(fact, dict) and str(fact.get("label") or "") == wanted:
                out.append(str(fact.get("value") or ""))
        return out
    if source == "field":
        return _field_value(card, field)
    return []


def _match_any(values: Iterable[str], cond: dict) -> bool:
    op = str(cond.get("op") or "exists").lower()
    expected = str(cond.get("value") or "")
    pattern = str(cond.get("pattern") or "")
    for raw in values:
        text = str(raw or "")
        if op == "exists":
            if text.strip():
                return True
        elif op in ("match", "not_match"):
            hit = bool(re.search(pattern, text)) if pattern else False
            if hit == (op == "match"):
                return True
        elif op == "equals":
            if text == expected:
                return True
        elif op in ("gte", "lte", "gt", "lt", "eq_num"):
            # 数值比较：值与期望都需可转 float，否则该条不命中（不伪造）。
            try:
                left, right = float(text), float(expected)
            except (ValueError, TypeError):
                continue
            if (op == "gte" and left >= right) or (op == "lte" and left <= right) \
                    or (op == "gt" and left > right) or (op == "lt" and left < right) \
                    or (op == "eq_num" and left == right):
                return True
        elif op == "contains":
            if expected and expected in text:
                return True
        elif op == "not_contains":
            if expected and expected not in text:
                return True
    # not_match / not_contains 对空值也成立：字段不存在时不参与命中性判定。
    if op in ("not_match", "not_contains") and not list(values):
        return True
    return False


def passes(card: dict, spec: dict) -> bool:
    """filter 条件按 AND 组合；无 filter 视为通过。"""
    for cond in (spec.get("filter") or []):
        if not isinstance(cond, dict):
            continue
        values = _values(card, str(cond.get("source") or "field"),
                         str(cond.get("field") or ""), str(cond.get("label") or ""))
        if not _match_any(values, cond):
            return False
    return True


def _cast(groups: tuple[str, ...], how: str) -> float | int | None:
    try:
        if how == "span" and len(groups) >= 2:
            return int(groups[1]) - int(groups[0])
        if how == "int":
            return int(groups[0])
        return float(groups[0])
    except (ValueError, TypeError, IndexError):
        return None


def extract_value(card: dict, spec: dict) -> float | int | None:
    """从 value 声明抽取排序值；无法解析返回 None（绝不填默认值）。"""
    value_spec = spec.get("value")
    if not isinstance(value_spec, dict):
        return None
    values = _values(card, str(value_spec.get("source") or "field"),
                     str(value_spec.get("field") or ""), str(value_spec.get("label") or ""))
    pattern = str(value_spec.get("pattern") or "")
    try:
        group = int(value_spec.get("group") or 1)
    except (TypeError, ValueError):
        group = 1
    how = str(value_spec.get("cast") or "float").lower()
    for text in values:
        m = re.search(pattern, text) if pattern else None
        if not m:
            continue
        groups = m.groups() or (m.group(0),)
        result = _cast(groups, how)
        if result is not None:
            return result
    return None


def rank(spec: dict, cards: list[dict]) -> list[dict]:
    """按声明筛选 + 排序，返回卡片列表。同值按 navId 升序保证确定性。"""
    selected = [card for card in cards if passes(card, spec)]
    sort_spec = spec.get("sort") if isinstance(spec.get("sort"), dict) else {}
    direction = str(sort_spec.get("direction") or "asc").lower()
    descending = direction.startswith("desc")
    missing = str(sort_spec.get("missing") or "skip").lower()

    pairs: list[tuple[dict, float | int]] = []
    for card in selected:
        value = extract_value(card, spec)
        if value is None:
            if missing == "last":
                pairs.append((card, float("inf") if not descending else float("-inf")))
            elif missing == "first":
                pairs.append((card, float("-inf") if not descending else float("inf")))
            continue  # 默认 skip：不清不楚的字段不进榜单
        pairs.append((card, value))

    # 并列策略：navId（默认，确定性）或 input（保持 navlinks 原始顺序）。
    tie_break = str(sort_spec.get("tieBreak") or "navId").lower()
    if tie_break == "input":
        pairs.sort(key=lambda p: (-p[1]) if descending else p[1])
    else:
        pairs.sort(key=lambda p: ((-p[1]) if descending else p[1],
                                  str(p[0].get("navId") or "")))
    try:
        limit = max(0, int(spec.get("limit") or DEFAULT_LIMIT))
    except (TypeError, ValueError):
        limit = DEFAULT_LIMIT
    return [card for card, _ in pairs[:limit]]


def build_views(root: Any, cards: list[dict], specs: list[dict] | None = None) -> dict:
    """构建期视图：键为 spec.viewKey（缺省为 slug），附 rankNav 供页面互跳。"""
    specs = load_specs(root) if specs is None else specs
    views: dict[str, Any] = {}
    for spec in specs:
        key = str(spec.get("viewKey") or spec["slug"])
        views[key] = rank(spec, cards)
    views["rankNav"] = [{"slug": str(s["slug"]),
                         "title": str(s.get("shortTitle") or s.get("title") or s["slug"])}
                        for s in specs]
    views["specs"] = specs
    views["collectionCount"] = len(specs)
    return views


def _site_base_url(root: Path) -> str:
    try:
        text = (root / "hugo.toml").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r'^\s*baseURL\s*=\s*"([^"]+)"', text, re.M)
    return str(m.group(1)) if m else ""


def _item_list_jsonld(items: list[dict], base_url: str) -> dict | None:
    entries = []
    for i, item in enumerate(items or [], start=1):
        if not isinstance(item, dict) or not item.get("navId"):
            continue
        entries.append({
            "@type": "ListItem", "position": i,
            "name": str(item.get("title") or item["navId"]),
            "url": f"{base_url.rstrip('/')}/nav/{item['navId']}/" if base_url else "",
        })
    if not entries:
        return None
    return {"@context": "https://schema.org", "@type": "ItemList", "itemListElement": entries}


def write_pages(root: Any, target: Path, report: dict, views: dict,
                jsonld_pages: dict | None = None, *, front_matter_fn=None,
                url_prefix: str = "/ranks/") -> int:
    """按配置写合集静态页；无条目不建空壳页。返回建页数。"""
    base = Path(root)
    target = Path(target)
    specs = views.get("specs") or []
    rank_nav = views.get("rankNav") or []
    base_url = _site_base_url(base)
    rank_dir = target / url_prefix.strip("/")
    created = 0
    for spec in specs:
        slug = str(spec["slug"])
        key = str(spec.get("viewKey") or slug)
        items = views.get(key) or []
        if not items:
            continue
        rank_note = str(spec.get("note") or "")
        rank_title = str(spec.get("title") or slug)
        nav_ids = [str(x.get("navId") or "") for x in items if isinstance(x, dict) and x.get("navId")]
        material_scene = build_scene_for_nav_ids(
            root, nav_ids, scope="compare", title=f"整榜创作素材：{rank_title}")
        params = {
            "title": rank_title,
            "layout": str(spec.get("layout") or "rank"),
            "url": f"{url_prefix}{slug}/",
            "description": rank_note or f"{rank_title}：按已核对套餐的客观参数排序。",
            "rankNote": rank_note,
            "items": items,
            "rankNav": rank_nav,
            "rankSlug": slug,
            "materialCopy": material_scene["copyText"],
        }
        fm = front_matter_fn(params) if front_matter_fn else (
            "---\n" + "\n".join(f"{k}: {json.dumps(v, ensure_ascii=False)}"
                                for k, v in params.items()) + "\n---\n")
        ld = _item_list_jsonld(items, base_url)
        if ld and jsonld_pages is not None:
            jsonld_pages[f"{url_prefix}{slug}/"] = ld
        rank_dir.mkdir(parents=True, exist_ok=True)
        (rank_dir / f"{slug}.md").write_text(fm + "\n", encoding="utf-8")
        created += 1
    report["generatedRankPages"] = created
    return created
