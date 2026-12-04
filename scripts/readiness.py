#!/usr/bin/env python3
"""门禁就绪报告（readiness/v1）：只读复用 grow 的阈值与统计，默认零写盘。

纪律：
- 不改任何门禁语义、不调模型、不发网络请求、不伪造数据。
- 每道门禁给出 current/threshold/op/gap/owner/action，区分脚本可补与必须人工决策。
- 默认 dry-run；只有显式 --write 才落 reports/readiness.json（reports/ 已 gitignore）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable, Optional

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree.compat import tree_node_count  # noqa: E402
from tree.stats import compute_coverage, compute_stats, grow_thresholds, signals_passed  # noqa: E402
from tree.store import atomic_write_json, load_json, load_state, signals_terms, utc_now  # noqa: E402

STAGE = "readiness"
SCHEMA = "readiness/v1"
REPORT_REL = "reports/readiness.json"


def _signal_thresholds(rules: Any) -> dict:
    rules = rules if isinstance(rules, dict) else {}
    th = rules.get("signals")
    th = th if isinstance(th, dict) else {}
    for key in ("signalsMin", "signalsSourcesMin", "signalsNewRateMax"):
        if key in rules and key not in th:
            th[key] = rules[key]
    return {
        "signalsMin": int(th.get("signalsMin", 300)),
        "signalsSourcesMin": int(th.get("signalsSourcesMin", 2)),
        "signalsNewRateMax": float(th.get("signalsNewRateMax", 0.1)),
    }


def _gate(
    gate_id: str,
    current: float,
    threshold: float,
    op: str,
    blocking: bool,
    owner: str,
    action: str,
) -> dict:
    passed = current >= threshold if op == ">=" else current < threshold
    gap = round(max(0, threshold - current), 4) if op == ">=" else round(max(0, current - threshold), 4)
    return {
        "id": gate_id,
        "current": current,
        "threshold": threshold,
        "op": op,
        "passed": passed,
        "gap": gap,
        "blocking": blocking,
        "owner": owner,
        "action": "已达标" if passed else action,
    }


def compute_report(
    root: Any,
    *,
    now_fn: Optional[Callable[[], str]] = None,
    signals_doc: Any = None,
    rules_doc: Any = None,
    cadence_doc: Any = None,
    tree_doc: Any = None,
    state: Any = None,
) -> dict:
    """只读计算就绪度；注入参数仅用于测试，路径一律由 root 派生。"""
    base = Path(root)
    signals = signals_doc if signals_doc is not None else load_json(base / "data" / "signals.json", {})
    rules = rules_doc if rules_doc is not None else load_json(base / "config" / "signals-tree.json", {})
    cadence = cadence_doc if cadence_doc is not None else load_json(base / "config" / "tree-cadence.json", {})
    tree = tree_doc if tree_doc is not None else load_json(base / "data" / "tree.json", None)
    current_state = state if state is not None else load_state(base)

    stats = compute_stats(signals, current_state)
    terms = signals_terms(signals)
    coverage = compute_coverage(terms, tree, rules)
    thresholds = _signal_thresholds(rules)
    grow = grow_thresholds(rules, cadence)
    _, reasons = signals_passed(stats, rules, cadence)
    signals_blocking = bool(grow["requireSignalsPassed"])

    gates = [
        _gate(
            "signals-count", stats["count"], thresholds["signalsMin"], ">=", signals_blocking,
            "script", "用 collect.py --network 补采联想词（需你授权真实联网）",
        ),
        _gate(
            "signals-sources", stats["sources"], thresholds["signalsSourcesMin"], ">=", signals_blocking,
            "human", "补录第二个独立域信源并保留 A 类审核；不放宽门禁",
        ),
        _gate(
            "signals-newRate", stats["newRate"], thresholds["signalsNewRateMax"], "<", signals_blocking,
            "human", "首次建树需你授权 force/apply；成功后签名入 state，新增率回落",
        ),
        _gate(
            "uncovered-terms", coverage["uncoveredCount"], grow["minUncoveredTerms"], ">=", True,
            "script", "补采未覆盖联想词；grow --force 只产提案，--apply 才写树",
        ),
        _gate(
            "unmapped-terms", coverage["unmappedCount"], grow["minUnmappedTerms"], ">=", True,
            "human", "补 config/signals-tree.json 的 mapping（关键词→questionId）",
        ),
    ]
    blocked_by = [gate["id"] for gate in gates if gate["blocking"] and not gate["passed"]]
    nodes = tree_node_count(tree)
    articles_doc = load_json(base / "data" / "articles.json", {})
    articles = len((articles_doc or {}).get("articles") or []) if isinstance(articles_doc, dict) else 0

    return {
        "schema": SCHEMA,
        "stage": STAGE,
        "at": (now_fn or utc_now)(),
        "overall": {"ready": not blocked_by, "blockedBy": blocked_by},
        "gates": gates,
        "signalsReasons": reasons,
        "coverage": {
            "terms": len(terms),
            "coveredCount": coverage["coveredCount"],
            "uncoveredCount": coverage["uncoveredCount"],
            "unmappedCount": coverage["unmappedCount"],
        },
        "outputs": {"treeNodes": nodes, "treeEmpty": nodes == 0,
                    "articles": articles, "articlesEmpty": articles == 0},
    }


def write_report(root: Any, report: dict, *, write: bool = False) -> Optional[str]:
    """默认不写盘；write=True 时原子落 reports/readiness.json。"""
    if not write:
        return None
    atomic_write_json(Path(root) / REPORT_REL, report)
    return REPORT_REL


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="输出内容门禁就绪报告（默认 dry-run 零写盘）")
    parser.add_argument("--root", default=".", help="实例仓根目录")
    parser.add_argument("--write", action="store_true", help="落盘 reports/readiness.json")
    args = parser.parse_args(argv)
    report = compute_report(Path(args.root).resolve())
    report["reportPath"] = write_report(Path(args.root).resolve(), report, write=args.write)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
