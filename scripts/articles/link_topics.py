#!/usr/bin/env python3
"""nav↔问题树自动关联（A 类规则 + B 类执行）。

从 data/tree.json 的 concept slug 取主题，按 config/nav-topic-rules.json 的高精度
特征词对 data/navlinks.json 的卡片打分，每主题取 topN，把 topic:<slug> 写进 tags。
纪律：只增不删标签；无证据不关联、不伪造、不产数字、不调模型、不改门禁阈值；
默认 dry-run 零写盘，只有 --apply 才原子写 navlinks.json 与证据报告并留快照。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree.store import atomic_write_json, load_json  # noqa: E402

STAGE = "link_topics"
DEFAULT_RULES: dict[str, Any] = {
    "schema": "rules/nav-topic-link/v1",
    "topN": 3,
    "minFeatureHits": 1,
    "scoreWeights": {"surface": 4, "body": 2, "price": 2, "data": 2},
    "featureTerms": {},
    "reportPath": "reports/nav-topics.json",
}
_PRICE_RE = re.compile(r"(\d+)\s*元")
_DATA_RE = re.compile(r"(\d+)\s*[Gg]")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_rules(root: Any, path: str | None = None) -> dict:
    """读取 A 类关联规则；缺文件/非法 JSON 回退默认（零关联）。"""
    fp = Path(root) / (path or "config/nav-topic-rules.json")
    doc = load_json(fp, {})
    if not isinstance(doc, dict):
        doc = {}
    rules = dict(DEFAULT_RULES)
    rules.update(doc)
    weights = dict(DEFAULT_RULES["scoreWeights"])
    weights.update(doc.get("scoreWeights") or {})
    rules["scoreWeights"] = weights
    terms = doc.get("featureTerms")
    rules["featureTerms"] = terms if isinstance(terms, dict) else {}
    return rules


def _feature_terms(concept: dict, rules: dict) -> list[str]:
    """优先取 A 类规则的高精度词；未配置时回退 altLabel（长度≥2）。"""
    slug = str(concept.get("slug") or "")
    configured = (rules.get("featureTerms") or {}).get(slug)
    if isinstance(configured, list):
        return [str(t).strip() for t in configured if str(t).strip()]
    return [str(t).strip() for t in (concept.get("altLabel") or [])
            if len(str(t).strip()) >= 2]


def _surface_text(item: dict) -> str:
    parts = [str(item.get("title") or ""), str(item.get("summary") or "")]
    parts.extend(str(t) for t in (item.get("tags") or []))
    return " ".join(parts)


def _score_card(item: dict, body: str, terms: list[str], keywords: str,
                rules: dict) -> dict:
    """返回单卡打分与证据；证据只含命中的词/字段，不含模型或推断数字。"""
    surface = _surface_text(item)
    surface_hits = [t for t in terms if t in surface]
    body_hits = [t for t in terms if t in body]
    kw_prices = set(_PRICE_RE.findall(keywords))
    kw_data = set(_DATA_RE.findall(keywords))
    card_prices = set(_PRICE_RE.findall(surface + " " + body))
    card_data = set(_DATA_RE.findall(surface))
    price_hits = sorted(kw_prices & card_prices)
    data_hits = sorted(kw_data & card_data)
    w = rules["scoreWeights"]
    score = (int(w.get("surface", 4)) * len(surface_hits)
             + int(w.get("body", 2)) * len(body_hits)
             + int(w.get("price", 2)) * len(price_hits)
             + int(w.get("data", 2)) * len(data_hits))
    return {
        "navId": str(item.get("navId") or ""),
        "score": score,
        "surfaceHits": surface_hits,
        "bodyHits": body_hits,
        "priceHits": price_hits,
        "dataHits": data_hits,
    }


def plan_links(root: Any, rules: dict | None = None) -> tuple[dict, dict]:
    """只计算不写盘：返回 (新 nav 文档, 证据报告)。"""
    base = Path(root)
    rules = rules or load_rules(base)
    nav_doc = load_json(base / "data" / "navlinks.json", {})
    tree_doc = load_json(base / "data" / "tree.json", {})
    details_doc = load_json(base / "data" / "nav-details.json", {})
    if not isinstance(nav_doc, dict):
        nav_doc = {}
    items = nav_doc.get("items") or []
    items = [it for it in items if isinstance(it, dict)]
    details = {
        str(p.get("navId") or ""): p
        for p in (details_doc.get("pages") or [])
        if isinstance(p, dict) and p.get("navId")
    }

    top_n = max(0, int(rules.get("topN") or 3))
    min_hits = max(1, int(rules.get("minFeatureHits") or 1))
    next_doc = dict(nav_doc)
    next_items = []
    for it in items:
        next_items.append(dict(it, tags=list(it.get("tags") or [])))
    next_doc["items"] = next_items
    by_id = {str(it.get("navId") or ""): it for it in next_items}

    topics: list[dict] = []
    no_evidence: list[str] = []
    added = 0
    for concept in (tree_doc.get("concepts") or []):
        if not isinstance(concept, dict):
            continue
        slug = str(concept.get("slug") or "")
        if not slug.startswith("topic:"):
            continue
        terms = _feature_terms(concept, rules)
        keywords = " ".join(str(k) for k in (concept.get("keywords") or []))
        ranked: list[dict] = []
        for item in items:
            body = str(details.get(str(item.get("navId") or ""), {}).get("body") or "")
            scored = _score_card(item, body, terms, keywords, rules)
            if len(scored["surfaceHits"]) + len(scored["bodyHits"]) < min_hits:
                continue
            ranked.append(scored)
        ranked.sort(key=lambda x: (-x["score"], x["navId"]))
        chosen = ranked[:top_n]
        if not chosen:
            no_evidence.append(slug)
        selected_ids: list[str] = []
        for hit in chosen:
            target = by_id.get(hit["navId"])
            if target is None:
                continue
            tags = target["tags"]
            if slug not in tags:
                tags.append(slug)
                added += 1
            selected_ids.append(hit["navId"])
        topics.append({
            "slug": slug,
            "questionId": str(concept.get("id") or ""),
            "featureTerms": terms,
            "candidateCount": len(ranked),
            "selected": selected_ids,
            "evidence": chosen,
        })

    report = {
        "schema": "nav-topic-link-report/v1",
        "stage": STAGE,
        "generatedAt": _now(),
        "dryRun": True,
        "ok": True,
        "topN": top_n,
        "added": added,
        "topics": topics,
        "noEvidence": no_evidence,
        "note": "featureTerms 高精度命中才打标；claim-risk 等零证据主题只报告不伪造。",
    }
    return next_doc, report


def _write_with_mode(path: Path, doc: dict) -> None:
    """原子写并保留原文件权限（真实仓 navlinks.json 为 0600）。"""
    old_mode = path.stat().st_mode & 0o777 if path.exists() else None
    atomic_write_json(path, doc)
    if old_mode is not None:
        os.chmod(path, old_mode)


def run_link_topics(
    root: Any,
    *,
    dry_run: bool = True,
    rules: dict | None = None,
    now_fn=None,
) -> dict:
    """入口：dry-run 零写盘；apply 时留快照、原子写 navlinks 与证据报告。"""
    base = Path(root)
    rules = rules or load_rules(base)
    next_doc, report = plan_links(base, rules)
    report["dryRun"] = bool(dry_run)
    if dry_run:
        report["wrote"] = []
        return report

    stamp = (now_fn or _now)().replace(":", "-")
    snap_dir = base / "snapshots" / f"before-link-topics-{stamp}"
    snap_dir.mkdir(parents=True, exist_ok=True)
    source = base / "data" / "navlinks.json"
    snapshot = None
    if source.is_file():
        shutil.copyfile(source, snap_dir / "navlinks.json")
        snapshot = str(snap_dir.relative_to(base) / "navlinks.json")

    _write_with_mode(source, next_doc)
    report_path = base / str(rules.get("reportPath") or DEFAULT_RULES["reportPath"])
    report["wrote"] = ["data/navlinks.json", str(report_path.relative_to(base))]
    report["snapshot"] = snapshot
    atomic_write_json(report_path, report)
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="nav↔问题树自动关联（默认 dry-run 零写盘）")
    parser.add_argument("--root", default=str(SCRIPTS.parent), help="实例仓根目录")
    parser.add_argument("--apply", action="store_true", help="实际写盘；默认 dry-run")
    parser.add_argument("--rules", default=None, help="规则文件相对路径")
    args = parser.parse_args(argv)
    rules = load_rules(args.root, args.rules)
    report = run_link_topics(args.root, dry_run=not args.apply, rules=rules)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
