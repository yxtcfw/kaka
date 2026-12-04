"""T3 维护与编排单测：prune 四状态、cadence 兜底、CLI 统一分发。

全部使用临时 root + 注入文档/函数，不发网络、不写真实仓库。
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

from tree import run_cadence, run_prune, slugify, state_of  # noqa: E402
from tree.cli import run_tree_stage  # noqa: E402

PRUNE_RULES = {
    "schema": "rules/prune/v1",
    "activeMinImpressions": 100,
    "activeMinClicks": 5,
    "watchMinImpressions": 20,
    "minPagesForNodeReview": 1,
}

TREE = {
    "schema": "tree/v1",
    "version": 1,
    "root": {"id": "n0", "label": "示例商品", "topic": "示例商品", "children": ["n1", "n2"]},
    "nodes": [
        {"id": "n1", "label": "价格方案", "topic": "价格", "parent": "n0", "children": [], "keywords": [], "origin": "curated"},
        {"id": "n2", "label": "申领攻略", "topic": "申领", "parent": "n0", "children": [], "keywords": [], "origin": "curated"},
    ],
}

ARTICLES = [
    {"id": "a-active", "questionId": "n1"},
    {"id": "a-watch", "questionId": "n1"},
    {"id": "a-stale", "questionId": "n2"},
    {"id": "a-none", "questionId": "n2"},
]


def page(article_id: str) -> str:
    return f"/blog/{slugify(article_id)}.html"


class PruneStateTests(unittest.TestCase):
    def test_strict_greater_thresholds(self):
        self.assertEqual(state_of({"impressions": 101, "clicks": 6}, PRUNE_RULES), "active")
        self.assertEqual(state_of({"impressions": 100, "clicks": 6}, PRUNE_RULES), "watch")
        self.assertEqual(state_of({"impressions": 21, "clicks": 0}, PRUNE_RULES), "watch")
        self.assertEqual(state_of({"impressions": 20, "clicks": 0}, PRUNE_RULES), "stale")
        self.assertEqual(state_of(None, PRUNE_RULES), "unmatched")

    def test_slugify_keeps_chinese_and_folds_symbols(self):
        self.assertEqual(slugify("A Active"), "a-active")
        self.assertEqual(slugify("价格/方案_2026"), "价格-方案-2026")
        self.assertEqual(slugify("!!!"), "item")


class PruneRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        (self.root / "data").mkdir()
        (self.root / "reports").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def write_json(self, rel, doc):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def read_json(self, rel):
        return json.loads((self.root / rel).read_text(encoding="utf-8"))

    def test_empty_rows_no_data_no_conclusion(self):
        report = run_prune(
            self.root,
            rules_doc=PRUNE_RULES,
            metrics_doc={"rows": [], "provider": "bing"},
            articles_doc={"articles": ARTICLES},
            tree_doc=TREE,
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertEqual(report["status"], "no-data")
        self.assertTrue(report["skipped"])
        self.assertEqual(report["counts"], {})
        self.assertEqual(report["decisions"], [])
        self.assertEqual(report["treeProposals"], [])
        self.assertEqual(self.read_json("reports/prune.json")["status"], "no-data")

    def test_empty_rows_dry_run_zero_write(self):
        report = run_prune(
            self.root,
            rules_doc=PRUNE_RULES,
            metrics_doc={"rows": []},
            dry_run=True,
        )
        self.assertTrue(report["skipped"])
        self.assertFalse((self.root / "reports" / "prune.json").exists())

    def test_four_states_and_review_proposals(self):
        rows = [
            {"page": page("a-active"), "impressions": 500, "clicks": 20},
            {"page": page("a-watch"), "impressions": 50, "clicks": 1},
            {"page": page("a-stale"), "impressions": 5, "clicks": 0},
        ]
        report = run_prune(
            self.root,
            rules_doc=PRUNE_RULES,
            metrics_doc={"rows": rows, "provider": "bing"},
            articles_doc={"articles": ARTICLES},
            navlinks_doc={"items": [{"navId": "nav-x"}]},
            tree_doc=TREE,
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertEqual(report["status"], "ready")
        self.assertFalse(report["skipped"])
        counts = report["counts"]
        self.assertEqual(counts["active"], 1)
        self.assertEqual(counts["watch"], 1)
        self.assertEqual(counts["stale"], 1)
        self.assertEqual(counts["unmatched"], 1)
        # n2 下两篇都 stale/unmatched → review 提案；n1 有 active/watch → 不提案
        proposals = report["treeProposals"]
        self.assertEqual([item["questionId"] for item in proposals], ["n2"])
        self.assertEqual(proposals[0]["action"], "review")
        self.assertIn(f"/nav/{slugify('nav-x')}.html", report["unmatched"])

    def test_prune_never_writes_tree(self):
        self.write_json("data/tree.json", TREE)
        rows = [{"page": page("a-stale"), "impressions": 1, "clicks": 0}]
        run_prune(
            self.root,
            rules_doc=PRUNE_RULES,
            metrics_doc={"rows": rows},
            articles_doc={"articles": ARTICLES},
            tree_doc=TREE,
        )
        self.assertEqual(self.read_json("data/tree.json"), TREE)

    def test_min_pages_for_node_review(self):
        rules = dict(PRUNE_RULES, minPagesForNodeReview=5)
        rows = [{"page": page("a-stale"), "impressions": 1, "clicks": 0}]
        report = run_prune(
            self.root,
            rules_doc=rules,
            metrics_doc={"rows": rows},
            articles_doc={"articles": ARTICLES},
            tree_doc=TREE,
        )
        self.assertEqual(report["treeProposals"], [])


class CadenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        (self.root / "reports").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def write_json(self, rel, doc):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def read_json(self, rel):
        return json.loads((self.root / rel).read_text(encoding="utf-8"))

    def test_not_overdue_no_grow_call(self):
        calls = []
        report = run_cadence(
            self.root,
            rules_doc={"overdueDays": 10},
            state={"lastSuccessfulGrowAt": "2026-11-25T00:00:00Z"},
            grow_fn=lambda **kw: calls.append(kw) or {"skipped": False},
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertEqual(report["action"], "none")
        self.assertEqual(report["ageDays"], 3.0)
        self.assertEqual(calls, [])
        self.assertEqual(self.read_json("reports/tree-overdue.json")["action"], "none")

    def test_overdue_triggers_grow(self):
        calls = []
        def grow(**kw):
            calls.append(kw)
            return {"skipped": False, "nodesAdded": 1, "keywordsAdded": 2, "degraded": False}

        report = run_cadence(
            self.root,
            rules_doc={"overdueDays": 10},
            state={"lastSuccessfulGrowAt": "2026-11-01T00:00:00Z"},
            grow_fn=grow,
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertEqual(report["action"], "triggered")
        self.assertEqual(len(calls), 1)
        self.assertEqual(report["grow"]["nodesAdded"], 1)
        self.assertIsNone(report["alert"])

    def test_overdue_threshold_skipped(self):
        report = run_cadence(
            self.root,
            rules_doc={"overdueDays": 10},
            state={},
            grow_fn=lambda **kw: {"skipped": True, "reason": "uncovered 1<50"},
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertEqual(report["action"], "skipped-threshold")
        self.assertIn("uncovered", report["grow"]["reason"])

    def test_same_day_duplicate_no_grow_call(self):
        # overdueDays=0：今天 06:00 已成功补跑，23:00 再检查时超期但同日已跑 → 去重不重跑
        calls = []
        report = run_cadence(
            self.root,
            rules_doc={"overdueDays": 0},
            state={"lastSuccessfulGrowAt": "2026-11-28T06:00:00Z"},
            grow_fn=lambda **kw: calls.append(kw) or {"skipped": False},
            now_fn=lambda: "2026-11-28T23:00:00Z",
        )
        self.assertEqual(report["action"], "skipped-duplicate")
        self.assertEqual(calls, [])

    def test_runs_form_is_accepted(self):
        report = run_cadence(
            self.root,
            rules_doc={"overdueDays": 0},
            state={"runs": [{"stage": "grow-tree", "at": "2026-11-28T06:00:00Z"}]},
            grow_fn=lambda **kw: {"skipped": False},
            now_fn=lambda: "2026-11-28T23:00:00Z",
        )
        self.assertEqual(report["action"], "skipped-duplicate")

    def test_consecutive_degraded_gives_critical_and_manual_step(self):
        self.write_json("reports/tree-overdue.json", {"alert": "critical"})
        report = run_cadence(
            self.root,
            rules_doc={"overdueDays": 10},
            state={},
            grow_fn=lambda **kw: {"skipped": False, "degraded": True, "reason": "model-down"},
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertEqual(report["alert"], "critical")
        self.assertIn("手动 dispatch", report["manualStep"])

    def test_single_degraded_has_alert_but_no_manual_step(self):
        report = run_cadence(
            self.root,
            rules_doc={"overdueDays": 10},
            state={},
            grow_fn=lambda **kw: {"skipped": False, "degraded": True},
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertEqual(report["alert"], "critical")
        self.assertIsNone(report["manualStep"])

    def test_cadence_dry_run_zero_write(self):
        report = run_cadence(
            self.root,
            rules_doc={"overdueDays": 10},
            state={},
            grow_fn=lambda **kw: {"skipped": False, "degraded": False},
            now_fn=lambda: "2026-11-28T00:00:00Z",
            dry_run=True,
        )
        self.assertEqual(report["action"], "triggered")
        self.assertTrue(report["dryRun"])
        self.assertFalse((self.root / "reports" / "tree-overdue.json").exists())


class CliStageTests(unittest.TestCase):
    def test_unknown_stage_returns_skipped_report(self):
        report = run_tree_stage("bogus", Path("/tmp"))
        self.assertTrue(report["skipped"])
        self.assertIn("未知 stage", report["reason"])

    def test_cli_prune_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "reports").mkdir()
            (root / "config" / "prune.json").write_text(
                json.dumps(PRUNE_RULES, ensure_ascii=False), encoding="utf-8"
            )
            (root / "data").mkdir()
            (root / "data" / "metrics").mkdir()
            (root / "data" / "metrics" / "latest.json").write_text(
                json.dumps({"rows": []}, ensure_ascii=False), encoding="utf-8"
            )
            report = run_tree_stage("prune", root)
            self.assertEqual(report["stage"], "prune")
            self.assertEqual(report["status"], "no-data")


if __name__ == "__main__":
    unittest.main()
