"""articles.run —— 文章创作编排（N6）。

顺序：nav 事实层闸 → 人工稿保护 → 命题卡 → nav 详情页选料 → 事实清单 →
模型草稿 → 内容质量门禁 → 成功才写 articles.json。创作输入为内容树 +
nav 详情页事实层 + prompt 风格；调研由 prompt 声明，模型有能力可自行补充背景，
无能力则跳过，不落盘、不进事实层、不产数字。
任何失败都跳过并留痕，不写兜底模板、不覆盖人工稿、不伪造事实或数字。
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from tree.store import atomic_write_json, load_json

from .briefs import compose_brief, load_brief_config
from .facts import (build_fact_sheet, build_material_pack, fact_sheet_digest,
                    load_fact_config, rank_nav_pages_for_node)
from .quality import check_content_quality, load_quality_config, quality_failure
from .nav_selector import load_selection_config, select_nav_ids
from .writer import compose_bundle, load_article_config

STAGE = "write-articles"

DEFAULT_RULES = {
    "schema": "article-rules/v1",
    "protectedOrigins": ["manual"],
    "skipNodeIds": [],
    "forceRegenerateNodeIds": [],
    "minBodyChars": 0,
    "bannedTitlePatterns": [],
    "bannedBodyPhrases": [],
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _nav_details_passed(details_doc: dict | None) -> tuple[bool, str]:
    """事实层闸：nav-details.json 至少有一个带正文的页面。"""
    pages = ((details_doc or {}).get("pages") or [])
    for page in pages:
        if not isinstance(page, dict):
            continue
        if str(page.get("body") or "").strip() or str(page.get("intro") or "").strip():
            return True, ""
    return False, "事实层闸未达标：nav-details.json 无带正文的页面"


def _tree_context(node: dict, node_by_id: dict, tree_doc: dict | None) -> str:
    """内容树上下文：当前节点路径 + 兄弟/子节点标题，供模型理解结构。"""
    label = str(node.get("label") or node.get("topic") or "")
    topic = str(node.get("topic") or label)
    keywords = ", ".join(str(k) for k in (node.get("keywords") or [])[:8])
    parent_id = str(node.get("parent") or "")
    parent = str((node_by_id.get(parent_id) or {}).get("label") or "")
    root_label = str(((tree_doc or {}).get("root") or {}).get("label") or "")
    children = [str((node_by_id.get(str(c)) or {}).get("label") or c)
                for c in (node.get("children") or [])[:6]]
    parts = [f"当前节点：{label}（主题：{topic}）"]
    if root_label:
        parts.append(f"站点根：{root_label}")
    if parent:
        parts.append(f"父节点：{parent}")
    if keywords:
        parts.append(f"关键词：{keywords}")
    if children:
        parts.append("子节点：" + "、".join(children))
    return "；".join(parts)


def _snapshot_articles(root: Path, now_fn: Callable[[], str]) -> str | None:
    origin_path = root / "data" / "articles.json"
    if not origin_path.is_file():
        return None
    stamp = now_fn().replace(":", "-")
    target_dir = root / "snapshots" / f"before-{STAGE}-{stamp}"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "articles.json"
    shutil.copyfile(origin_path, target)
    return str(target.relative_to(root))


def run_write_articles(
    root: Any,
    *,
    tree_doc: dict | None = None,
    nav_doc: dict | None = None,
    details_doc: dict | None = None,
    articles_doc: dict | None = None,
    briefs_doc: dict | None = None,
    rules: dict | None = None,
    fact_cfg: dict | None = None,
    quality_cfg: dict | None = None,
    brief_cfg: dict | None = None,
    article_cfg: dict | None = None,
    selection_cfg: dict | None = None,
    model_config: dict | None = None,
    provider: str | None = None,
    env: Any = None,
    fetch_fn=None,
    dry_run: bool = False,
    now_fn: Callable[[], str] | None = None,
    limit: int | None = None,
    on_result: Callable[[dict], None] | None = None,
) -> dict:
    """运行文章创作闭环；返回统一报告。默认 dry-run 零写盘、零网络。"""
    base = Path(root)
    now_fn = now_fn or _now
    rules = rules if rules is not None else load_json(base / "config" / "article-rules.json", DEFAULT_RULES)
    rules = dict(DEFAULT_RULES, **(rules if isinstance(rules, dict) else {}))
    fact_cfg = fact_cfg or load_fact_config(base)
    quality_cfg = quality_cfg or load_quality_config(base)
    brief_cfg = brief_cfg or load_brief_config(base)
    article_cfg = article_cfg or load_article_config(base)
    selection_cfg = selection_cfg if selection_cfg is not None else load_selection_config(base)
    tree_doc = tree_doc if tree_doc is not None else load_json(base / "data" / "tree.json", {})
    nav_doc = nav_doc if nav_doc is not None else load_json(base / "data" / "navlinks.json", {})
    details_doc = details_doc if details_doc is not None else load_json(base / "data" / "nav-details.json", {})
    articles_doc = articles_doc if articles_doc is not None else load_json(base / "data" / "articles.json", {})
    briefs_doc = briefs_doc if briefs_doc is not None else load_json(base / "data" / "briefs.json", {})
    model_config = model_config if model_config is not None else load_json(base / "config" / "model.config.json", {})

    passed, reason = _nav_details_passed(details_doc)
    report: dict[str, Any] = {
        "stage": STAGE, "skipped": False, "provider": provider or "default",
        "dryRun": dry_run, "researchMode": "prompt-declared",
        "generated": [], "qualityRejects": [],
        "skippedNoMaterial": [], "skippedProtected": [], "skippedNodes": [],
        "modelCalls": 0, "briefGenerated": [], "briefReused": [],
        "selection": {"mode": str(selection_cfg.get("mode") or "top3"),
                      "count": int(selection_cfg.get("count") or 3), "nodes": []},
    }
    if not passed:
        report.update({"skipped": True, "reason": reason})
        return report

    protected_origins = set(rules.get("protectedOrigins") or ["manual"])
    skip_ids = {str(x) for x in (rules.get("skipNodeIds") or [])}
    force_ids = {f"article-{x}" for x in (rules.get("forceRegenerateNodeIds") or [])}
    articles = [a for a in ((articles_doc or {}).get("articles") or []) if isinstance(a, dict)]
    protected = [a for a in articles if str(a.get("origin") or "") in protected_origins]
    protected_ids = {str(a.get("id") or "") for a in protected}
    protected_node_ids = {str(a.get("nodeId") or "") for a in protected}
    working = [a for a in articles if str(a.get("id") or "") not in protected_ids
               and str(a.get("id") or "") not in force_ids]
    regenerated_ids = sorted({str(a.get("id") or "") for a in articles
                              if str(a.get("id") or "") in force_ids})

    all_nodes = [n for n in ((tree_doc or {}).get("nodes") or []) if isinstance(n, dict)]
    node_by_id = {str(n.get("id") or ""): n for n in all_nodes}
    nodes = [n for n in all_nodes
             if str(n.get("id") or "") not in skip_ids
             and str(n.get("id") or "") not in protected_node_ids]
    report["skippedNodes"] = sorted(skip_ids)
    report["skippedProtected"] = sorted(protected_node_ids)
    report["regeneratedIds"] = regenerated_ids
    if limit is None:
        limit = min(len(nodes), 5)
    nodes = nodes[:int(limit)]

    fact_sheet = build_fact_sheet(details_doc, nav_doc, fact_cfg)
    brief_map = dict((briefs_doc or {}).get("briefs") or {})
    overrides = brief_cfg.get("overrides") or {}
    existing_titles = [str(a.get("title") or "") for a in articles]

    def record(result: dict) -> None:
        if result.get("ok") or result.get("provider"):
            report["modelCalls"] += 1
        if on_result is not None:
            on_result(result)

    for node in nodes:
        node_id = str(node.get("id") or "")
        label = str(node.get("label") or "")
        topic = str(node.get("topic") or label)

        # 选题取材：按当前节点 slug 命中 nav 的 nodeTags，取前 N 篇作为唯一事实层来源。
        slug = str(node.get("slug") or "")
        selected, sel_meta = select_nav_ids(
            slug, nav_doc, selection_cfg, root=base, dry_run=dry_run,
        )
        report["selection"]["nodes"].append({
            "nodeId": node_id, "slug": slug, **sel_meta, "selected": selected,
        })
        if not selected:
            report["skippedNoMaterial"].append({
                "nodeId": node_id, "slug": slug,
                "reason": "no-associated-nav" if slug else "no-slug",
            })
            continue
        ranked = rank_nav_pages_for_node(node, nav_doc, details_doc, fact_cfg)
        # 事实层收口到选题选中的 nav，不再全量命中。
        ranked = [p for p in ranked if str(p.get("navId") or "") in set(selected)]
        cite = ranked[0] if ranked else None
        if not cite:
            report["skippedNoMaterial"].append({"nodeId": node_id, "reason": "selected-nav-no-detail"})
            continue
        nav_ids = set(selected)
        citations = ranked[:int(fact_cfg.get("navPagesPerNode") or 3)]
        facts = [f for f in (fact_sheet.get("facts") or [])
                 if str(f.get("navId") or "") in nav_ids]
        pack = build_material_pack(node, citations, fact_sheet, fact_cfg)
        min_facts = int(fact_cfg.get("minFactsPerNode") or 0)
        if min_facts > 0 and (len(facts) < min_facts or (not pack.get("pitfall") and not pack.get("surprisingNumber"))):
            report["skippedNoMaterial"].append({
                "nodeId": node_id, "facts": len(facts),
                "pitfall": bool(pack.get("pitfall")), "surprising": bool(pack.get("surprisingNumber")),
                "reason": "no-material",
            })
            continue

        # 素材到位后才调用模型产命题卡；无详情页/无素材时零模型调用。
        brief = overrides.get(node_id) or brief_map.get(node_id)
        if not isinstance(brief, dict):
            brief_ctx = {
                "node": node, "label": label, "topic": topic,
                "keywords": node.get("keywords") or [],
                "parentTitle": str((node_by_id.get(str(node.get("parent") or "")) or {}).get("label") or ""),
                "navTitles": [p.get("title") or "" for p in ranked[:6]],
            }
            brief, brief_meta = compose_brief(
                brief_ctx, brief_cfg, model_config=model_config or {}, provider=provider,
                root=base, env=env, fetch_fn=fetch_fn, dry_run=dry_run, on_result=record,
            )
            brief_map[node_id] = dict(brief, generatedAt=now_fn()[:10],
                                      _meta={"provider": brief_meta.get("provider") or "",
                                             "model": brief_meta.get("model") or "",
                                             "degraded": bool(brief_meta.get("degraded"))},
                                      promptVersion=str(brief_cfg.get("promptVersion") or ""))
            report["briefGenerated"].append(node_id)
        else:
            report["briefReused"].append(node_id)

        digest_chars = int(article_cfg.get("navDigestChars") or 4000)
        digest = fact_sheet_digest(facts, pack, fact_cfg, digest_chars)
        nav_digest = "\n\n".join(
            f"# {p.get('title') or ''}\n{p.get('body') or ''}\n{p.get('intro') or ''}"
            for p in citations)[:digest_chars]
        ctx = {
            "id": f"article-{node_id}", "title": topic, "nodeId": node_id,
            "cardDesc": str((pack.get("comparisons") or [{}])[0].get("title") or label or "相关入口")[:60],
            "navIds": sorted(nav_ids),
            "treeContext": _tree_context(node, node_by_id, tree_doc),
            "links": [{"href": cite.get("outbound") or cite.get("url") or "",
                       "rel": "sponsored nofollow noopener", "kind": "outbound"}]
                     if (cite.get("outbound") or cite.get("url")) else [],
            "brief": brief, "facts": digest, "navDigest": nav_digest,
            "keywords": node.get("keywords") or [], "existingTitles": existing_titles,
        }
        max_rewrites = int(quality_cfg.get("maxRewrites") or 0)
        review_notes = ""
        bundle = None
        meta: dict = {}
        failures: list[dict] = []
        for attempt in range(max_rewrites + 1):
            bundle, meta, ok = compose_bundle(
                ctx, article_cfg, model_config=model_config or {}, provider=provider,
                root=base, env=env, fetch_fn=fetch_fn, dry_run=dry_run,
                on_result=record, review_notes=review_notes,
            )
            if not ok or bundle is None:
                failures = [{"gate": "model", "detail": str(meta.get("reason") or "model_unavailable")}]
                break
            quality_fails = quality_failure(bundle, rules)
            quality = check_content_quality(
                {"body": bundle.get("body") or "", "brief": brief, "facts": facts, "cfg": quality_cfg},
                {"paragraphCount": int((bundle.get("_meta") or {}).get("paragraphCount") or 0),
                 "expectedParagraphs": int(article_cfg.get("paragraphs") or 0)},
            )
            failures = ([{"gate": "quality-failure", "detail": quality_fails}] if quality_fails else []) \
                + list(quality.get("failures") or [])
            if not failures:
                break
            if attempt < max_rewrites:
                notes = "；".join(f"{f['gate']}: {f['detail']}" for f in failures)
                review_notes = f"上一稿未通过内容门禁，必须逐项修正：{notes}。禁止并列清单、模糊词与无出处数字。"
        if bundle is None or failures:
            report["qualityRejects"].append({
                "nodeId": node_id, "reason": "+".join(f["gate"] for f in failures) or "model-unavailable",
                "detail": failures, "action": "skipped-kept-old",
            })
            continue

        body = str(bundle.get("body") or "").strip()
        article = {
            "id": f"article-{node_id}", "title": str(bundle.get("title") or topic),
            "nodeId": node_id, "body": body,
            "navIds": sorted(nav_ids), "navDetails": citations,
            "links": bundle.get("links") or [], "byline": "", "origin": "auto",
            "claims": bundle.get("claims") or [], "cardDesc": bundle.get("cardDesc") or "",
            "generation": {
                "promptVersion": str((bundle.get("_meta") or {}).get("promptVersion") or ""),
                "modelVersion": str((bundle.get("_meta") or {}).get("model") or ""),
                "provider": str((bundle.get("_meta") or {}).get("provider") or ""),
                "usedKeyFingerprint": (bundle.get("_meta") or {}).get("usedKeyFingerprint"),
                "navSnapshotIds": sorted(nav_ids),
                "briefPromptVersion": str(brief.get("promptVersion") or brief_cfg.get("promptVersion") or ""),
            },
            "generatedAt": now_fn()[:10],
        }
        report["generated"].append(article)

    by_id = {str(a.get("id") or ""): a for a in working}
    for article in report["generated"]:
        if str(article.get("id") or "") not in protected_ids:
            by_id[str(article["id"])] = article
    merged = protected + list(by_id.values())
    report.update({
        "factCount": len(fact_sheet.get("facts") or []),
        "factLayer": fact_sheet.get("factLayer"),
        "articleCount": len(merged),
        "deduped": len(articles) + len(report["generated"]) - len(merged),
    })
    if not dry_run:
        snapshot = _snapshot_articles(base, now_fn)
        report["snapshot"] = snapshot or ""
        if report["briefGenerated"]:
            atomic_write_json(base / "data" / "briefs.json",
                              {"schema": "briefs/v1", "briefs": brief_map})
        atomic_write_json(base / "data" / "articles.json",
                          {"schema": "articles/v1", "articles": merged})
        atomic_write_json(base / "reports" / f"{STAGE}.json", report)
    else:
        report["snapshot"] = ""
    return report


__all__ = ["STAGE", "DEFAULT_RULES", "run_write_articles", "_nav_details_passed"]
