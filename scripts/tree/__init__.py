"""内容树生成与维护模块（仅 Python3 标准库）。

T1：tree/v1 契约 + 存储层 + 规则建树。
T2：grow 增长提案层 + cluster 轻量聚类 + stats 门禁统计。
T3：prune 回流修剪 + cadence 节奏兜底 + CLI 统一编排入口。
B1：通用抽问题引擎 + 问题契约门禁（零写盘，主题词表由规则包提供）。
"""
from __future__ import annotations

from .cadence import run_cadence
from .cluster import bigrams, cluster_terms, filter_terms, jaccard
from .compat import is_question_tree, tree_node_count, tree_nodes
from .curate import assign_terms, build_curated_tree
from .grow import local_suggestion, run_grow_tree
from .questions import apply_question_tree, build_candidates, group_proposal, run_questions
from .prune import run_prune, slugify, state_of
from .schema import TREE_SCHEMA, empty_tree, make_node_id, normalize_tree, validate_tree
from .stats import (
    assign_by_mapping,
    compile_mapping,
    compute_coverage,
    compute_stats,
    grow_thresholds,
    keyword_set,
    signals_passed,
)
from .store import (
    atomic_write_json,
    compute_stats,
    load_json,
    load_state,
    save_state,
    signals_terms,
    snapshot_tree,
    write_report,
)

__all__ = [
    "TREE_SCHEMA",
    "empty_tree",
    "make_node_id",
    "normalize_tree",
    "validate_tree",
    "atomic_write_json",
    "compute_stats",
    "load_json",
    "load_state",
    "save_state",
    "signals_terms",
    "snapshot_tree",
    "write_report",
    "assign_terms",
    "build_curated_tree",
    "bigrams",
    "cluster_terms",
    "filter_terms",
    "jaccard",
    "local_suggestion",
    "run_grow_tree",
    "build_candidates",
    "group_proposal",
    "run_questions",
    "apply_question_tree",
    "is_question_tree",
    "tree_node_count",
    "tree_nodes",
    "run_cadence",
    "run_prune",
    "slugify",
    "state_of",
    "assign_by_mapping",
    "compile_mapping",
    "compute_coverage",
    "grow_thresholds",
    "keyword_set",
    "signals_passed",
]
