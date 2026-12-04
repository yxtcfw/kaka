"""T1 内容树单测：规则建树、tree/v1 契约、跳过语义与 dry-run 零写盘。

全部使用临时 root + 注入文档，不发网络、不写真实仓库。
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
    assign_terms,
    build_curated_tree,
    compute_stats,
    empty_tree,
    make_node_id,
    validate_tree,
)

RULES = {
    "schema": "rules/curated-tree/v1",
    "maxKeywordsPerNode": 60,
    "minTermsPerNode": 2,
    "fallback": "n1",
    "parents": [{"id": "auto-scene", "label": "场景卡种", "parent": "n0"}],
    "nodes": [
        {"id": "n1", "label": "价格方案", "pattern": "价格|基础费|多少钱", "parent": "n0"},
        {"id": "auto-sub", "label": "副卡申领", "pattern": "副卡.*申领|申领.*副卡", "parent": "auto-scene"},
        {"id": "n2", "label": "申领攻略", "pattern": "申领|申请", "parent": "n0"},
    ],
}

LIMITS = {
    "schema": "rules/signals-tree/v1",
    "minTermsPerNode": 2,
    "maxNodes": 24,
    "maxDepth": 3,
}

TERMS = [
    "示例商品价格",
    "基础费多少",
    "副卡申领条件",
    "副卡申领流程",
    "示例商品申领入口",
    "申领攻略",
]


def signals_doc(terms):
    return {
        "schema": "signals/v1",
        "items": [
            {"term": term, "source": "baidu-suggest", "collectedAt": "2026-11-28"}
            for term in terms
        ],
        "meta": {},
    }


class TreeCurateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for folder in ("config", "data", "reports"):
            (self.root / folder).mkdir()
        self.write_json("config/curated-tree.json", RULES)
        self.write_json("config/signals-tree.json", LIMITS)
        self.write_json("data/signals.json", signals_doc(TERMS))

    def tearDown(self):
        self.tmp.cleanup()

    def write_json(self, rel, doc):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def read_json(self, rel):
        return json.loads((self.root / rel).read_text(encoding="utf-8"))

    def test_assign_terms_priority_alias_and_fallback(self):
        rules = {
            "fallback": "n1",
            "nodes": [
                {"id": "n1", "label": "价格", "pattern": "价格|价格"},
                {"id": "sub", "label": "副卡", "pattern": "副卡.*申领"},
                {"id": "n2", "label": "申领", "pattern": "申领", "aliasOf": "sub"},
            ],
        }
        buckets, labels = assign_terms(
            ["副卡申领条件", "移动价格", "示例商品价格", "随便一个词"], rules
        )
        self.assertEqual(buckets["sub"], ["副卡申领条件"])
        self.assertEqual(buckets["n1"], ["移动价格", "示例商品价格", "随便一个词"])
        self.assertEqual(labels["sub"], "副卡")

    def test_empty_tree_is_valid(self):
        self.assertEqual(validate_tree(empty_tree()), [])

    def test_node_id_is_deterministic(self):
        self.assertEqual(make_node_id("价格方案"), make_node_id("价格方案"))
        self.assertNotEqual(make_node_id("价格方案"), make_node_id("申领攻略"))

    def test_empty_rules_skip_without_writing(self):
        self.write_json("config/curated-tree.json", {"schema": "rules/curated-tree/v1"})
        report = build_curated_tree(self.root)
        self.assertTrue(report["skipped"])
        self.assertIn("无 curated 规则", report["reason"])
        self.assertFalse((self.root / "data" / "tree.json").exists())
        # 跳过也留痕：非 dry-run 写报告，但不写 tree
        self.assertEqual(self.read_json("reports/curate-tree.json")["skipped"], True)

    def test_no_signals_skip_without_writing(self):
        self.write_json("data/signals.json", signals_doc([]))
        report = build_curated_tree(self.root)
        self.assertTrue(report["skipped"])
        self.assertIn("无 signals", report["reason"])
        self.assertFalse((self.root / "data" / "tree.json").exists())
        self.assertEqual(self.read_json("reports/curate-tree.json")["skipped"], True)

    def test_build_tree_hierarchy_and_report(self):
        report = build_curated_tree(self.root)
        self.assertFalse(report["skipped"])
        tree = self.read_json("data/tree.json")
        self.assertEqual(validate_tree(tree), [])
        by_id = {node["id"]: node for node in tree["nodes"]}
        self.assertEqual(by_id["auto-scene"]["parent"], "n0")
        self.assertEqual(by_id["auto-sub"]["parent"], "auto-scene")
        self.assertIn("auto-sub", by_id["auto-scene"]["children"])
        self.assertEqual(by_id["auto-sub"]["keywords"], ["副卡申领条件", "副卡申领流程"])
        self.assertTrue(all(node.get("origin") == "curated" for node in tree["nodes"]))
        self.assertEqual(report["provider"], "assistant-curated")
        self.assertEqual(report["covered"], len(TERMS))
        self.assertEqual(self.read_json("reports/curate-tree.json")["stage"], "curate-tree")

    def test_dry_run_zero_write(self):
        report = build_curated_tree(self.root, dry_run=True)
        self.assertFalse(report["skipped"])
        self.assertTrue(report["dryRun"])
        self.assertFalse((self.root / "data" / "tree.json").exists())
        self.assertFalse((self.root / "reports" / "curate-tree.json").exists())
        self.assertFalse((self.root / "reports" / ".tree-state.json").exists())
        self.assertFalse((self.root / "snapshots").exists())

    def test_invalid_parent_rejected_without_breaking_tree(self):
        rules = json.loads(json.dumps(RULES))
        rules["nodes"].append(
            {"id": "bad", "label": "坏节点", "pattern": "坏词", "parent": "missing-parent"}
        )
        self.write_json("config/curated-tree.json", rules)
        self.write_json("data/signals.json", signals_doc(TERMS + ["坏词一", "坏词二"]))
        report = build_curated_tree(self.root)
        self.assertFalse(report["skipped"])
        self.assertIn({"id": "bad", "reason": "invalid-parent"}, report["rejected"])
        tree = self.read_json("data/tree.json")
        self.assertEqual(validate_tree(tree), [])
        self.assertNotIn("bad", {node["id"] for node in tree["nodes"]})

    def test_too_few_terms_rejected(self):
        rules = json.loads(json.dumps(RULES))
        rules["minTermsPerNode"] = 5
        self.write_json("config/curated-tree.json", rules)
        report = build_curated_tree(self.root)
        self.assertTrue(
            any(item["reason"] == "too-few-terms" for item in report["rejected"])
        )
        tree = self.read_json("data/tree.json")
        self.assertEqual([node["id"] for node in tree["nodes"]], ["auto-scene"])

    def test_max_nodes_enforced(self):
        limits = json.loads(json.dumps(LIMITS))
        limits["maxNodes"] = 2
        self.write_json("config/signals-tree.json", limits)
        report = build_curated_tree(self.root)
        self.assertTrue(any(item["reason"] == "max-nodes" for item in report["rejected"]))
        self.assertEqual(len(self.read_json("data/tree.json")["nodes"]), 2)

    def test_max_depth_enforced(self):
        limits = json.loads(json.dumps(LIMITS))
        limits["maxDepth"] = 1
        self.write_json("config/signals-tree.json", limits)
        report = build_curated_tree(self.root)
        self.assertTrue(
            any(item["id"] == "auto-sub" and item["reason"] == "too-deep" for item in report["rejected"])
        )
        self.assertEqual(validate_tree(self.read_json("data/tree.json")), [])

    def test_existing_keywords_replaced_not_appended(self):
        first = build_curated_tree(self.root)
        self.assertFalse(first["skipped"])
        self.write_json(
            "data/signals.json",
            signals_doc(
                ["基础费多少", "价格标准", "副卡申领条件", "副卡申领流程", "申领攻略", "申请入口"]
            ),
        )
        second = build_curated_tree(self.root)
        self.assertFalse(second["skipped"])
        tree = self.read_json("data/tree.json")
        by_id = {node["id"]: node for node in tree["nodes"]}
        self.assertEqual(by_id["n1"]["keywords"], ["基础费多少", "价格标准"])
        self.assertNotIn("示例商品价格", by_id["n1"]["keywords"])
        self.assertEqual(by_id["auto-sub"]["keywords"], ["副卡申领条件", "副卡申领流程"])

    def test_rerun_is_idempotent(self):
        build_curated_tree(self.root)
        first = self.read_json("data/tree.json")
        build_curated_tree(self.root)
        second = self.read_json("data/tree.json")
        first.pop("version", None)
        second.pop("version", None)
        self.assertEqual(first, second)

    def test_compute_stats_without_state_file(self):
        self.write_json("data/signals.json", signals_doc(["基础费多少", "副卡申领条件"]))
        stats = compute_stats(self.read_json("data/signals.json"), {})
        self.assertEqual(stats["count"], 2)
        self.assertEqual(stats["sources"], 1)
        self.assertEqual(stats["newRate"], 1.0)

    def test_compute_stats_uses_previous_signatures(self):
        stats = compute_stats(
            self.read_json("data/signals.json"), {"signatures": TERMS[:3]}
        )
        self.assertEqual(stats["count"], len(TERMS))
        self.assertEqual(stats["sources"], 1)
        self.assertEqual(stats["newRate"], round(3 / len(TERMS), 4))


if __name__ == "__main__":
    unittest.main()
