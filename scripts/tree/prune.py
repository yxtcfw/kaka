"""回流修剪：四状态标注 + review 提案，永不写 tree / articles。

纪律（复刻生产仓 prune.js + R2 estimated 门禁）：
- 空回流 rows → status=no-data、不下任何结论、决策为空；非 dry-run 写报告留痕。
- estimated=true（site: 估算）→ status=observe-only、四状态仅供观察、treeProposals 强制为空，
  不据假数据产裁剪提案（D4）。
- 四状态严格比较：active(impressions>100 且 clicks>5) / watch(impressions>20)
  / stale / unmatched(无回流行)。严格大于，不用 >=。
- 某节点下所有文章都 stale/unmatched 且达 minPagesForNodeReview → review 提案，
  只建议人工复核，不自动删节点/关键词、不写 tree。
- dry_run=True 零写盘；所有路径由 root 派生，测试不碰真实仓库。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Optional

from .compat import tree_nodes as compatible_tree_nodes
from .store import load_json, write_report

STAGE = "prune"
DEFAULT_ACTIVE_IMPRESSIONS = 100
DEFAULT_ACTIVE_CLICKS = 5
DEFAULT_WATCH_IMPRESSIONS = 20
DEFAULT_MIN_PAGES = 1


def _as_tree_ids(value: Any) -> list[str]:
    """questionId 归一为字符串数组：新数据为列表，旧单值字符串兼容读入。"""
    if isinstance(value, str):
        value = [value]
    return [str(x) for x in (value or []) if str(x).strip()]


def slugify(value: Any) -> str:
    """对齐生产仓 render.js：小写、非 [a-z0-9中文] 折叠为 -、去首尾 -。"""
    text = str(value or "").lower()
    text = re.sub(r"[^a-z0-9\u4e00-\u9fa5]+", "-", text)
    return text.strip("-") or "item"


def state_of(row: Optional[dict], rules: dict) -> str:
    if not isinstance(row, dict):
        return "unmatched"
    impressions = float(row.get("impressions") or 0)
    clicks = float(row.get("clicks") or 0)
    active_imp = float(rules.get("activeMinImpressions", DEFAULT_ACTIVE_IMPRESSIONS))
    active_clicks = float(rules.get("activeMinClicks", DEFAULT_ACTIVE_CLICKS))
    watch_imp = float(rules.get("watchMinImpressions", DEFAULT_WATCH_IMPRESSIONS))
    if impressions > active_imp and clicks > active_clicks:
        return "active"
    if impressions > watch_imp:
        return "watch"
    return "stale"


def run_prune(
    root: Any,
    *,
    rules_doc: Optional[dict] = None,
    metrics_doc: Optional[dict] = None,
    articles_doc: Optional[dict] = None,
    navlinks_doc: Optional[dict] = None,
    tree_doc: Optional[dict] = None,
    now_fn: Optional[Callable[[], str]] = None,
    dry_run: bool = False,
) -> dict:
    """运行回流修剪；返回统一报告。只产提案，永不写 tree/articles/navlinks。"""
    base = Path(root)
    rules = rules_doc if rules_doc is not None else load_json(
        base / "config" / "prune.json", {}
    )
    if not isinstance(rules, dict):
        rules = {}
    metrics = metrics_doc if metrics_doc is not None else load_json(
        base / "data" / "metrics" / "latest.json", {}
    )
    if not isinstance(metrics, dict):
        metrics = {}

    estimated = bool(metrics.get("estimated"))
    report: dict[str, Any] = {
        "stage": STAGE,
        "provider": str(metrics.get("provider") or ""),
        "estimated": estimated,
        "checkedAt": (now_fn or (lambda: ""))(),
        "skipped": False,
    }

    rows = metrics.get("rows") or []
    if not isinstance(rows, list):
        rows = []
    rows = [row for row in rows if isinstance(row, dict)]
    report["rows"] = len(rows)

    def finish(status: str, **extra: Any) -> dict:
        report.update(status=status, **extra)
        write_report(base, STAGE, report, dry_run=dry_run)
        return report

    if not rows:
        # 空回流：不判断页面、不下结论、不修剪内容树。
        return finish(
            "no-data",
            skipped=True,
            reason="回流为空：不判断页面，也不修剪内容树",
            counts={},
            decisions=[],
            unmatched=[],
            treeProposals=[],
            note="回流为空：不判断页面，也不修剪内容树。",
        )

    row_by_page = {
        str(row.get("page") or ""): row for row in rows if str(row.get("page") or "")
    }

    articles_doc_local = articles_doc if articles_doc is not None else load_json(
        base / "data" / "articles.json", {}
    )
    nav_doc = navlinks_doc if navlinks_doc is not None else load_json(
        base / "data" / "navlinks.json", {}
    )
    tree = tree_doc if tree_doc is not None else load_json(base / "data" / "tree.json", {})

    articles = articles_doc_local.get("articles") or [] if isinstance(articles_doc_local, dict) else []
    nav_items = nav_doc.get("items") or [] if isinstance(nav_doc, dict) else []
    nodes = compatible_tree_nodes(tree)
    by_id = {
        node["id"]: node for node in nodes if isinstance(node, dict) and node.get("id")
    }

    decisions: list[dict] = []
    unmatched: list[str] = []
    for article in articles:
        if not isinstance(article, dict):
            continue
        page = f"/blog/{slugify(article.get('id'))}.html"
        row = row_by_page.get(page)
        state = state_of(row, rules)
        decisions.append(
            {
                "id": article.get("id", ""),
                "questionId": _as_tree_ids(article.get("questionId")),
                "page": page,
                "state": state,
                "metrics": row if row else None,
            }
        )
        if state == "unmatched":
            unmatched.append(page)

    for nav_item in nav_items:
        if not isinstance(nav_item, dict):
            continue
        page = f"/nav/{slugify(nav_item.get('navId'))}.html"
        if page not in row_by_page:
            unmatched.append(page)

    grouped: dict[str, list[dict]] = {}
    for decision in decisions:
        # 一条内容可能解决多个问题（questionId 数组），每个问题组都计入。
        for node_id in decision.get("questionId") or []:
            if str(node_id).strip():
                grouped.setdefault(str(node_id), []).append(decision)

    min_pages = int(rules.get("minPagesForNodeReview", DEFAULT_MIN_PAGES))
    tree_proposals: list[dict] = []
    for node_id, group in grouped.items():
        if len(group) < min_pages:
            continue
        if not all(item["state"] in ("stale", "unmatched") for item in group):
            continue
        node = by_id.get(node_id) or {}
        tree_proposals.append(
            {
                "questionId": node_id,
                "label": node.get("label", node_id),
                "action": "review",
                "reason": "no-traffic-on-all-articles",
                "pages": [item["page"] for item in group],
                "origin": node.get("origin", "unknown"),
            }
        )

    counts: dict[str, int] = {}
    for decision in decisions:
        counts[decision["state"]] = counts.get(decision["state"], 0) + 1

    if estimated:
        # D4 门禁：估算数据（site: 下限）只做观察，不产任何裁剪提案。
        return finish(
            "observe-only",
            counts=counts,
            decisions=decisions,
            unmatched=unmatched,
            treeProposals=[],
            note="回流为估算数据（estimated=true）：四状态仅供观察，不产裁剪提案；不可用于内容裁剪。",
        )

    return finish(
        "ready",
        counts=counts,
        decisions=decisions,
        unmatched=unmatched,
        treeProposals=tree_proposals,
        note="仅提案：页面状态与树节点复核均不自动写盘；人工确认后再处理。",
    )
