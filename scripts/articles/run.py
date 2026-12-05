"""articles.run —— 文章创作编排（N6）。

顺序：nav 事实层闸 → 人工稿保护 → 命题卡软背景 → nav 详情页选料 → 事实清单 →
模型自由创作 → 成功才写 articles.json。创作输入为内容树 + 命题卡软背景 +
nav 详情页原文 + prompt 风格；模型自行决定结构与详略，不受段落数/判断句/数字白名单约束。
质量门禁已关闭（config/content-quality.json enabled=false），仅保留模型失败与空正文跳过。
任何失败都跳过并留痕，不写兜底模板、不覆盖人工稿。
"""
from __future__ import annotations

import json
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from tree.compat import tree_nodes as compatible_tree_nodes
from tree.store import atomic_write_json, load_json

from .briefs import deterministic_brief, load_brief_config
from .facts import (build_fact_sheet, build_material_pack, fact_sheet_digest,
                    load_fact_config, manual_reference_for_node,
                    numeric_facts_from_pages, rank_nav_pages_for_node)
from .quality import (check_content_quality, check_general_evidence,
                      load_quality_config, quality_failure)
from .nav_selector import load_selection_config, select_nav_ids
from .writer import compose_bundle, load_article_config

STAGE = "write-articles"

# 测评避坑三类写作结构：由树节点的 reviewType 选取，注入 prompt 的 {reviewStructure} 槽位。
# 骨架默认只给结构骨架，不含任何主题词或数字；事实仍只来自 nav 详情与 key-facts。
REVIEW_STRUCTURES = {
    "review-single": (
        "单品测评：先写清这张卡核对到的月租、通用流量、通话与首充/合约/地区条件；"
        "再写它适合什么人、不适合什么人；最后给出办理前还需自己核对的字段。"
    ),
    "review-compare": (
        "多卡横评：先说明这一组卡的共同前提；再用已核对字段逐项对比月租、通用流量、"
        "首充、合约期与禁发地区；最后按使用需求分别指出哪张更合适，缺字段处不下结论。"
    ),
    "review-pitfall": (
        "避坑清单：按首充、合约期、定向流量、禁发地区、年龄限制等维度逐条展开；"
        "每条先写材料里实际写了什么，再写容易被忽略的点，最后给出办理前的核对动作；"
        "只写有卡片字段支撑的坑，不写传闻。"
    ),
}

DEFAULT_RULES = {
    "schema": "article-rules/v1",
    "protectedOrigins": ["manual"],
    "skipNodeIds": [],
    "forceRegenerateNodeIds": [],
    "newOnly": True,
    "nodeRotation": True,
    "dailyLimit": 1,
    "dailyCountMode": "per-run",
    "creationGate": {"requireMaterial": True, "minBodyChars": 500},
    "minBodyChars": 0,
    "bannedTitlePatterns": [],
    "bannedBodyPhrases": [],
    "factPolicy": "reference-with-gate",
    "noNavPolicy": {
        "allowGeneral": False,
        # 数字/日期形态是通用约束；领域禁用措辞由 config/lexicon.json 的
        # articles.bannedPatterns 追加，骨架代码不写死主题词。
        "bannedPatterns": [
            r"\d+(?:\.\d+)?\s*(?:元|GB|G|个月|周岁|分钟|条|%)",
            r"\d{4}年|\d{1,2}月\d{1,2}日",
        ],
        "excludedNumberWords": ["2G", "3G", "4G", "5G", "6G"],
    },
}


def _next_article_id(node_id: str, existing_ids: set[str], *, new_only: bool) -> str:
    """一题多稿的新增 ID：首个 article-{nodeId}，之后 -2/-3 递增，永不覆盖旧稿。

    new_only=false 是旧兼容模式，仍写基础 ID（允许覆盖）；新规则下不启用。
    """
    base = f"article-{node_id}"
    if not new_only:
        return base
    if base not in existing_ids:
        return base
    suffix = 2
    while f"{base}-{suffix}" in existing_ids:
        suffix += 1
    return f"{base}-{suffix}"


def _question_ids(article: dict) -> set[str]:
    """归一化稿件 questionId：字符串或列表都转成节点 id 集合。"""
    qids = article.get("questionId") or []
    if isinstance(qids, str):
        qids = [qids]
    return {str(q).strip() for q in qids if str(q).strip()}


def _rotation_order(nodes: list[dict], articles: list[dict]) -> tuple[list[dict], dict]:
    """一题多稿轮转：按现有自动稿数升序，并列时从上次节点后一位起（树序环形）。

    - 只统计 origin=auto 的稿；人工稿不参与计数，也不阻断自动创作。
    - 游标从 articles 里最后一篇 auto 稿的 questionId 反推，不新增状态文件。
    - 返回 (重排后的节点列表, 审计元数据)；纯函数、可复现。
    """
    order = [str(n.get("id") or "") for n in nodes]
    by_id = {str(n.get("id") or ""): n for n in nodes}
    counts = {nid: 0 for nid in order}
    auto_articles = [a for a in articles if str(a.get("origin") or "") == "auto"]
    for a in auto_articles:
        for qid in _question_ids(a):
            if qid in counts:
                counts[qid] += 1
    # 游标：最后一篇 auto 稿命中的树节点；若其 questionId 不在当前树则向前找。
    last_node = None
    for a in reversed(auto_articles):
        hit = next((q for q in sorted(_question_ids(a)) if q in by_id), None)
        if hit:
            last_node = hit
            break
    if last_node in order:
        start = order.index(last_node) + 1
        rank = {nid: (i - start) % len(order) for i, nid in enumerate(order)}
    else:
        rank = {nid: i for i, nid in enumerate(order)}
    ordered_ids = sorted(order, key=lambda nid: (counts[nid], rank[nid]))
    ordered = [by_id[nid] for nid in ordered_ids]
    meta = {
        "enabled": True,
        "order": ordered_ids,
        "counts": counts,
        "lastNodeId": last_node,
    }
    return ordered, meta


# general 通道的 prompt 口径：明确无事实层时的写作边界。
GENERAL_EVIDENCE_POLICY = (
    "本次没有可验证的 nav 详情页正文。只写问题的拆解、判断框架与通用方法，"
    "{scope_constraint}"
    "不得声称来自官方或任何来源；若需要具体参数，提示读者以官方实时页面为准。"
)


def load_lexicon(root) -> dict:
    """读领域词表 config/lexicon.json；缺失/非法返回空结构。"""
    try:
        doc = json.loads((Path(root) / "config" / "lexicon.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _lexicon_articles(lexicon: dict | None) -> dict:
    part = (lexicon or {}).get("articles")
    return part if isinstance(part, dict) else {}


def general_evidence_policy(lexicon: dict | None = None) -> str:
    """general 通道写作边界；领域约束句来自词表，缺失时用中性兜底。"""
    constraint = str(_lexicon_articles(lexicon).get("generalScopeConstraint")
                     or "不得写任何具体数字、日期、价格、优惠或承诺；")
    return GENERAL_EVIDENCE_POLICY.format(scope_constraint=constraint)


def banned_patterns_with_lexicon(rules: dict, lexicon: dict | None = None) -> list[str]:
    """规则里的 bannedPatterns + 词表里的领域禁用措辞（去重，顺序稳定）。"""
    base = [str(x) for x in ((rules or {}).get("noNavPolicy") or {}).get("bannedPatterns") or []]
    extra = [str(x) for x in (_lexicon_articles(lexicon).get("bannedPatterns") or [])
             if str(x).strip()]
    if extra:
        joined = "|".join(extra)
        if joined not in base:
            base.append(joined)
    return base
NAV_BACKED_EVIDENCE_POLICY = (
    "有 nav 详情页正文：只依据原文事实创作，数字必须来自给定事实层，"
    "不得编造材料里没有的数字、日期、来源或承诺。"
)
MANUAL_BACKED_EVIDENCE_POLICY = (
    "本次以已审核的人工稿作参考答案：只依据人工稿原文事实创作，"
    "数字必须来自给定人工稿并保留溯源，不得编造材料里没有的数字、日期或承诺。"
)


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
    """节点上下文：旧树走路径/父子，问题类树走问题定义与范围，供模型理解问题边界。"""
    pref_label = str(node.get("prefLabel") or "")
    label = str(pref_label or node.get("label") or node.get("topic") or "")
    topic = str(node.get("topic") or label)
    keywords = ", ".join(str(k) for k in (node.get("keywords") or [])[:8])
    parts = [f"当前问题类：{label}" if pref_label else f"当前节点：{label}（主题：{topic}）"]
    intent = str(node.get("intent") or "")
    if pref_label and intent:
        parts.append(f"意图：{intent}")
    definition = str(node.get("definition") or "")
    if definition:
        parts.append(f"定义：{definition}")
    scope = str(node.get("scopeNote") or "")
    if scope:
        parts.append(f"范围：{scope}")
    alt = [str(x) for x in (node.get("altLabel") or [])[:5]]
    if alt:
        parts.append("同义问法：" + "、".join(alt))
    # 旧 tree/v1 仍保留路径视角；新 question-tree/v1 没有 parent/children/root。
    parent_id = str(node.get("parent") or "")
    parent = str((node_by_id.get(parent_id) or {}).get("label") or "")
    root_label = str(((tree_doc or {}).get("root") or {}).get("label") or "")
    children = [str((node_by_id.get(str(c)) or {}).get("label") or c)
                for c in (node.get("children") or [])[:6]]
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
    lexicon = load_lexicon(base)
    no_nav = dict(rules.get("noNavPolicy") or {})
    no_nav["bannedPatterns"] = banned_patterns_with_lexicon(rules, lexicon)
    rules["noNavPolicy"] = no_nav
    new_only = bool(rules.get("newOnly"))
    daily_limit = max(0, int(rules.get("dailyLimit") or 0))
    daily_mode = str(rules.get("dailyCountMode") or "per-run")
    creation_gate = dict(rules.get("creationGate") or {})
    require_material = bool(creation_gate.get("requireMaterial", False))
    gate_min_chars = max(0, int(creation_gate.get("minBodyChars") or 0))
    fact_cfg = fact_cfg or load_fact_config(base)
    quality_cfg = quality_cfg or load_quality_config(base)
    brief_cfg = brief_cfg or load_brief_config(base)
    article_cfg = article_cfg or load_article_config(base)
    selection_cfg = selection_cfg if selection_cfg is not None else load_selection_config(base)
    tree_doc = tree_doc if tree_doc is not None else load_json(base / "data" / "tree.json", {})
    nav_doc = nav_doc if nav_doc is not None else load_json(base / "data" / "navlinks.json", {})
    details_doc = details_doc if details_doc is not None else load_json(base / "data" / "nav-details.json", {})
    key_doc = load_json(base / "data" / "clean" / "key-facts.json", {})
    articles_doc = articles_doc if articles_doc is not None else load_json(base / "data" / "articles.json", {})
    briefs_doc = briefs_doc if briefs_doc is not None else load_json(base / "data" / "briefs.json", {})
    model_config = model_config if model_config is not None else load_json(base / "config" / "model.config.json", {})

    passed, reason = _nav_details_passed(details_doc)
    no_nav_policy = dict(rules.get("noNavPolicy") or {})
    fact_policy = str(rules.get("factPolicy") or "nav-required")
    # 软参考模式：全局无正文时不整段跳过，改走 general 通道（禁数字/具体承诺）。
    allow_general = (fact_policy == "reference-with-gate"
                     and no_nav_policy.get("allowGeneral") is not False
                     and not require_material)
    global_general = (not passed) and allow_general
    if not passed and not allow_general:
        report_only: dict[str, Any] = {
            "stage": STAGE, "skipped": True, "reason": reason,
            "factPolicy": fact_policy, "dryRun": dry_run,
            "generated": [], "qualityRejects": [], "skippedNoMaterial": [],
            "skippedProtected": [], "skippedNodes": [], "modelCalls": 0,
            "modelAttempts": 0, "modelSucceeded": 0,
            "skippedExisting": [], "creationGateRejects": [], "skippedDailyLimit": [],
            "rotation": {"enabled": bool(rules.get("nodeRotation", True)),
                         "order": [], "counts": {}, "lastNodeId": None},
        }
        return report_only
    report: dict[str, Any] = {
        "stage": STAGE, "skipped": False, "provider": provider or "default",
        "dryRun": dry_run, "researchMode": "prompt-declared",
        "factPolicy": fact_policy, "globalGeneral": global_general,
        "generalCount": 0,
        "generated": [], "qualityRejects": [],
        "skippedNoMaterial": [], "skippedProtected": [], "skippedNodes": [],
        "skippedExisting": [], "creationGateRejects": [], "skippedDailyLimit": [],
        "modelCalls": 0, "modelAttempts": 0, "modelSucceeded": 0,
        "briefGenerated": [], "briefReused": [],
        "briefDeterministic": [], "briefMode": str(brief_cfg.get("mode") or "deterministic"),
        "maxRewrites": 0,
        "selection": {"mode": str(selection_cfg.get("mode") or "top3"),
                      "count": int(selection_cfg.get("count") or 3), "nodes": []},
    }
    protected_origins = set(rules.get("protectedOrigins") or ["manual"])
    skip_ids = {str(x) for x in (rules.get("skipNodeIds") or [])}
    # 兼容旧字段：newOnly=true 下忽略 force 覆盖语义，只做新增稿；旧模式才允许显式覆盖。
    force_ids = ({f"article-{x}" for x in (rules.get("forceRegenerateNodeIds") or [])}
                 if not new_only else set())
    articles = [a for a in ((articles_doc or {}).get("articles") or []) if isinstance(a, dict)]
    protected = [a for a in articles if str(a.get("origin") or "") in protected_origins]
    protected_ids = {str(a.get("id") or "") for a in protected}
    # 一题多稿、新增不覆盖：同节点第 2 篇起 id 为 article-{nodeId}-2/-3…，旧稿与人工稿都不覆盖。
    # questionId 只作双向关联，不作为排除键；protected_ids 只防旧稿被改写，不阻止另起新稿。
    protected_tree_ids: set[str] = set()
    for a in protected:
        tids = a.get("questionId") or []
        if isinstance(tids, str):
            tids = [tids]
        for tid in tids:
            if str(tid).strip():
                protected_tree_ids.add(str(tid))
    working = [a for a in articles if str(a.get("id") or "") not in protected_ids
               and str(a.get("id") or "") not in force_ids]
    regenerated_ids = sorted({str(a.get("id") or "") for a in articles
                              if str(a.get("id") or "") in force_ids})

    all_nodes = compatible_tree_nodes(tree_doc)
    node_by_id = {str(n.get("id") or ""): n for n in all_nodes}
    nodes = [n for n in all_nodes
             if str(n.get("id") or "") not in skip_ids]
    report["skippedNodes"] = sorted(skip_ids)
    report["skippedProtected"] = sorted(protected_tree_ids)  # 仅报告人工稿关联节点，不参与过滤
    report["regeneratedIds"] = regenerated_ids
    # 轮转：在截取 limit 之前对全部候选节点排序，确保稿少的节点不因截断丢失。
    # 主序为自动稿数升序，并列时从上次节点后一位起（树序环形），避免总喂同一节点。
    node_rotation = bool(rules.get("nodeRotation", True))
    if node_rotation:
        nodes, rotation_meta = _rotation_order(nodes, articles)
    else:
        rotation_meta = {"enabled": False,
                         "order": [str(n.get("id") or "") for n in nodes],
                         "counts": {}, "lastNodeId": None}
    report["rotation"] = rotation_meta
    if limit is None:
        limit = min(len(nodes), 5)
    nodes = nodes[:int(limit)]

    fact_sheet = build_fact_sheet(details_doc, nav_doc, fact_cfg, key_doc)
    brief_map = dict((briefs_doc or {}).get("briefs") or {})
    overrides = brief_cfg.get("overrides") or {}
    existing_titles = [str(a.get("title") or "") for a in articles]
    existing_ids = {str(a.get("id") or "") for a in articles}
    today = now_fn()[:10]
    used_today = 0
    if daily_limit > 0:
        if daily_mode == "calendar":
            used_today = sum(
                1 for a in articles
                if str(a.get("generatedAt") or "")[:10] == today
                and str(a.get("origin") or "") not in protected_origins
            )
        daily_cap = max(0, daily_limit - used_today)
    else:
        daily_cap = None

    def record(result: dict) -> None:
        # O2：尝试数 = 每次模型回调；成功数 = ok=true；modelCalls 保留旧口径兼容。
        report["modelAttempts"] += 1
        if result.get("ok"):
            report["modelSucceeded"] += 1
        if result.get("ok") or result.get("provider"):
            report["modelCalls"] += 1
        if on_result is not None:
            on_result(result)

    spacing_sec = float(model_config.get("callSpacingSec") or 0) if isinstance(model_config, dict) else 0.0

    for idx, node in enumerate(nodes):
        node_id = str(node.get("id") or "")
        article_id = _next_article_id(node_id, existing_ids, new_only=new_only)
        if daily_cap is not None and len(report["generated"]) >= daily_cap:
            report["skippedDailyLimit"] = [
                {"questionId": str(n.get("id") or ""), "reason": "daily-limit-reached",
                 "dailyLimit": daily_limit, "dailyCountMode": daily_mode}
                for n in nodes[idx:]
            ]
            break
        # 一题多稿：不再因同节点已有稿件跳过；ID 生成已保证不会覆盖任何旧稿。
        label = str(node.get("label") or "")
        topic = str(node.get("topic") or label)

        # 选题取材：按当前节点 slug 命中 nav 的 tags 机器标签，取前 N 篇作为唯一事实层来源。
        slug = str(node.get("slug") or "")
        selected, sel_meta = select_nav_ids(
            slug, nav_doc, selection_cfg, root=base, dry_run=dry_run,
        )
        report["selection"]["nodes"].append({
            "questionId": node_id, "slug": slug, **sel_meta, "selected": selected,
        })
        # 事实层收口：nav 正文优先；无 nav 正文时可用已审核人工稿作参考答案；
        # 两者都没有才走 general（禁数字通道）。
        evidence_scope = "nav-backed"
        nav_ids: set[str] = set()
        citations: list[dict] = []
        ranked: list[dict] = []
        cite: dict | None = None
        facts: list[dict] = []
        manual = manual_reference_for_node(
            base, node_id, cfg=fact_cfg, articles_doc=articles_doc,
            exclude=(quality_cfg.get("excludedNumberWords") or []),
        )
        has_manual = bool(manual.get("facts") or manual.get("digest"))

        if not global_general and selected:
            ranked = rank_nav_pages_for_node(node, nav_doc, details_doc, fact_cfg)
            # 事实层收口到选题选中的 nav，不再全量命中。
            ranked = [p for p in ranked if str(p.get("navId") or "") in set(selected)]
            cite = ranked[0] if ranked else None

        if (global_general or not selected or not cite) and allow_general and not has_manual:
            # general 通道：无 nav 正文、也无人工稿参考答案，走禁数字/禁承诺的框架写作。
            evidence_scope = "general"
            report["generalCount"] = int(report["generalCount"]) + 1
            reason_g = ("no-details" if global_general else
                        ("no-associated-nav" if slug else "no-slug") if not selected
                        else "selected-nav-no-detail")
            report["generalNodes"] = report.get("generalNodes", [])
            report["generalNodes"].append({"questionId": node_id, "slug": slug, "reason": reason_g})
        else:
            if not selected and not has_manual:
                report["skippedNoMaterial"].append({
                    "questionId": node_id, "slug": slug,
                    "reason": "no-associated-nav" if slug else "no-slug",
                })
                continue
            if not cite and not has_manual:
                report["skippedNoMaterial"].append({
                    "questionId": node_id, "reason": "selected-nav-no-detail"})
                continue
            if has_manual and not cite:
                evidence_scope = "manual-backed"
                report["manualBackedNodes"] = report.get("manualBackedNodes", [])
                report["manualBackedNodes"].append({"questionId": node_id,
                                                     "articleIds": manual["articleIds"]})

        if evidence_scope == "nav-backed":
            nav_ids = set(selected)
            citations = ranked[:int(fact_cfg.get("navPagesPerNode") or 3)]
            structured_facts = [f for f in (fact_sheet.get("facts") or [])
                                if str(f.get("navId") or "") in nav_ids]
            # 数字口径：结构化字段 + 同一事实层正文里的全部原文数字，带 navId 可审计。
            numeric_facts = numeric_facts_from_pages(
                citations, exclude=(quality_cfg.get("excludedNumberWords") or []))
            facts = structured_facts + numeric_facts
            allowed_numbers = list(dict.fromkeys(
                [str(f.get("value") or "") for f in structured_facts] +
                [str(f.get("value") or "") for f in numeric_facts]))[:40]
        else:
            structured_facts, numeric_facts, allowed_numbers = [], [], []
        if has_manual:
            facts = facts + list(manual["facts"])
            allowed_numbers = list(dict.fromkeys(
                allowed_numbers + [str(f.get("value") or "")
                                   for f in manual["facts"]]))[:40]
        pack = build_material_pack(node, citations, fact_sheet, fact_cfg)
        # 自由创作：不再设 minFacts / pitfall 素材门槛，选中 nav 有详情正文即创作。

        # 命题卡零模型调用：人工 overrides > 已落盘 brief > 确定性生成。
        brief = overrides.get(node_id) or brief_map.get(node_id)
        if not isinstance(brief, dict):
            brief_ctx = {
                "node": node, "label": label, "topic": topic,
                "coreQuestion": str(node.get("coreQuestion") or label),
                "definition": str(node.get("definition") or ""),
                "scopeNote": str(node.get("scopeNote") or ""),
                "keywords": node.get("keywords") or [],
                "parentTitle": str((node_by_id.get(str(node.get("parent") or "")) or {}).get("label") or ""),
                "navTitles": [p.get("title") or "" for p in ranked[:6]],
            }
            brief = deterministic_brief(brief_ctx, brief_cfg)
            brief_map[node_id] = dict(brief, generatedAt=now_fn()[:10],
                                      _meta={"provider": "deterministic", "model": "",
                                             "degraded": False},
                                      promptVersion=str(brief_cfg.get("promptVersion") or ""))
            report["briefDeterministic"].append(node_id)
        else:
            report["briefReused"].append(node_id)

        digest_chars = int(article_cfg.get("navDigestChars") or 4000)
        digest = fact_sheet_digest(structured_facts, pack, fact_cfg, digest_chars)
        nav_digest = "\n\n".join(
            f"# {p.get('title') or ''}\n{p.get('body') or ''}\n{p.get('intro') or ''}"
            for p in citations)[:digest_chars]
        # 测评避坑三类槽位：按节点的 reviewType 注入写作结构；无该字段时提示词回退通用结构。
        review_type = str(node.get("reviewType") or "")
        review_structure = str(REVIEW_STRUCTURES.get(review_type) or "")
        # 命题卡仅送软背景：reader_situation / core_question 等；must_cover 等强制项不下发。
        brief_soft = {k: v for k, v in (brief.items() if isinstance(brief, dict) else [])
                      if k not in ("must_cover", "must_avoid")}
        is_general = evidence_scope == "general"
        manual_digest = "" if is_general else (manual.get("digest") or "")
        ctx = {
            "id": article_id, "title": topic, "questionId": node_id,
            "cardDesc": str((pack.get("comparisons") or [{}])[0].get("title") or label or "相关入口")[:60],
            "navIds": sorted(nav_ids),
            "treeContext": _tree_context(node, node_by_id, tree_doc),
            "reviewType": review_type,
            "reviewStructure": review_structure,
            "links": [{"href": cite.get("outbound") or cite.get("url") or "",
                       "rel": "sponsored nofollow noopener", "kind": "outbound"}]
                     if (not is_general and cite and (cite.get("outbound") or cite.get("url"))) else [],
            "brief": brief_soft,
            "facts": "" if is_general else digest,
            "navDigest": "" if is_general else nav_digest,
            "manualDigest": manual_digest,
            "manualRefIds": manual["articleIds"] if not is_general else [],
            "allowedNumbers": [], "allowedFactIds": [], "bannedWords": [],
            "keywords": node.get("keywords") or [], "existingTitles": existing_titles,
            "evidenceScope": evidence_scope,
            "evidencePolicy": (general_evidence_policy(lexicon) if is_general else
                                (MANUAL_BACKED_EVIDENCE_POLICY
                                 if evidence_scope == "manual-backed"
                                 else NAV_BACKED_EVIDENCE_POLICY)),
        }
        # 每篇只调用一次模型；门禁失败直接跳过，不再回灌重写。
        if spacing_sec > 0 and not dry_run and report["modelCalls"] > 0:
            time.sleep(spacing_sec)
        bundle, meta, ok = compose_bundle(
            ctx, article_cfg, model_config=model_config or {}, provider=provider,
            root=base, env=env, fetch_fn=fetch_fn, dry_run=dry_run, on_result=record,
        )
        failures: list[dict] = []
        if not ok or bundle is None:
            failures = [{"gate": "model", "detail": str(meta.get("reason") or "model_unavailable")}]
        else:
            quality_fails = quality_failure(bundle, rules)
            quality = check_content_quality(
                {"body": bundle.get("body") or "", "brief": brief, "facts": facts, "cfg": quality_cfg},
                {"paragraphCount": int((bundle.get("_meta") or {}).get("paragraphCount") or 0),
                 "expectedParagraphs": int(article_cfg.get("paragraphs") or 0)},
            )
            failures = ([{"gate": "quality-failure", "detail": quality_fails}] if quality_fails else []) \
                + list(quality.get("failures") or [])
            # general 通道：独立于 enabled 总开关的兜底校验——禁数字/具体承诺。
            if is_general:
                failures += check_general_evidence(bundle.get("body") or "", no_nav_policy)
            body_len = len(str(bundle.get("body") or "").strip())
            if gate_min_chars > 0 and body_len < gate_min_chars:
                report["creationGateRejects"].append({
                    "questionId": node_id, "gate": "min-body-chars",
                    "length": body_len, "required": gate_min_chars,
                })
                failures.append({"gate": "creation-gate",
                                 "detail": f"body-too-short:{body_len}<{gate_min_chars}"})
        if bundle is None or failures:
            report["qualityRejects"].append({
                "questionId": node_id, "reason": "+".join(f["gate"] for f in failures) or "model-unavailable",
                "detail": failures, "action": "skipped-kept-old",
            })
            continue

        body = str(bundle.get("body") or "").strip()
        article = {
            "id": article_id, "title": str(bundle.get("title") or topic),
            "questionId": [node_id], "body": body,
            "navIds": sorted(nav_ids), "navDetails": citations,
            "links": bundle.get("links") or [], "byline": "", "origin": "auto",
            "claims": bundle.get("claims") or [], "cardDesc": bundle.get("cardDesc") or "",
            "meta": {"evidenceScope": evidence_scope,
                     "manualArticleIds": manual["articleIds"],
                     # 观察字段：模型是否按要求输出了 ## 小标题（不阻断，供构建期 TOC 判断）。
                     "hasHeadings": any(
                         line.lstrip().startswith(("## ", "### "))
                         for line in body.splitlines())},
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
        "factSources": fact_sheet.get("factSources") or [],
        "keyFactCount": int(fact_sheet.get("keyFactCount") or 0),
        "articleCount": len(merged),
        "deduped": len(articles) + len(report["generated"]) - len(merged),
        "newOnly": new_only,
        "dailyLimit": daily_limit,
        "dailyCountMode": daily_mode,
        "dailyCount": len(report["generated"]),
        # O1：跳过规模在 status 层可见，区分「可创作数」与「本次生成数」。
        "skippedExistingCount": len(report["skippedExisting"]),
        "creationGateRejectCount": len(report["creationGateRejects"]),
        "skippedDailyLimitCount": len(report["skippedDailyLimit"]),
        "usedToday": used_today,
        "dailyCap": daily_cap if daily_cap is not None else 0,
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


__all__ = ["STAGE", "DEFAULT_RULES", "run_write_articles", "_nav_details_passed",
           "load_lexicon", "general_evidence_policy", "banned_patterns_with_lexicon",
           "_next_article_id", "_rotation_order", "_question_ids"]
