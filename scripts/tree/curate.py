"""规则驱动建树：人工审阅的 curated-tree.json，零模型、确定性、可 dry-run。

纪律：
- 规则顺序即优先级，先命中先生效，未命中进 fallback；aliasOf 归并同桶。
- 容器先建、分类节点后建；桶内词数不足不建节点。
- 已有节点的关键词整组替换（不是追加），避免旧词残留。
- 默认非 dry-run 直接写 tree.json；dry-run 零写盘。
- 跳过必带 skipped/reason，不伪造节点或词条。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Optional

from .compat import is_question_tree
from .schema import empty_tree, normalize_tree, validate_tree
from .store import (
    atomic_write_json,
    load_json,
    load_state,
    save_state,
    signals_terms,
    snapshot_tree,
    write_report,
)

STAGE = "curate-tree"
MIN_KEYWORDS_DEFAULT = 8
MAX_KEYWORDS_DEFAULT = 60
MAX_NODES_DEFAULT = 24
MAX_DEPTH_DEFAULT = 3


def assign_terms(terms: list[str], rules: dict) -> tuple[dict[str, list[str]], dict[str, str]]:
    """互斥分组。返回 (桶 -> 词列表, 桶 -> 首选标签)。"""
    rule_nodes = [item for item in (rules.get("nodes") or []) if isinstance(item, dict)]
    fallback = str(rules.get("fallback") or "")
    buckets: dict[str, list[str]] = {}
    labels: dict[str, str] = {}
    for node in rule_nodes:
        bucket_id = str(node.get("aliasOf") or node.get("id") or "")
        if not bucket_id:
            continue
        buckets.setdefault(bucket_id, [])
        if node.get("label") and bucket_id not in labels:
            labels[bucket_id] = str(node["label"])

    compiled: list[tuple[re.Pattern, str]] = []
    for node in rule_nodes:
        pattern = node.get("pattern")
        if not pattern:
            continue
        try:
            regex = re.compile(pattern)
        except re.error:
            continue
        compiled.append((regex, str(node.get("aliasOf") or node.get("id") or "")))

    for term in terms:
        target = ""
        for regex, bucket_id in compiled:
            if regex.search(term):
                target = bucket_id
                break
        if not target:
            target = fallback
        if target in buckets:
            buckets[target].append(term)
    return buckets, labels


def build_curated_tree(
    root: Any,
    *,
    rules_doc: Optional[dict] = None,
    signals_doc: Optional[dict] = None,
    tree_doc: Optional[dict] = None,
    state: Optional[dict] = None,
    dry_run: bool = False,
    now_fn: Optional[Callable[[], str]] = None,
) -> dict:
    """按规则重建内容树；返回统一报告（含 skipped/reason）。"""
    base = Path(root)
    rules = rules_doc if rules_doc is not None else load_json(
        base / "config" / "curated-tree.json", {}
    )
    signals = signals_doc if signals_doc is not None else load_json(base / "data" / "signals.json", {})
    limits = load_json(base / "config" / "signals-tree.json", {})
    report: dict[str, Any] = {"stage": STAGE, "provider": "assistant-curated", "skipped": False}

    def finish() -> dict:
        write_report(base, STAGE, report, dry_run=dry_run)
        return report

    if not isinstance(rules, dict):
        rules = {}
    if not rules.get("nodes") and not rules.get("parents"):
        report.update(skipped=True, reason="无 curated 规则（nodes/parents 为空），跳过建树")
        return finish()

    terms = signals_terms(signals)
    if not terms:
        report.update(skipped=True, reason="无 signals 词条，跳过建树")
        return finish()

    tree = tree_doc if tree_doc is not None else load_json(base / "data" / "tree.json", None)
    if tree is None:
        tree = empty_tree()
    if not isinstance(tree, dict):
        report.update(skipped=True, reason="现有 tree.json 结构非法，跳过建树")
        return finish()
    if is_question_tree(tree):
        report.update(
            skipped=True,
            reason="tree.json 已升级为 question-tree/v1，旧 curate 拒绝写回分类桶；请用 questions --apply",
        )
        return finish()
    tree = normalize_tree(tree)
    problems = validate_tree(tree)
    if problems:
        report.update(skipped=True, reason="现有 tree.json 校验失败：" + "；".join(problems[:3]))
        return finish()

    root_id = tree["root"]["id"]
    nodes = tree["nodes"]
    by_id = {node["id"]: node for node in nodes}
    max_nodes = int(limits.get("maxNodes") or MAX_NODES_DEFAULT)
    max_depth = int(limits.get("maxDepth") or MAX_DEPTH_DEFAULT)
    max_keywords = int(rules.get("maxKeywordsPerNode") or MAX_KEYWORDS_DEFAULT)
    min_keywords = int(
        rules.get("minTermsPerNode") or limits.get("minTermsPerNode") or MIN_KEYWORDS_DEFAULT
    )
    rejected: list[dict] = []
    added: list[str] = []

    def depth_of(parent: str) -> int:
        if parent == root_id:
            return 1
        depth = 1
        cursor = parent
        seen = set()
        while cursor in by_id and cursor not in seen:
            seen.add(cursor)
            depth += 1
            cursor = by_id[cursor].get("parent", "")
        return depth if cursor == root_id else 99

    def attach(node: dict) -> bool:
        node_id = node["id"]
        parent = node.get("parent", root_id)
        if len(nodes) >= max_nodes:
            rejected.append({"id": node_id, "reason": "max-nodes"})
            return False
        if parent != root_id and parent not in by_id:
            rejected.append({"id": node_id, "reason": "invalid-parent"})
            return False
        if depth_of(parent) > max_depth:
            rejected.append({"id": node_id, "reason": "too-deep"})
            return False
        nodes.append(node)
        by_id[node_id] = node
        parent_node = tree["root"] if parent == root_id else by_id[parent]
        children = parent_node.setdefault("children", [])
        if node_id not in children:
            children.append(node_id)
        added.append(node_id)
        return True

    # 1. 先建纯容器节点
    for rule in rules.get("parents") or []:
        if not isinstance(rule, dict):
            continue
        node_id = str(rule.get("id") or "")
        if not node_id or node_id == root_id or node_id in by_id:
            continue
        attach(
            {
                "id": node_id,
                "label": str(rule.get("label") or node_id),
                "topic": str(rule.get("topic") or node_id),
                "parent": str(rule.get("parent") or root_id),
                "children": [],
                "keywords": [],
                "origin": "curated",
            }
        )

    # 2. 再建/更新分类节点
    buckets, labels = assign_terms(terms, rules)
    rule_by_bucket = {
        str(item.get("aliasOf") or item.get("id") or ""): item
        for item in rules.get("nodes") or []
        if isinstance(item, dict)
    }
    covered = 0
    for bucket_id, words in buckets.items():
        unique = list(dict.fromkeys(words))
        covered += len(unique)
        if len(unique) < min_keywords:
            rejected.append({"id": bucket_id, "reason": "too-few-terms", "count": len(unique)})
            continue
        meta = rule_by_bucket.get(bucket_id) or {}
        parent = str(meta.get("parent") or root_id)
        if parent != root_id and parent not in by_id:
            rejected.append({"id": bucket_id, "reason": "invalid-parent"})
            continue
        if depth_of(parent) > max_depth:
            rejected.append({"id": bucket_id, "reason": "too-deep"})
            continue
        kept = unique[:max_keywords]
        label = labels.get(bucket_id) or str(meta.get("label") or bucket_id)
        existing = by_id.get(bucket_id)
        if existing:
            old_parent = existing.get("parent")
            existing["keywords"] = kept
            existing["label"] = label
            existing["origin"] = "curated"
            if old_parent != parent:
                old_node = tree["root"] if old_parent == root_id else by_id.get(old_parent)
                if isinstance(old_node, dict):
                    old_node["children"] = [
                        child for child in old_node.get("children", []) if child != bucket_id
                    ]
                new_node = tree["root"] if parent == root_id else by_id.get(parent)
                if isinstance(new_node, dict) and bucket_id not in new_node.setdefault("children", []):
                    new_node["children"].append(bucket_id)
                existing["parent"] = parent
        else:
            attach(
                {
                    "id": bucket_id,
                    "label": label,
                    "topic": str(meta.get("topic") or f"{label}相关内容"),
                    "parent": parent,
                    "children": [],
                    "keywords": kept,
                    "origin": "curated",
                }
            )

    # 3. 收尾：清未使用的 auto 节点、容器标 curated、重建 root.children
    for node in nodes:
        if node.get("origin") == "auto" and node.get("id") not in buckets:
            node["keywords"] = []
    for rule in rules.get("parents") or []:
        if isinstance(rule, dict) and rule.get("id") in by_id:
            by_id[rule["id"]]["origin"] = "curated"
    tree["root"]["children"] = [node["id"] for node in nodes if node.get("parent") == root_id]

    problems = validate_tree(tree)
    if problems:
        report.update(
            skipped=True,
            reason="生成的树校验失败：" + "；".join(problems[:3]),
            rejected=rejected,
        )
        return finish()

    if not dry_run:
        snapshot = snapshot_tree(base, STAGE, dry_run=False, now_fn=now_fn)
        atomic_write_json(base / "data" / "tree.json", tree)
        current = state if state is not None else load_state(base)
        current["tree"] = {
            "built": True,
            "curated": True,
            "version": int(tree.get("version") or 0) + 1,
        }
        save_state(base, current, dry_run=False)
        tree["version"] = current["tree"]["version"]

    report.update(
        terms=len(terms),
        covered=covered,
        nodes=len(nodes),
        addedNodes=added,
        rejected=rejected,
        maxKeywords=max_keywords,
        buckets={key: len(value) for key, value in buckets.items()},
        version=tree.get("version", 0),
        dryRun=dry_run,
    )
    return finish()
