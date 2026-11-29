"""信号门禁与覆盖率统计（grow 的判定层，零写盘）。

- `compute_stats` 已在 store.py（T1）实现 count/sources/newRate，本模块复用。
- `signals_passed`：判据①（词数 / 源数 / 新增率上限），阈值来自规则，带默认值。
- `compute_coverage`：按现有 tree.keywords 与 rules.mapping 计算 uncovered/unmapped。
  与生产仓 grow-tree.js 语义一致：covered 取所有节点 keywords；uncovered 为不在 covered
  的词；unmapped 为不匹配任何 mapping 正则的词。
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional

from .store import compute_stats as _compute_stats

DEFAULT_SIGNALS_MIN = 300
DEFAULT_SIGNALS_SOURCES_MIN = 2
DEFAULT_SIGNALS_NEW_RATE_MAX = 0.1


def compute_stats(signals_doc: Any, state: Optional[dict] = None) -> dict:
    """转发 store.compute_stats，保持 stats 单一入口。"""
    return _compute_stats(signals_doc, state)


def _thresholds(rules_doc: Any, cadence_doc: Any = None) -> tuple[dict, dict]:
    """返回 (signals_thresholds, grow_threshold)，允许 cadence 覆盖 grow 阈值。"""
    rules = rules_doc if isinstance(rules_doc, dict) else {}
    cadence = cadence_doc if isinstance(cadence_doc, dict) else {}
    signals_th = rules.get("signals") or {}
    if not isinstance(signals_th, dict):
        signals_th = {}
    # 兼容把阈值直接写在规则顶层的旧写法
    for key in ("signalsMin", "signalsSourcesMin", "signalsNewRateMax"):
        if key in rules and key not in signals_th:
            signals_th[key] = rules[key]
    # grow 阈值逐字段合并：cadence 只需给出要覆盖的字段，其余沿用 rules / 默认值。
    grow_th: dict = {}
    rules_grow = rules.get("growThreshold")
    if isinstance(rules_grow, dict):
        grow_th.update(rules_grow)
    cadence_grow = cadence.get("growThreshold")
    if isinstance(cadence_grow, dict):
        grow_th.update(cadence_grow)
    return signals_th, grow_th


def signals_passed(
    stats: dict, rules_doc: Any, cadence_doc: Any = None
) -> tuple[bool, list[str]]:
    """判据①：count >= signalsMin、sources >= signalsSourcesMin、newRate < max。"""
    signals_th, _ = _thresholds(rules_doc, cadence_doc)
    min_count = int(signals_th.get("signalsMin", DEFAULT_SIGNALS_MIN))
    min_sources = int(signals_th.get("signalsSourcesMin", DEFAULT_SIGNALS_SOURCES_MIN))
    max_rate = float(signals_th.get("signalsNewRateMax", DEFAULT_SIGNALS_NEW_RATE_MAX))
    reasons: list[str] = []
    count = int(stats.get("count") or 0)
    sources = int(stats.get("sources") or 0)
    rate = float(stats.get("newRate") or 0.0)
    if count < min_count:
        reasons.append(f"signals-count {count}<{min_count}")
    if sources < min_sources:
        reasons.append(f"signals-sources {sources}<{min_sources}")
    if rate >= max_rate:
        reasons.append(f"signals-newRate {rate}>={max_rate}")
    return (not reasons), reasons


def keyword_set(tree_doc: Any) -> set[str]:
    if not isinstance(tree_doc, dict):
        return set()
    covered: set[str] = set()
    for node in tree_doc.get("nodes") or []:
        if isinstance(node, dict):
            for keyword in node.get("keywords") or []:
                if isinstance(keyword, str) and keyword.strip():
                    covered.add(keyword.strip())
    return covered


def compile_mapping(rules_doc: Any) -> list[tuple[re.Pattern, str]]:
    rules = rules_doc if isinstance(rules_doc, dict) else {}
    compiled: list[tuple[re.Pattern, str]] = []
    for pattern, node_id in (rules.get("mapping") or {}).items():
        try:
            compiled.append((re.compile(str(pattern)), str(node_id)))
        except re.error:
            continue
    return compiled


def assign_by_mapping(term: str, compiled: list[tuple[re.Pattern, str]]) -> str:
    for regex, node_id in compiled:
        if regex.search(term):
            return node_id
    return ""


def compute_coverage(
    terms: Iterable[str], tree_doc: Any, rules_doc: Any
) -> dict:
    """返回 covered/uncovered/unmapped 词表与数量，供 grow 阈值门禁使用。"""
    words = list(dict.fromkeys(str(term).strip() for term in terms if str(term).strip()))
    covered = keyword_set(tree_doc)
    compiled = compile_mapping(rules_doc)
    uncovered = [term for term in words if term not in covered]
    unmapped = [term for term in words if not assign_by_mapping(term, compiled)]
    return {
        "covered": [term for term in words if term in covered],
        "uncovered": uncovered,
        "unmapped": unmapped,
        "coveredCount": len(words) - len(uncovered),
        "uncoveredCount": len(uncovered),
        "unmappedCount": len(unmapped),
    }


def grow_thresholds(rules_doc: Any, cadence_doc: Any = None) -> dict:
    """展开 grow 三道阈值，带生产仓默认值。"""
    _, grow_th = _thresholds(rules_doc, cadence_doc)
    return {
        "minUncoveredTerms": int(grow_th.get("minUncoveredTerms", 50)),
        "minUnmappedTerms": int(grow_th.get("minUnmappedTerms", 20)),
        "requireSignalsPassed": grow_th.get("requireSignalsPassed", True) is not False,
    }
