#!/usr/bin/env python3
"""数据质量层：从列表/详情提取关键信息，清洗、分类、排序并产出干净数据。

纪律：
- 纯函数清洗 + 显式写盘；不联网、不调模型、不静默丢弃。
- raw 数据只用于审计与重跑；--apply 时先快照 raw 到 .local/raw-backup/。
- 行业字段标签全部来自 config/data-quality.json；骨架代码不内置行业词。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import cost_perf  # noqa: E402
import regions  # noqa: E402
from catalog._common import (  # noqa: E402
    normalize_region_intro, normalize_title, normalize_voice_text, url_key,
)

CLEAN_DIR = Path("data") / "clean"


def load_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {} if default is None else default


def atomic_write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def clean_text(value: Any) -> str:
    text = str(value or "").replace("\u3000", " ").strip()
    return re.sub(r"\s+", " ", text).rstrip(" ·-–—、，,：:；;")


def first_number(value: Any) -> str:
    matched = re.search(r"\d+(?:\.\d+)?", str(value or ""))
    return matched.group(0) if matched else ""


def field_value(body: str, labels: list[str]) -> str:
    lines = [line.strip() for line in str(body or "").splitlines() if line.strip()]
    for label in sorted((str(x) for x in labels if str(x).strip()), key=len, reverse=True):
        for line in lines:
            if line.startswith(label):
                rest = line[len(label):].strip().lstrip("：:").strip()
                return clean_text(rest)
    return ""


def infer_operator(nav: dict, detail: dict, cfg: dict) -> str:
    current = clean_text(nav.get("operator"))
    if current:
        return current
    body = str(detail.get("body") or "")
    labelled = field_value(body, cfg.get("operatorLabels") or [])
    if labelled:
        for rule in cfg.get("operatorPatterns") or []:
            if not isinstance(rule, dict):
                continue
            if str(rule.get("pattern") or "") in labelled:
                return str(rule.get("operator") or "")
        return labelled.split()[0]
    title = str(nav.get("title") or "")
    for rule in cfg.get("operatorPatterns") or []:
        if not isinstance(rule, dict):
            continue
        pattern = str(rule.get("pattern") or "")
        if pattern and pattern in title:
            return str(rule.get("operator") or "")
    return ""


def extract_key_facts(nav: dict, detail: dict, cfg: dict,
                      regions_cfg: dict, lexicon: dict, image: str) -> dict:
    body = str(detail.get("body") or "")
    title = normalize_title(nav.get("title"))
    spec = nav.get("spec") if isinstance(nav.get("spec"), dict) else {}

    fee = clean_text(spec.get("monthlyFee")) or field_value(body, cfg.get("feeLabels") or [])
    if not fee:
        fee = first_number(re.search(r"(\d+(?:\.\d+)?)元", title).group(0)
                           if re.search(r"(\d+(?:\.\d+)?)元", title) else "")
    flow = clean_text(spec.get("generalFlow")) or field_value(body, cfg.get("generalFlowLabels") or [])
    if not flow:
        flow = first_number(re.search(r"(\d+(?:\.\d+)?)G", title).group(0)
                            if re.search(r"(\d+(?:\.\d+)?)G", title) else "")
    voice_match = re.search(r"\+(\d+(?:\.\d+)?)分钟", title)
    minutes = (field_value(body, cfg.get("voiceLabels") or []) or
               (voice_match.group(1) if voice_match else ""))

    statement = regions.extract_region_statement(body, lexicon)
    classification = regions.classify_nav(nav, statement, regions_cfg, lexicon)

    card = dict(nav)
    card["spec"] = dict(spec)
    if fee and not card["spec"].get("monthlyFee"):
        card["spec"]["monthlyFee"] = fee
    if flow and not card["spec"].get("generalFlow"):
        card["spec"]["generalFlow"] = flow
    card["spec"]["costPerformance"] = cost_perf.cost_performance(card)

    return {
        "navId": str(nav.get("navId") or ""),
        "title": title,
        "operator": infer_operator(nav, detail, cfg),
        "monthlyFee": fee,
        "generalFlow": flow,
        "directedFlow": field_value(body, cfg.get("directedFlowLabels") or []),
        "voiceMinutes": minutes,
        "ageRange": field_value(body, cfg.get("ageLabels") or []) or clean_text(spec.get("ageRange")),
        "contract": field_value(body, cfg.get("contractLabels") or []),
        "firstCharge": field_value(body, cfg.get("firstChargeLabels") or []),
        "shipping": field_value(body, cfg.get("shippingLabels") or []),
        "activation": field_value(body, cfg.get("activationLabels") or []),
        "regionLabel": statement.get("label") or "",
        "regionValue": statement.get("value") or "",
        "regionKind": classification.get("kind") or "unknown",
        "allowCodes": classification.get("allowCodes") or [],
        "denyCodes": classification.get("denyCodes") or [],
        "partialCodes": classification.get("partialCodes") or [],
        "specialCodes": classification.get("specialCodes") or [],
        "unmatchedTokens": classification.get("unmatched") or [],
        "urlKey": url_key(nav.get("url")),
        "url": str(nav.get("url") or ""),
        "image": image,
        "costPerformance": card["spec"]["costPerformance"],
        "hasDetail": bool(body.strip()),
    }


def detect_conflicts(nav: dict, regions_cfg: dict, facts: dict) -> dict | None:
    title_codes = regions.title_region_codes(nav, regions_cfg)
    if not title_codes:
        return None
    title_set = set(title_codes)
    kind = facts.get("regionKind")
    if kind == "allowlist" and facts.get("allowCodes"):
        body_set = set(facts["allowCodes"])
        if not title_set & body_set:
            return {"reason": "title-body-region-conflict",
                    "titleCodes": title_codes, "bodyCodes": sorted(body_set)}
    if kind == "denylist" and title_set & set(facts.get("denyCodes") or []):
        return {"reason": "title-denied-by-body",
                "titleCodes": title_codes, "bodyDenyCodes": facts["denyCodes"]}
    return None


def clean_detail(detail: dict, lexicon: dict) -> dict:
    page = dict(detail)
    body = str(detail.get("body") or "")
    body, _ = normalize_voice_text(body)
    page["body"] = body
    page["intro"] = normalize_region_intro(detail.get("intro"), lexicon)
    page["bodyHash"] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    page["title"] = normalize_title(detail.get("title"))
    return page


def build_clean_bundle(root: Path, *, apply: bool = False) -> dict:
    cfg = load_json(root / "config" / "data-quality.json", {})
    regions_cfg = regions.load_region_config(root)
    lexicon = regions.load_lexicon(root)

    raw_nav_doc = load_json(root / "data" / "navlinks.json", {})
    raw_detail_doc = load_json(root / "data" / "nav-details.json", {})
    raw_items = raw_nav_doc.get("items") or []
    detail_map = {str(p.get("navId")): p
                  for p in (raw_detail_doc.get("pages") or []) if isinstance(p, dict)}
    image_doc = load_json(root / "data" / "nav-images.json", {})
    image_map = {str(i.get("navId")): str(i.get("image") or "")
                 for i in (image_doc.get("items") or []) if isinstance(i, dict)}

    accepted: list[dict] = []
    facts: list[dict] = []
    rejects: list[dict] = []
    conflicts: list[dict] = []
    warnings: list[dict] = []
    seen_url: set[str] = set()

    excluded = [str(x).lower() for x in (cfg.get("excludedTitlePatterns") or [])]
    required = [str(x) for x in (cfg.get("requiredFields") or [])]

    for raw in raw_items:
        if not isinstance(raw, dict):
            rejects.append({"navId": "", "reason": "invalid-item", "raw": str(raw)[:200]})
            continue
        nav_id = str(raw.get("navId") or "")
        title = str(raw.get("title") or "")
        if any(not str(raw.get(key) or "").strip() for key in required):
            rejects.append({"navId": nav_id, "reason": "missing-required-field",
                            "title": title})
            continue
        if any(pattern in title.lower() for pattern in excluded):
            rejects.append({"navId": nav_id, "reason": "non-flowcard-category",
                            "title": title})
            continue
        detail = detail_map.get(nav_id, {})
        extracted = extract_key_facts(raw, detail, cfg, regions_cfg, lexicon,
                                      image_map.get(nav_id, ""))
        ukey = extracted["urlKey"]
        if ukey and ukey in seen_url:
            rejects.append({"navId": nav_id, "reason": "duplicate-url",
                            "urlKey": ukey, "title": title})
            continue
        if ukey:
            seen_url.add(ukey)

        card = dict(raw)
        card["title"] = extracted["title"]
        card["urlKey"] = ukey
        card["clean"] = extracted
        accepted.append(card)
        facts.append(extracted)

        if not extracted["operator"]:
            warnings.append({"navId": nav_id, "rule": "DQ001",
                             "detail": "operator missing; kept as 未分类"})
        if not extracted["hasDetail"]:
            warnings.append({"navId": nav_id, "rule": "DQ002",
                             "detail": "detail body missing; no fact extraction"})
        for token in extracted["unmatchedTokens"]:
            warnings.append({"navId": nav_id, "rule": "DQ003",
                             "detail": "unmatched region token", "token": token})
        conflict = detect_conflicts(raw, regions_cfg, extracted)
        if conflict:
            conflicts.append({"navId": nav_id, "title": title, **conflict})

    ranked = cost_perf.rank_cards(accepted)
    rank_ids = [str(c.get("navId") or "") for c in ranked]
    accepted_ids = set(rank_ids)

    clean_pages = [clean_detail(detail_map[nav_id], lexicon)
                   for nav_id in rank_ids if nav_id in detail_map]
    region_view = regions.build_region_views(ranked, clean_pages, regions_cfg, lexicon)

    by_operator: dict[str, list[str]] = defaultdict(list)
    for fact in facts:
        if str(fact.get("navId") or "") not in accepted_ids:
            continue
        by_operator[str(fact.get("operator") or "未分类")].append(str(fact["navId"]))

    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    nav_clean = {
        "schema": "navlinks.clean/v1",
        "sourceSchema": raw_nav_doc.get("schema") or "navlinks/v5",
        "generatedAt": generated_at,
        "items": ranked,
    }
    detail_clean = {
        "schema": "nav-details.clean/v1",
        "sourceSchema": raw_detail_doc.get("schema") or "nav-details/v1",
        "generatedAt": generated_at,
        "pages": clean_pages,
    }
    by_region = {}
    for prov in region_view.get("provinces") or []:
        by_region[str(prov.get("code"))] = {
            "name": prov.get("name") or "",
            "available": prov.get("available") or [],
            "cityLimited": prov.get("cityLimited") or [],
            "blocked": prov.get("blocked") or [],
        }
    catalog = {
        "schema": "clean-catalog/v1",
        "generatedAt": generated_at,
        "sortRule": cfg.get("sort") or {},
        "ranked": rank_ids,
        "all": rank_ids,
        "byOperator": dict(by_operator),
        "byRegion": by_region,
        "specialRegions": (region_view.get("summary") or {}).get("specialRegions") or {},
    }
    report = {
        "schema": "data-quality-report/v1",
        "generatedAt": generated_at,
        "counts": {
            "rawItems": len(raw_items),
            "accepted": len(accepted),
            "rejected": len(rejects),
            "warnings": len(warnings),
            "conflicts": len(conflicts),
            "unclassifiedOperators": sum(1 for w in warnings if w.get("rule") == "DQ001"),
            "missingDetails": sum(1 for w in warnings if w.get("rule") == "DQ002"),
            "unmatchedTokens": sum(1 for w in warnings if w.get("rule") == "DQ003"),
        },
        "sortRule": cfg.get("sort") or {},
        "rejectReasons": dict((reason, sum(1 for r in rejects if r.get("reason") == reason))
                              for reason in sorted({str(r.get("reason") or "") for r in rejects})),
        "rawUnmatchedTokens": (region_view.get("summary") or {}).get("unmatchedTokens") or {},
    }

    clean_dir = root / CLEAN_DIR
    outputs = {
        clean_dir / "navlinks.clean.json": nav_clean,
        clean_dir / "nav-details.clean.json": detail_clean,
        clean_dir / "key-facts.json": {"schema": "key-facts/v1",
                                      "generatedAt": generated_at, "items": facts},
        clean_dir / "catalog.clean.json": catalog,
        clean_dir / "regions.clean.json": region_view,
        clean_dir / "quality-report.json": report,
        clean_dir / "rejects.json": {"schema": "dq-rejects/v1", "items": rejects},
        clean_dir / "conflicts.json": {"schema": "dq-conflicts/v1", "items": conflicts},
        clean_dir / "warnings.json": {"schema": "dq-warnings/v1", "items": warnings},
    }
    for path, doc in outputs.items():
        atomic_write_json(path, doc)

    applied: list[str] = []
    if apply:
        stamp = generated_at.replace(":", "").replace("+", "Z")
        snapshot = root / ".local" / "raw-backup" / stamp
        snapshot.mkdir(parents=True, exist_ok=True)
        for name in ("navlinks.json", "nav-details.json"):
            source = root / "data" / name
            if source.exists():
                shutil.copyfile(source, snapshot / name)
        applied_nav = dict(raw_nav_doc)
        applied_nav["items"] = ranked
        applied_nav["_cleanMeta"] = {"generatedAt": generated_at,
                                      "snapshot": str(snapshot.relative_to(root))}
        applied_detail = dict(raw_detail_doc)
        applied_detail["pages"] = clean_pages
        applied_detail["_cleanMeta"] = applied_nav["_cleanMeta"]
        atomic_write_json(root / "data" / "navlinks.json", applied_nav)
        atomic_write_json(root / "data" / "nav-details.json", applied_detail)
        applied = [str(snapshot.relative_to(root)), "data/navlinks.json", "data/nav-details.json"]

    return {"ok": True, "report": report, "applied": applied,
            "outputs": [str(p.relative_to(root)) for p in outputs]}


def main() -> int:
    parser = argparse.ArgumentParser(description="提取关键信息、清洗分类并产出干净数据")
    parser.add_argument("--root", default=".", help="仓库根目录")
    parser.add_argument("--apply", action="store_true",
                        help="快照 raw 后用干净数据覆盖 navlinks/nav-details")
    args = parser.parse_args()
    result = build_clean_bundle(Path(args.root).resolve(), apply=args.apply)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
