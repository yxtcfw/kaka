#!/usr/bin/env python3
"""生成创作素材包（纯标准库、默认 dry-run）。

输入：
  data/clean/key-facts.json
  data/clean/catalog.clean.json
  data/nav-details.json
  config/material-pack.json
输出：
  data/material-packs.json

纪律：
- 字段值只来自干净事实层与详情正文；缺失显式写「材料未提供」。
- copyText 不含办理链接/口令，供外部分发安全复制。
- 默认零写盘；--apply 才原子落盘。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from articles.run import REVIEW_STRUCTURES  # noqa: E402
from tree.store import atomic_write_json, load_json  # noqa: E402

SCHEMA = "material-pack/v1"
DEFAULT_CONFIG: dict[str, Any] = {
    "schema": "material-pack-config/v1",
    "missingText": "材料未提供",
    "bodyDigestChars": 500,
    "compareTopN": 10,
    "byOperatorTopN": 5,
    "byRegionTopN": 5,
    "pitfallTopN": 8,
    "pitfallFields": ["firstCharge", "contract", "denyCodes", "directedFlow", "ageRange"],
    "fields": {
        "operator": "运营商", "monthlyFee": "月租", "generalFlow": "通用流量",
        "directedFlow": "定向流量", "voiceMinutes": "通话", "ageRange": "年龄",
        "contract": "合约期", "firstCharge": "首充", "shipping": "配送",
        "activation": "激活", "regionLabel": "地区字段", "regionValue": "地区值",
        "regionKind": "地区口径", "allowCodes": "可发地区代码",
        "denyCodes": "禁发地区代码", "partialCodes": "部分限制地区代码",
        "specialCodes": "特殊地区代码", "costPerformance": "性价比",
    },
}
UNITS = {"monthlyFee": "元/月", "generalFlow": "GB", "directedFlow": "GB", "voiceMinutes": "分钟"}
REGION_KIND = {"allowlist": "可发地区", "denylist": "禁发地区",
               "partial": "部分限制", "special": "特殊地区", "unknown": "未分类"}
URL_RX = re.compile(r"https?://\S+|www\.\S+", re.I)
SENSITIVE_RX = re.compile(r"(?:口令|promoCode|share_id|tk=)[^\s，。；,;]*", re.I)
NUM_RX = re.compile(r"-?\d+(?:\.\d+)?")


def _sanitize(text: Any) -> str:
    value = str(text or "")
    value = URL_RX.sub("[链接已移除]", value)
    value = SENSITIVE_RX.sub("[参数已移除]", value)
    return " ".join(value.split())


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict, tuple)):
        return not value
    return False


def _format_value(key: str, value: Any, missing: str) -> str:
    if _is_missing(value):
        return missing
    if key == "costPerformance":
        try:
            return f"{float(value):.2f}"
        except (TypeError, ValueError):
            return str(value).strip()
    if key in ("allowCodes", "denyCodes", "partialCodes", "specialCodes"):
        return "、".join(str(x) for x in value) if isinstance(value, (list, tuple)) else str(value).strip()
    if key == "regionKind":
        text = str(value).strip()
        return REGION_KIND.get(text, text)
    if key in UNITS:
        text = str(value).strip()
        unit = UNITS[key]
        return text if unit in text else f"{text}{unit}"
    return _sanitize(value)


def _intro_text(intro: Any) -> str:
    if isinstance(intro, str):
        return intro
    if isinstance(intro, list):
        parts = []
        for item in intro:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("title") or ""))
            else:
                parts.append(str(item))
        return " ".join(p for p in parts if p)
    if isinstance(intro, dict):
        return str(intro.get("text") or intro.get("title") or "")
    return ""


def _cost_key(fact: dict) -> float:
    value = fact.get("costPerformance")
    match = NUM_RX.search(str(value or ""))
    return -float(match.group()) if match else 0.0


def make_card(fact: dict, detail: dict, cfg: dict, missing_counter: dict) -> dict:
    missing_text = str(cfg.get("missingText") or "材料未提供")
    fields: dict[str, str] = {}
    missing: list[str] = []
    for key, label in (cfg.get("fields") or {}).items():
        value = fact.get(key)
        if _is_missing(value):
            fields[str(label)] = missing_text
            missing.append(str(label))
            missing_counter[str(label)] = int(missing_counter.get(str(label)) or 0) + 1
        else:
            fields[str(label)] = _format_value(key, value, missing_text)
    body = " ".join([str(detail.get("body") or ""), _intro_text(detail.get("intro"))])
    body = _sanitize(body)
    digest_chars = int(cfg.get("bodyDigestChars") or 500)
    source_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]
    return {
        "navId": str(fact.get("navId") or ""),
        "title": _sanitize(fact.get("title") or detail.get("title") or ""),
        "fields": fields,
        "missing": missing,
        "bodyDigest": body[:digest_chars],
        "sourceHash": source_hash,
        "generatedAt": str(detail.get("generatedAt") or fact.get("generatedAt") or ""),
    }


def make_scene(scene_id: str, scope: str, title: str, nav_ids: list[str],
               cards_by_nav: dict[str, dict], cfg: dict, missing_counter: dict) -> dict:
    review_type = {"single": "review-single", "compare": "review-compare",
                   "pitfall": "review-pitfall"}[scope]
    cards = []
    seen: set[str] = set()
    for nav_id in nav_ids:
        nav_id = str(nav_id or "")
        if nav_id in seen or nav_id not in cards_by_nav:
            continue
        seen.add(nav_id)
        cards.append(make_card(cards_by_nav[nav_id], {"body": "", "intro": ""}, cfg, missing_counter))
    # 上面创建的是字段骨架；正文与来源 hash 在这里用真实 detail 覆盖。
    details = cfg["_details_by_nav"]
    fixed = []
    for card in cards:
        detail = details.get(card["navId"]) or {}
        body = " ".join([str(detail.get("body") or ""), _intro_text(detail.get("intro"))])
        body = _sanitize(body)
        card["bodyDigest"] = body[:int(cfg.get("bodyDigestChars") or 500)]
        card["sourceHash"] = hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]
        card["generatedAt"] = str(detail.get("generatedAt") or card["generatedAt"] or "")
        fixed.append(card)

    missing = sorted({m for c in fixed for m in c["missing"]})
    evidence = []
    for card in fixed:
        for field, value in list(card["fields"].items())[:6]:
            if value != str(cfg.get("missingText") or "材料未提供"):
                evidence.append({"navId": card["navId"], "field": field, "value": value})
        evidence = evidence[:80]

    lines = [f"【{title}】", f"写作结构：{REVIEW_STRUCTURES.get(review_type, '')}", "", "【卡片数据】"]
    for idx, card in enumerate(fixed, 1):
        lines.append(f"{idx}. {card['title']}（{card['navId']}）")
        for field, value in card["fields"].items():
            if value != str(cfg.get("missingText") or "材料未提供"):
                lines.append(f"   - {field}：{value}")
        if card["bodyDigest"]:
            lines.append(f"   - 正文摘录：{card['bodyDigest'][:240]}")
    lines.append("")
    lines.append("缺失字段：" + ("、".join(missing) if missing else "无"))
    lines.append("注意：只使用以上素材中的数字；素材未提供时写「材料未提供」，不得推测。")
    copy_text = "\n".join(lines)
    if "http://" in copy_text or "https://" in copy_text:
        copy_text = _sanitize(copy_text)

    return {
        "sceneId": scene_id,
        "scope": scope,
        "reviewType": review_type,
        "reviewStructure": REVIEW_STRUCTURES.get(review_type, ""),
        "title": title,
        "cards": fixed,
        "missing": missing,
        "evidence": evidence,
        "copyText": copy_text,
    }


def build_scene_for_nav_ids(root: Path, nav_ids: list[str], *, scope: str = "compare",
                            title: str = "多卡横评素材") -> dict:
    """按给定 navId 列表临时生成一个场景；供榜单页构建期注入复制素材。"""
    root = Path(root)
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_json(root / "config" / "material-pack.json", {}) or {})
    key_doc = load_json(root / "data" / "clean" / "key-facts.json", {}) or {}
    detail_doc = load_json(root / "data" / "nav-details.json", {}) or {}
    fact_by_nav = {str(x.get("navId") or ""): x for x in (key_doc.get("items") or [])
                   if isinstance(x, dict)}
    cfg["_details_by_nav"] = {str(x.get("navId") or ""): x for x in (detail_doc.get("pages") or [])
                              if isinstance(x, dict)}
    return make_scene("dynamic", scope, title, [str(x) for x in nav_ids],
                      fact_by_nav, cfg, {})


def build_material_packs(root: Path, *, now_fn=None, limit: int = 0) -> dict:
    root = Path(root)
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_json(root / "config" / "material-pack.json", {}) or {})
    key_doc = load_json(root / "data" / "clean" / "key-facts.json", {}) or {}
    catalog = load_json(root / "data" / "clean" / "catalog.clean.json", {}) or {}
    detail_doc = load_json(root / "data" / "nav-details.json", {}) or {}

    facts = [x for x in (key_doc.get("items") or []) if isinstance(x, dict)]
    details = [x for x in (detail_doc.get("pages") or []) if isinstance(x, dict)]
    fact_by_nav = {str(x.get("navId") or ""): x for x in facts}
    cfg["_details_by_nav"] = {str(x.get("navId") or ""): x for x in details}

    generated_at = str(key_doc.get("generatedAt") or "")
    missing_counter: dict[str, int] = {}

    singles: dict[str, dict] = {}
    single_ids = [str(x.get("navId") or "") for x in facts if x.get("navId")]
    if limit > 0:
        single_ids = single_ids[:limit]
    for nav_id in single_ids:
        fact = fact_by_nav[nav_id]
        singles[nav_id] = make_scene(
            nav_id, "single", f"单品测评素材：{fact.get('title') or nav_id}",
            [nav_id], fact_by_nav, cfg, missing_counter)

    compares: dict[str, dict] = {}
    top_n = int(cfg.get("compareTopN") or 10)
    ranked = [str(x) for x in (catalog.get("ranked") or []) if str(x)]
    compares["overall-top"] = make_scene(
        "overall-top", "compare", f"多卡横评素材：综合性价比前 {top_n}",
        ranked[:top_n], fact_by_nav, cfg, missing_counter)
    op_n = int(cfg.get("byOperatorTopN") or 5)
    for operator, nav_ids in (catalog.get("byOperator") or {}).items():
        compares[f"operator-{operator}"] = make_scene(
            f"operator-{operator}", "compare", f"多卡横评素材：{operator}前 {op_n}",
            list(nav_ids)[:op_n], fact_by_nav, cfg, missing_counter)
    region_n = int(cfg.get("byRegionTopN") or 5)
    for region, region_doc in (catalog.get("byRegion") or {}).items():
        if isinstance(region_doc, dict):
            nav_ids = list(region_doc.get("available") or [])[:region_n]
            region_name = str(region_doc.get("name") or region)
        else:
            nav_ids = list(region_doc or [])[:region_n]
            region_name = str(region)
        compares[f"region-{region}"] = make_scene(
            f"region-{region}", "compare", f"多卡横评素材：{region_name}可发前 {region_n}",
            nav_ids, fact_by_nav, cfg, missing_counter)

    pitfalls: dict[str, dict] = {}
    pitfall_n = int(cfg.get("pitfallTopN") or 8)
    for field in (cfg.get("pitfallFields") or []):
        selected = [x for x in facts if not _is_missing(x.get(field))]
        selected.sort(key=_cost_key)
        nav_ids = [str(x.get("navId") or "") for x in selected[:pitfall_n]]
        label = str((cfg.get("fields") or {}).get(field) or field)
        pitfalls[f"pitfall-{field}"] = make_scene(
            f"pitfall-{field}", "pitfall", f"避坑清单素材：{label}",
            nav_ids, fact_by_nav, cfg, missing_counter)

    detail_meta = detail_doc.get("_cleanMeta")
    detail_generated = (detail_meta.get("generatedAt") if isinstance(detail_meta, dict)
                        else str(detail_meta or ""))

    return {
        "schema": SCHEMA,
        "generatedAt": generated_at,
        "sourceVersion": {
            "keyFacts": str(key_doc.get("generatedAt") or ""),
            "catalog": str(catalog.get("generatedAt") or ""),
            "navDetails": str(detail_generated),
        },
        "stats": {
            "singleCount": len(singles),
            "compareCount": len(compares),
            "pitfallCount": len(pitfalls),
            "cardCount": len(facts),
            "missingByField": dict(sorted(missing_counter.items())),
        },
        "single": singles,
        "compare": compares,
        "pitfall": pitfalls,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="生成创作素材包（默认 dry-run）")
    parser.add_argument("--root", default=str(SCRIPTS.parent), help="实例仓根目录")
    parser.add_argument("--apply", action="store_true", help="实际写 data/material-packs.json")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 张卡（0=全部）")
    args = parser.parse_args(argv)

    doc = build_material_packs(Path(args.root), limit=args.limit)
    report = {
        "schema": SCHEMA,
        "applied": bool(args.apply),
        "limit": args.limit,
        "stats": doc["stats"],
        "output": "data/material-packs.json",
    }
    if args.apply:
        atomic_write_json(Path(args.root) / "data" / "material-packs.json", doc)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
