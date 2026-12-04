"""T2 增长提案层单测：轻量聚类、三道阈值门禁、提案默认不落盘、apply 才写。

全部使用临时 root + 注入文档/fetch，不发网络、不写真实仓库。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree import (  # noqa: E402
    bigrams,
    cluster_terms,
    compute_coverage,
    compute_stats,
    empty_tree,
    filter_terms,
    grow_thresholds,
    jaccard,
    local_suggestion,
    make_node_id,
    run_grow_tree,
    signals_passed,
    validate_tree,
)

# 低阈值规则：让门禁可被小样本触发（骨架默认值 300/50/20 不适合单测）
LOW_RULES = {
    "schema": "rules/signals-tree/v1",
    "minTermsPerNode": 2,
    "maxNodes": 24,
    "maxDepth": 3,
    "maxNewNodesPerRun": 3,
    "maxKeywordsPerNode": 30,
    "autoNodePatterns": {},
    "mapping": {},
    "stopWords": [],
    "minTermLength": 2,
    "maxTermLength": 20,
    "signals": {"signalsMin": 3, "signalsSourcesMin": 2, "signalsNewRateMax": 1.1},
    "growThreshold": {
        "minUncoveredTerms": 3,
        "minUnmappedTerms": 2,
        "requireSignalsPassed": True,
    },
}


def signals_doc(terms, sources=None):
    sources = sources or ["baidu"] * len(terms)
    return {
        "schema": "signals/v1",
        "items": [
            {"term": term, "source": source, "collectedAt": "2026-11-28"}
            for term, source in zip(terms, sources)
        ],
        "meta": {},
    }


BASE_TREE = {
    "schema": "tree/v1",
    "version": 1,
    "root": {"id": "n0", "label": "示例商品", "topic": "示例商品", "children": ["n1"]},
    "nodes": [
        {
            "id": "n1",
            "label": "价格方案",
            "topic": "价格",
            "parent": "n0",
            "children": [],
            "keywords": ["移动价格", "丙网方案"],
            "origin": "curated",
        }
    ],
}


class ClusterTests(unittest.TestCase):
    def test_bigrams_and_jaccard(self):
        self.assertEqual(bigrams("示例商品"), {"示例", "例商", "商品"})
        self.assertEqual(jaccard({"ab", "bc"}, {"ab", "bc"}), 1.0)
        self.assertEqual(jaccard(set(), {"ab"}), 0.0)
        self.assertEqual(bigrams("A"), {"A"})

    def test_filter_terms_dedupe_stopwords_length(self):
        out = filter_terms(
            ["基础费多少", "基础费多少", "的", "a", "副卡申领流程"],
            stop_words=["的"],
            min_len=2,
            max_len=6,
        )
        # 去重、停用词剔除、长度边界（"a" 单字符被剔除，"副卡申领流程" 6 字保留）
        self.assertEqual(out, ["基础费多少", "副卡申领流程"])

    def test_cluster_is_deterministic_and_groups_similar_terms(self):
        terms = ["副卡申领条件", "副卡申领流程", "副卡申领入口", "国际漫游价格", "国际漫游开通"]
        first = cluster_terms(terms, min_terms=2)
        second = cluster_terms(list(reversed(terms)), min_terms=2)
        self.assertEqual(first, second)
        self.assertGreaterEqual(len(first), 1)
        self.assertTrue(all(len(item["terms"]) >= 2 for item in first))

    def test_cluster_too_few_terms_returns_empty(self):
        self.assertEqual(cluster_terms(["副卡申领条件"], min_terms=2), [])


class StatsTests(unittest.TestCase):
    def test_signals_passed_all_three_conditions(self):
        stats = {"count": 10, "sources": 3, "newRate": 0.05}
        passed, reasons = signals_passed(stats, LOW_RULES)
        self.assertTrue(passed)
        self.assertEqual(reasons, [])

    def test_signals_failed_reports_reasons(self):
        rules = json.loads(json.dumps(LOW_RULES))
        rules["signals"]["signalsNewRateMax"] = 0.1  # 0.9 超上限
        stats = {"count": 1, "sources": 1, "newRate": 0.9}
        passed, reasons = signals_passed(stats, rules)
        self.assertFalse(passed)
        self.assertTrue(any("signals-count" in r for r in reasons))
        self.assertTrue(any("signals-sources" in r for r in reasons))
        self.assertTrue(any("signals-newRate" in r for r in reasons))

    def test_compute_coverage_uncovered_and_unmapped(self):
        rules = json.loads(json.dumps(LOW_RULES))
        rules["mapping"] = {"价格|方案": "n1"}
        cov = compute_coverage(["移动价格", "副卡申领", "国际漫游"], BASE_TREE, rules)
        self.assertIn("移动价格", cov["covered"])
        self.assertIn("副卡申领", cov["uncovered"])
        self.assertEqual(cov["unmappedCount"], 2)  # 副卡申领 / 国际漫游 均不命中 mapping

    def test_grow_thresholds_defaults_and_override(self):
        defaults = grow_thresholds({})
        self.assertEqual(defaults["minUncoveredTerms"], 50)
        self.assertEqual(defaults["minUnmappedTerms"], 20)
        override = grow_thresholds(LOW_RULES, {"growThreshold": {"minUncoveredTerms": 7}})
        self.assertEqual(override["minUncoveredTerms"], 7)
        self.assertEqual(override["minUnmappedTerms"], LOW_RULES["growThreshold"]["minUnmappedTerms"])


class GrowGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for folder in ("config", "data", "reports"):
            (self.root / folder).mkdir()
        self.write_json("config/signals-tree.json", LOW_RULES)
        self.write_json("data/tree.json", BASE_TREE)

    def tearDown(self):
        self.tmp.cleanup()

    def write_json(self, rel, doc):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def read_json(self, rel):
        return json.loads((self.root / rel).read_text(encoding="utf-8"))

    def test_threshold_skip_zero_write_zero_model_calls(self):
        calls = []

        def fake_model(terms, rules, tree, opts):
            calls.append(terms)
            return {"grouped": {}, "newNodes": []}

        # 只有 2 个词，signals 判据与 uncovered 阈值都不满足
        report = run_grow_tree(
            self.root,
            signals_doc=signals_doc(["基础费多少", "副卡申领"]),
            tree_doc=BASE_TREE,
            suggest_fn=fake_model,
        )
        self.assertTrue(report["skipped"])
        self.assertIn("uncovered", report["reason"])
        self.assertEqual(report["modelCalls"], 0)
        self.assertEqual(calls, [])
        self.assertFalse((self.root / "reports" / "grow-tree.json").exists())
        self.assertFalse((self.root / "reports" / "tree-proposals.json").exists())
        self.assertFalse((self.root / "reports" / ".tree-state.json").exists())
        self.assertFalse((self.root / "snapshots").exists())

    def test_signals_not_passed_is_a_gate(self):
        many_terms = [f"国际漫游词{i}" for i in range(10)]
        report = run_grow_tree(
            self.root,
            signals_doc=signals_doc(many_terms, sources=["baidu"] * 10),
            tree_doc=BASE_TREE,
        )
        self.assertTrue(report["skipped"])
        self.assertIn("signals-not-passed", report["reason"])
        self.assertFalse(report["signalsPassed"])

    def test_force_bypasses_gates_and_proposes(self):
        calls = []

        def fake_model(terms, rules, tree, opts):
            calls.append(1)
            return {
                "grouped": {},
                "newNodes": [
                    {
                        "label": "国际漫游",
                        "parent": "n0",
                        "topic": "漫游",
                        "keywords": ["国际漫游词0", "国际漫游词1"],
                    }
                ],
            }

        terms = [f"国际漫游词{i}" for i in range(10)]
        report = run_grow_tree(
            self.root,
            signals_doc=signals_doc(terms, sources=["baidu", "bing"] + ["baidu"] * 8),
            tree_doc=BASE_TREE,
            suggest_fn=fake_model,
            force=True,
        )
        self.assertFalse(report["skipped"])
        self.assertEqual(report["modelCalls"], 1)
        self.assertEqual(len(calls), 1)
        self.assertTrue(report["proposalMode"])
        self.assertEqual(report["proposedNodes"], 1)
        self.assertTrue(report["approvalRequired"])

    def test_proposal_mode_never_writes_tree(self):
        rules = json.loads(json.dumps(LOW_RULES))
        rules["autoNodePatterns"] = {"国际漫游": "国际漫游"}
        self.write_json("config/signals-tree.json", rules)
        terms = [f"国际漫游词{i}" for i in range(10)] + [f"副卡申领词{i}" for i in range(10)]
        report = run_grow_tree(
            self.root,
            signals_doc=signals_doc(terms, sources=["baidu", "bing"] + ["baidu"] * 18),
            tree_doc=BASE_TREE,
        )
        self.assertFalse(report["skipped"])
        self.assertTrue(report["proposalMode"])
        self.assertFalse((self.root / "snapshots").exists())
        # 提案写报告，但 tree.json 保持原样
        self.assertEqual(self.read_json("data/tree.json"), BASE_TREE)
        proposals = self.read_json("reports/tree-proposals.json")
        self.assertEqual(proposals["stage"], "tree-proposals")
        grow_report = self.read_json("reports/grow-tree.json")
        self.assertEqual(grow_report["proposedNodes"], len(proposals["proposedNodes"]))

    def test_apply_writes_tree_with_snapshot_and_state(self):
        rules = json.loads(json.dumps(LOW_RULES))
        rules["autoNodePatterns"] = {"国际漫游": "国际漫游"}
        self.write_json("config/signals-tree.json", rules)
        terms = [f"国际漫游词{i}" for i in range(10)] + [f"副卡申领词{i}" for i in range(10)]
        report = run_grow_tree(
            self.root,
            signals_doc=signals_doc(terms, sources=["baidu", "bing"] + ["baidu"] * 18),
            tree_doc=BASE_TREE,
            apply=True,
            now_fn=lambda: "2026-11-28T10:00:00Z",
        )
        self.assertFalse(report["skipped"])
        self.assertFalse(report["proposalMode"])
        self.assertGreaterEqual(report["nodesAdded"], 1)
        tree = self.read_json("data/tree.json")
        self.assertEqual(validate_tree(tree), [])
        labels = {node["label"] for node in tree["nodes"]}
        self.assertIn("国际漫游", labels)
        self.assertTrue((self.root / "snapshots").exists())
        state = self.read_json("reports/.tree-state.json")
        self.assertEqual(state["lastSuccessfulGrowAt"], "2026-11-28T10:00:00Z")
        self.assertEqual(state["tree"]["version"], 2)

    def test_dry_run_zero_write_even_when_gate_passes(self):
        rules = json.loads(json.dumps(LOW_RULES))
        rules["autoNodePatterns"] = {"国际漫游": "国际漫游"}
        terms = [f"国际漫游词{i}" for i in range(10)] + [f"副卡申领词{i}" for i in range(10)]
        report = run_grow_tree(
            self.root,
            rules_doc=rules,
            signals_doc=signals_doc(terms, sources=["baidu", "bing"] + ["baidu"] * 18),
            tree_doc=BASE_TREE,
            apply=True,
            dry_run=True,
        )
        self.assertFalse(report["skipped"])
        self.assertTrue(report["dryRun"])
        self.assertFalse((self.root / "reports" / "grow-tree.json").exists())
        self.assertFalse((self.root / "reports" / "tree-proposals.json").exists())
        self.assertFalse((self.root / "reports" / ".tree-state.json").exists())
        self.assertFalse((self.root / "snapshots").exists())
        self.assertEqual(self.read_json("data/tree.json"), BASE_TREE)

    def test_rejects_invalid_parent_and_duplicate(self):
        calls = []

        def fake_model(terms, rules, tree, opts):
            calls.append(1)
            return {
                "grouped": {},
                "newNodes": [
                    {"label": "坏父节点", "parent": "missing", "keywords": ["国际漫游词0", "国际漫游词1"]},
                    {"label": "价格方案", "parent": "n0", "keywords": ["国际漫游词0", "国际漫游词1"]},
                    {"label": "有效节点", "parent": "n0", "keywords": ["国际漫游词0", "国际漫游词1"]},
                ],
            }

        terms = [f"国际漫游词{i}" for i in range(10)]
        report = run_grow_tree(
            self.root,
            signals_doc=signals_doc(terms, sources=["baidu", "bing"] + ["baidu"] * 8),
            tree_doc=BASE_TREE,
            suggest_fn=fake_model,
            force=True,
        )
        self.assertFalse(report["skipped"])
        reasons = {(item["label"], item["reason"]) for item in report["rejectedNodes"]}
        self.assertIn(("坏父节点", "invalid-parent"), reasons)
        self.assertIn(("价格方案", "duplicate-label"), reasons)
        self.assertEqual(report["proposedNodes"], 1)

    def test_max_new_nodes_per_run_enforced(self):
        def fake_model(terms, rules, tree, opts):
            return {
                "grouped": {},
                "newNodes": [
                    {"label": f"新节点{i}", "parent": "n0", "keywords": ["国际漫游词0", "国际漫游词1"]}
                    for i in range(6)
                ],
            }

        terms = [f"国际漫游词{i}" for i in range(10)]
        report = run_grow_tree(
            self.root,
            signals_doc=signals_doc(terms, sources=["baidu", "bing"] + ["baidu"] * 8),
            tree_doc=BASE_TREE,
            suggest_fn=fake_model,
            force=True,
        )
        self.assertEqual(report["proposedNodes"], 3)
        self.assertTrue(any(item["reason"] == "max-new-nodes-per-run" for item in report["rejectedNodes"]))

    def test_local_suggestion_is_deterministic(self):
        terms = [f"国际漫游词{i}" for i in range(10)]
        first = local_suggestion(terms, LOW_RULES, BASE_TREE)
        second = local_suggestion(list(reversed(terms)), LOW_RULES, BASE_TREE)
        self.assertEqual(first, second)
        self.assertEqual(make_node_id("国际漫游"), make_node_id("国际漫游"))


if __name__ == "__main__":
    unittest.main()
