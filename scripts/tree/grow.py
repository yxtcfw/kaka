"""增长提案层：三道阈值门禁 + 默认只产提案，显式 apply 才写 tree。

纪律（复刻生产仓 grow-tree.js 已验证行为）：
- 三道阈值任一不满足（且未 force）→ skipped、零模型调用、零写盘（连报告都不写，
  与 curate 的「跳过写报告留痕」不同：grow 是信息架构，阈值未达必须完全不动盘）。
- suggest_fn 由调用方注入（真模型/模拟），默认用本地确定性提案（cluster 聚类，零模型）。
- canary 只放前 5 词样例；新节点 ID 用 make_node_id(label) 确定性生成。
- 校验 invalid-parent / too-deep / max-nodes / duplicate-label / duplicate-id /
  max-new-nodes-per-run；提案默认不写 tree.json，apply=True 才写（写前快照）。
- dry_run=True 零写盘；所有路径由 root 派生，测试不碰真实仓库。
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable, Optional

from .cluster import cluster_terms
from .compat import is_question_tree
from .schema import make_node_id, normalize_tree, validate_tree
from .stats import (
    assign_by_mapping,
    compile_mapping,
    compute_coverage,
    compute_stats,
    grow_thresholds,
    signals_passed,
)
from .store import (
    atomic_write_json,
    load_json,
    load_state,
    save_state,
    signals_terms,
    snapshot_tree,
    write_report,
)

STAGE = "grow-tree"
PROPOSAL_STAGE = "tree-proposals"
DEFAULT_MAX_NEW_NODES = 3
DEFAULT_MIN_TERMS_PER_NODE = 8
DEFAULT_MAX_KEYWORDS = 30
CANARY_SIZE = 5


def _signature(doc: Any) -> str:
    blob = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def local_suggestion(
    terms: list[str],
    rules: dict,
    tree_doc: dict,
    *,
    min_terms: int = DEFAULT_MIN_TERMS_PER_NODE,
    max_new: int = DEFAULT_MAX_NEW_NODES,
) -> dict:
    """零模型默认提案：mapping 命中归入已有节点；未命中词用 cluster 聚类产新节点候选。

    返回 {grouped, newNodes, note}；只产结构不写盘。确定性：词排序 + cluster 排序。
    """
    compiled = compile_mapping(rules)
    grouped: dict[str, list[str]] = {}
    unmapped: list[str] = []
    for term in dict.fromkeys(terms):
        target = assign_by_mapping(term, compiled)
        if target:
            grouped.setdefault(target, []).append(term)
        else:
            unmapped.append(term)

    patterns = rules.get("autoNodePatterns") or {}
    new_nodes: list[dict] = []
    claimed: set[str] = set()

    # 1. 人工命名的 autoNodePatterns 优先：命中词达阈值即成候选节点
    for label, pattern in (patterns.items() if isinstance(patterns, dict) else []):
        if len(new_nodes) >= max_new:
            break
        try:
            regex = re.compile(str(pattern))
        except (re.error, TypeError):
            continue
        matched = [term for term in unmapped if term not in claimed and regex.search(term)]
        if len(matched) < min_terms:
            continue
        claimed.update(matched)
        new_nodes.append(
            {
                "label": str(label),
                "parent": str((tree_doc.get("root") or {}).get("id") or "n0"),
                "topic": f"{label}（自动归类）"[:60],
                "keywords": matched[:DEFAULT_MAX_KEYWORDS],
            }
        )

    # 2. 剩余未命中词走轻量聚类；每簇达阈值成候选节点
    remaining = [term for term in unmapped if term not in claimed]
    clusters = cluster_terms(
        remaining,
        min_terms=min_terms,
        stop_words=rules.get("stopWords") or [],
        min_len=int(rules.get("minTermLength") or 2),
        max_len=int(rules.get("maxTermLength") or 20),
    )
    root_id = str((tree_doc.get("root") or {}).get("id") or "n0")
    for cluster in clusters:
        if len(new_nodes) >= max_new:
            break
        label = str(cluster["label"])[:20]
        new_nodes.append(
            {
                "label": label,
                "parent": root_id,
                "topic": f"{label}（聚类候选）"[:60],
                "keywords": cluster["terms"][:DEFAULT_MAX_KEYWORDS],
            }
        )
        claimed.update(cluster["terms"])

    # 3. 被新节点认领的词从 grouped 里剔除（避免重复计数）
    for node_id in list(grouped):
        grouped[node_id] = [term for term in grouped[node_id] if term not in claimed]

    return {
        "grouped": grouped,
        "newNodes": new_nodes,
        "note": "本地确定性提案：mapping 归类 + 轻量聚类，未调用模型",
    }


def _depth_of(node_id: str, by_id: dict, root_id: str) -> int:
    depth = 0
    cursor = node_id
    seen = set()
    while cursor and cursor != root_id and cursor not in seen:
        seen.add(cursor)
        depth += 1
        cursor = str((by_id.get(cursor) or {}).get("parent") or "")
    return depth if cursor == root_id else 99


def run_grow_tree(
    root: Any,
    *,
    rules_doc: Optional[dict] = None,
    cadence_doc: Optional[dict] = None,
    signals_doc: Optional[dict] = None,
    tree_doc: Optional[dict] = None,
    state: Optional[dict] = None,
    suggest_fn: Optional[Callable[[list[str], dict, dict, dict], dict]] = None,
    apply: bool = False,
    force: bool = False,
    dry_run: bool = False,
    now_fn: Optional[Callable[[], str]] = None,
) -> dict:
    """运行增长提案层；返回统一报告。阈值不满足时零写盘。"""
    base = Path(root)
    rules = rules_doc if rules_doc is not None else load_json(
        base / "config" / "signals-tree.json", {}
    )
    cadence = cadence_doc if cadence_doc is not None else load_json(
        base / "config" / "tree-cadence.json", {}
    )
    signals = signals_doc if signals_doc is not None else load_json(base / "data" / "signals.json", {})
    if not isinstance(rules, dict):
        rules = {}
    if not isinstance(cadence, dict):
        cadence = {}

    # 覆盖率必须基于真实 tree：tree_doc 未注入时先从磁盘加载，避免把全部词误判为 uncovered。
    tree = tree_doc if tree_doc is not None else load_json(base / "data" / "tree.json", None)
    if is_question_tree(tree):
        return {
            "stage": STAGE, "provider": "assistant-propose", "skipped": True,
            "reason": "tree.json 已升级为 question-tree/v1，旧 grow 拒绝写回分类桶；请用 questions --apply",
            "wrote": False,
        }
    tree_for_coverage = tree if isinstance(tree, dict) else None

    current_state = state if state is not None else load_state(base)
    stats = compute_stats(signals, current_state)
    terms = signals_terms(signals)
    coverage = compute_coverage(terms, tree_for_coverage, rules)
    passed, signal_reasons = signals_passed(stats, rules, cadence)
    thresholds = grow_thresholds(rules, cadence)

    report: dict[str, Any] = {
        "stage": STAGE,
        "provider": "assistant-propose",
        "skipped": False,
        "terms": len(terms),
        "stats": stats,
        "signalsPassed": passed,
    }

    reasons: list[str] = []
    if coverage["uncoveredCount"] < thresholds["minUncoveredTerms"]:
        reasons.append(
            f"uncovered {coverage['uncoveredCount']}<{thresholds['minUncoveredTerms']}"
        )
    if coverage["unmappedCount"] < thresholds["minUnmappedTerms"]:
        reasons.append(
            f"unmapped {coverage['unmappedCount']}<{thresholds['minUnmappedTerms']}"
        )
    if thresholds["requireSignalsPassed"] and not passed:
        reasons.append("signals-not-passed: " + "; ".join(signal_reasons))

    def skip(gate_reasons: list[str]) -> dict:
        report.update(
            skipped=True,
            reason="; ".join(gate_reasons),
            uncoveredTerms=coverage["uncoveredCount"],
            unmappedTerms=coverage["unmappedCount"],
            modelCalls=0,
            dryRun=dry_run,
        )
        # grow 阈值跳过零写盘：不写报告、不写提案、不写 tree、不写 state。
        return report

    if reasons and not force:
        return skip(reasons)

    if tree is None or not isinstance(tree, dict) or validate_tree(tree):
        return skip(["tree-missing-or-invalid"])

    tree = normalize_tree(tree)
    root_id = tree["root"]["id"]
    nodes = tree["nodes"]
    by_id = {node["id"]: node for node in nodes}
    by_label = {str(node.get("label") or ""): node for node in nodes}
    max_nodes = int(rules.get("maxNodes") or 24)
    max_depth = int(rules.get("maxDepth") or 3)
    max_new = int(rules.get("maxNewNodesPerRun") or DEFAULT_MAX_NEW_NODES)
    min_terms = int(rules.get("minTermsPerNode") or DEFAULT_MIN_TERMS_PER_NODE)
    max_keywords = int(rules.get("maxKeywordsPerNode") or DEFAULT_MAX_KEYWORDS)

    # 调用模型建议（注入）或本地确定性提案；计数保证「阈值未达 → 零调用」
    model_calls = 0
    opts = {
        "parentIds": [root_id] + list(by_id),
        "nodeSummary": [
            {"id": node["id"], "label": node.get("label", ""), "parent": node.get("parent", "")}
            for node in nodes
        ],
        "autoNodePatterns": rules.get("autoNodePatterns") or {},
        "minTermsPerNode": min_terms,
        "maxNewNodes": max_new,
    }
    if suggest_fn is not None:
        suggestion = suggest_fn(terms, rules, tree, opts)
        model_calls = 1
    else:
        suggestion = local_suggestion(terms, rules, tree, min_terms=min_terms, max_new=max_new)

    grouped = dict(suggestion.get("grouped") or {})
    proposed: list[dict] = []
    rejected: list[dict] = []
    for proposal in suggestion.get("newNodes") or []:
        if not isinstance(proposal, dict):
            continue
        label = str(proposal.get("label") or "").strip()
        parent = str(proposal.get("parent") or "")
        if parent != root_id and parent not in by_id:
            rejected.append({"label": label, "reason": "invalid-parent"})
            continue
        depth = 1 if parent == root_id else _depth_of(parent, by_id, root_id) + 1
        if depth > max_depth:
            rejected.append({"label": label, "reason": "too-deep"})
            continue
        if len(nodes) + len(proposed) >= max_nodes:
            rejected.append({"label": label, "reason": "max-nodes"})
            continue
        if not label or label in by_label:
            rejected.append({"label": label, "reason": "duplicate-label"})
            continue
        node_id = make_node_id(label)
        if node_id in by_id:
            rejected.append({"label": label, "reason": "duplicate-id"})
            continue
        if len(proposed) >= max_new:
            rejected.append({"label": label, "reason": "max-new-nodes-per-run"})
            continue
        keywords = [
            str(word).strip()
            for word in (proposal.get("keywords") or [])
            if str(word).strip()
        ][:max_keywords]
        node = {
            "id": node_id,
            "label": label,
            "topic": str(proposal.get("topic") or f"{label}相关内容")[:60],
            "parent": parent,
            "children": [],
            "keywords": keywords,
            "origin": "auto",
        }
        created_at = (now_fn or (lambda: ""))()
        if created_at:
            node["createdAt"] = created_at[:10]
        by_id[node_id] = node
        by_label[label] = node
        grouped[node_id] = keywords
        proposed.append(node)

    keyword_additions: list[dict] = []
    for node_id, words in grouped.items():
        if node_id == "n0" or node_id == root_id:
            continue
        node = by_id.get(node_id)
        if not isinstance(node, dict):
            continue
        existing = set(node.get("keywords") or [])
        additions = [
            str(word).strip()
            for word in words
            if str(word).strip() and str(word).strip() not in existing
        ]
        additions = additions[:max(0, max_keywords - len(existing))]
        if additions:
            keyword_additions.append({"questionId": node_id, "terms": additions})

    canary: list[dict] = []
    for node_id, words in list(grouped.items())[:1]:
        canary.append({"questionId": node_id, "sampleTerms": words[:CANARY_SIZE], "wouldAdd": len(words)})
    for node in proposed[:1]:
        canary.append(
            {
                "questionId": "auto(proposed)",
                "label": node["label"],
                "sampleTerms": node["keywords"][:CANARY_SIZE],
                "wouldAdd": len(node["keywords"]),
            }
        )

    proposal_doc = {
        "stage": PROPOSAL_STAGE,
        "at": (now_fn or (lambda: ""))(),
        "provider": "assistant-propose",
        "proposedNodes": proposed,
        "keywordAdditions": keyword_additions,
        "rejectedNodes": rejected,
        "note": "仅提案，不写 tree.json；人工审阅后运行 grow --apply 才落盘。",
    }
    proposal_signature = _signature(
        {"nodes": [node["id"] for node in proposed], "additions": keyword_additions}
    )

    nodes_added = 0
    keywords_added = 0
    apply_error = ""
    if apply:
        for node in proposed:
            nodes.append(node)
            parent_node = tree["root"] if node["parent"] == root_id else by_id.get(node["parent"])
            if isinstance(parent_node, dict) and node["id"] not in parent_node.setdefault("children", []):
                parent_node["children"].append(node["id"])
            nodes_added += 1
        for addition in keyword_additions:
            node = by_id.get(addition["questionId"])
            if not isinstance(node, dict):
                continue
            keywords = node.setdefault("keywords", [])
            for word in addition["terms"]:
                if word not in keywords and len(keywords) < max_keywords:
                    keywords.append(word)
                    keywords_added += 1
        problems = validate_tree(tree)
        if problems:
            apply_error = "生成的树校验失败：" + "；".join(problems[:3])
        elif not dry_run:
            snapshot_tree(base, STAGE, dry_run=False, now_fn=now_fn)
            atomic_write_json(base / "data" / "tree.json", tree)
            current_state["signatures"] = sorted(set(terms))
            current_state["lastSuccessfulGrowAt"] = (now_fn or (lambda: ""))()
            tree_version = int(tree.get("version") or 0) + 1
            current_state["tree"] = {"built": True, "version": tree_version}
            tree["version"] = tree_version
            save_state(base, current_state, dry_run=False)

    proposed_keywords = sum(len(item["terms"]) for item in keyword_additions)
    report.update(
        reason=apply_error or str(suggestion.get("note") or ""),
        uncoveredTerms=coverage["uncoveredCount"],
        unmappedTerms=coverage["unmappedCount"],
        modelCalls=model_calls,
        canary=canary,
        proposalMode=not apply,
        proposedNodes=len(proposed),
        proposedKeywords=proposed_keywords,
        keywordsAdded=keywords_added,
        nodesAdded=nodes_added,
        rejectedNodes=rejected,
        proposalSignature=proposal_signature,
        nodes=len(nodes),
        terms=len(terms),
        approvalRequired=(not apply) and (len(proposed) + proposed_keywords) > 0,
        dryRun=dry_run,
    )

    if not dry_run:
        write_report(base, PROPOSAL_STAGE, proposal_doc, dry_run=False)
        write_report(base, STAGE, report, dry_run=False)
    return report
