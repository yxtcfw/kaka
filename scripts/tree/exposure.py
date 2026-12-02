"""tree.exposure —— 曝光回流归因与新候选词面（纯函数、零写盘）。

纪律：
- 只消费 metrics/v1 的真实页面键与已有数据（navlinks / nav-details / articles / tree），
  不联网、不写盘、不伪造词面。
- 已有问题靠 page → navId / articleId / questionId 归因，输出曝光权重供加权与留痕。
- 无归属的高曝光页只从页面已有标题、摘要、标签中挑命中问题类正则的真实词面，
  作为 exposure:<provider> 来源的候选信号交给 questions 引擎；阈值由 A 类配置决定。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

from .store import load_json

STAGE = "exposure"
DEFAULT_CONFIG = {
    "schema": "rules/exposure-questions/v1",
    "enabled": False,
    "minImpressions": 1000,
    "minClicks": 0,
    "maxTermsPerPage": 3,
    "maxSignalsPerRun": 30,
    "sourcePrefix": "exposure",
    "allowNewTerms": True,
    "pagePrefixes": ["/nav/", "/articles/", "/topics/"],
}


def load_config(root: Any) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    loaded = load_json(Path(root) / "config" / "exposure-questions.json", {})
    if isinstance(loaded, dict):
        cfg.update(loaded)
    return cfg


def _number(value: Any) -> float:
    try:
        number = float(value or 0)
        return number if number == number and number == number else 0.0
    except (TypeError, ValueError):
        return 0.0


def _page_key(value: Any) -> str:
    text = str(value or "").strip().split("?", 1)[0].split("#", 1)[0]
    return text.rstrip("/") if len(text) > 1 else text


def _class_patterns(rules: dict) -> tuple[re.Pattern, ...]:
    patterns = []
    for row in (rules.get("questionClasses") or []) if isinstance(rules, dict) else []:
        if not isinstance(row, dict):
            continue
        raw = str(row.get("pattern") or "").strip()
        if not raw:
            continue
        try:
            patterns.append(re.compile(raw))
        except re.error:
            continue
    return tuple(patterns)


def _matches(term: str, patterns: tuple[re.Pattern, ...]) -> bool:
    return any(p.search(term) for p in patterns)


def _indexes(nav_doc, details_doc, articles_doc, tree_doc) -> dict:
    nav = {}
    for item in ((nav_doc or {}).get("items") or []):
        if isinstance(item, dict) and item.get("navId"):
            nav[str(item["navId"])] = item
    details = {}
    for page in ((details_doc or {}).get("pages") or []):
        if isinstance(page, dict) and page.get("navId"):
            details[str(page["navId"])] = page
    articles = {}
    for article in ((articles_doc or {}).get("articles") or []):
        if isinstance(article, dict) and article.get("id"):
            articles[str(article["id"])] = article
    concepts = {}
    for concept in ((tree_doc or {}).get("concepts") or []):
        if not isinstance(concept, dict) or not concept.get("id"):
            continue
        cid = str(concept["id"])
        concepts[cid] = concept
        if concept.get("slug"):
            concepts[str(concept["slug"])] = concept
    return {"nav": nav, "details": details, "articles": articles, "concepts": concepts}


def _concept_ids_for_nav(nav: dict, concepts: dict) -> list[str]:
    found = []
    for tag in (nav.get("tags") or []):
        cid = concepts.get(str(tag))
        if isinstance(cid, dict) and cid.get("id") and cid["id"] not in found:
            found.append(str(cid["id"]))
    return found


def _terms_from_nav(nav: dict, detail: dict | None, patterns: tuple[re.Pattern, ...]) -> list[str]:
    candidates = [nav.get("title"), nav.get("summary")]
    candidates.extend(t for t in (nav.get("tags") or []) if not str(t).startswith("topic:"))
    for block in ((detail or {}).get("intro") or []):
        if not isinstance(block, dict):
            continue
        candidates.append(block.get("title"))
        candidates.append(block.get("text"))
    out = []
    for raw in candidates:
        text = str(raw or "").strip()
        if text and text not in out and _matches(text, patterns):
            out.append(text)
    return out


def build_exposure(
    root: Any,
    metrics_doc: Any,
    *,
    rules_doc: Any = None,
    config: dict | None = None,
    now_fn: Callable[[], str] | None = None,
    nav_doc: Any = None,
    details_doc: Any = None,
    articles_doc: Any = None,
    tree_doc: Any = None,
) -> dict:
    """归因曝光行，返回 {weights, signals, stats, skipped, reason}。零写盘。"""
    cfg = dict(DEFAULT_CONFIG, **(config if isinstance(config, dict) else load_config(root)))
    result: dict[str, Any] = {
        "stage": STAGE, "weights": {}, "signals": [], "skipped": False, "reason": "",
        "stats": {"rows": 0, "attributed": 0, "newTerms": 0, "belowThreshold": 0,
                  "unattributed": 0},
    }
    if not cfg.get("enabled"):
        result["skipped"] = True
        result["reason"] = "exposure-questions: disabled"
        return result
    rows = (metrics_doc.get("rows") or []) if isinstance(metrics_doc, dict) else []
    result["stats"]["rows"] = len(rows)
    if not rows:
        result["skipped"] = True
        result["reason"] = "no-metrics-rows"
        return result

    rules = rules_doc if isinstance(rules_doc, dict) else load_json(
        Path(root) / "config" / "question-tree-rules.json", {})
    if not isinstance(rules, dict):
        rules = {}
    patterns = _class_patterns(rules)
    idx = _indexes(
        nav_doc if nav_doc is not None else load_json(Path(root) / "data" / "navlinks.json", {}),
        details_doc if details_doc is not None else load_json(Path(root) / "data" / "nav-details.json", {}),
        articles_doc if articles_doc is not None else load_json(Path(root) / "data" / "articles.json", {}),
        tree_doc if tree_doc is not None else load_json(Path(root) / "data" / "tree.json", {}),
    )
    today = str((now_fn or (lambda: ""))())[:10]
    provider = str((metrics_doc or {}).get("provider") or "unknown")
    min_impressions = _number(cfg.get("minImpressions"))
    min_clicks = _number(cfg.get("minClicks"))
    prefixes = tuple(str(x) for x in (cfg.get("pagePrefixes") or []) if str(x).startswith("/"))
    source = f"{cfg.get('sourcePrefix') or 'exposure'}:{provider}"

    for row in rows:
        if not isinstance(row, dict):
            continue
        impressions = _number(row.get("impressions"))
        clicks = _number(row.get("clicks"))
        qualified = impressions >= min_impressions or (min_clicks > 0 and clicks >= min_clicks)
        if not qualified:
            result["stats"]["belowThreshold"] += 1
            continue
        page = _page_key(row.get("page"))
        if prefixes and not page.startswith(prefixes):
            continue
        targets: list[str] = []
        terms: list[str] = []
        if page.startswith("/nav/"):
            nav_id = page[len("/nav/"):]
            nav = idx["nav"].get(nav_id)
            if nav:
                targets = _concept_ids_for_nav(nav, idx["concepts"])
                if not targets and cfg.get("allowNewTerms"):
                    terms = _terms_from_nav(nav, idx["details"].get(nav_id), patterns)
        elif page.startswith("/articles/"):
            article = idx["articles"].get(page[len("/articles/"):])
            if article:
                targets = [str(cid) for cid in (article.get("questionId") or [])
                           if str(cid) in idx["concepts"]]
                if not targets and cfg.get("allowNewTerms"):
                    title = str(article.get("title") or "").strip()
                    if title and _matches(title, patterns):
                        terms = [title]
        elif page.startswith("/topics/"):
            cid = page[len("/topics/"):]
            if cid in idx["concepts"]:
                targets = [cid]
        for cid in targets:
            if cid not in result["weights"]:
                result["weights"][cid] = {"impressions": 0.0, "clicks": 0.0, "pages": []}
            bucket = result["weights"][cid]
            bucket["impressions"] += impressions
            bucket["clicks"] += clicks
            if page not in bucket["pages"]:
                bucket["pages"].append(page)
        if targets:
            result["stats"]["attributed"] += 1
            continue
        if terms:
            result["stats"]["unattributed"] += 1
        max_terms = max(0, int(cfg.get("maxTermsPerPage") or 0))
        max_signals = max(0, int(cfg.get("maxSignalsPerRun") or 0))
        seen = {str(s["term"]) for s in result["signals"]}
        for term in terms[:max_terms]:
            if len(result["signals"]) >= max_signals:
                break
            if term in seen:
                continue
            seen.add(term)
            result["signals"].append({
                "term": term,
                "source": source,
                "query": page,
                "collectedAt": today,
                "exposure": {"page": page, "impressions": impressions, "clicks": clicks},
            })
            result["stats"]["newTerms"] += 1
    return result


def merge_exposure_signals(signals_doc: Any, exposure: dict) -> dict:
    """把曝光词面追加到 signals/v1 的内存副本；同 term 已有词条不覆盖、不重复。"""
    from collect import merge_signals

    base = signals_doc if isinstance(signals_doc, dict) else {}
    items = list(base.get("items") or []) if isinstance(base.get("items"), list) else []
    merged, _ = merge_signals({"items": items}, exposure.get("signals") or [])
    doc = dict(base)
    doc["items"] = merged
    return doc
