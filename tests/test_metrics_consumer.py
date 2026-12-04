"""R2 消费端门禁单测：estimated 估算不产裁剪提案、CLI metrics stage 与串跑。

全部临时 root + 注入文档/fetch，零真实网络、零真实 key、不写真实仓库。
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

from tree import run_prune, slugify  # noqa: E402
from tree.cli import run_tree_stage, run_metrics_then_prune  # noqa: E402
from metrics import provider  # noqa: E402

KEY = "bing-test-key-1234567890"
RULES = {
    "activeMinImpressions": 100, "activeMinClicks": 5,
    "watchMinImpressions": 20, "minPagesForNodeReview": 1,
}
TREE = {
    "schema": "tree/v1", "version": 1,
    "root": {"id": "n0", "label": "示例商品", "topic": "示例商品", "children": ["n1"]},
    "nodes": [
        {"id": "n1", "label": "价格方案", "topic": "价格", "parent": "n0",
         "children": [], "keywords": [], "origin": "curated"},
    ],
}
ARTICLES = [{"id": "a-stale", "questionId": "n1"}, {"id": "a-none", "questionId": "n1"}]


def page(article_id):
    return f"/blog/{slugify(article_id)}.html"


class FakeResponse:
    def __init__(self, payload, status=200, ok=True, text=""):
        self._payload = payload
        self.status_code = status
        self.ok = ok
        self.text = text or json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload


class EstimatedGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "reports").mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _zero_rows_metrics(self, estimated):
        return {
            "schema": "metrics/v1",
            "provider": "site-estimate",
            "estimated": estimated,
            "rows": [
                {"page": page("a-stale"), "impressions": 2, "clicks": 0, "avgPosition": 9, "collectedAt": "2026-11-28"},
                {"page": page("a-none"), "impressions": 1, "clicks": 0, "avgPosition": 9, "collectedAt": "2026-11-28"},
            ],
        }

    def test_estimated_true_no_tree_proposals(self):
        report = run_prune(
            self.root, rules_doc=RULES,
            metrics_doc=self._zero_rows_metrics(True),
            articles_doc={"articles": ARTICLES}, tree_doc=TREE,
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertEqual(report["status"], "observe-only")
        self.assertTrue(report["estimated"])
        self.assertEqual(report["treeProposals"], [])
        self.assertIn("估算", report["note"])
        # 四状态仍标注供观察
        self.assertEqual(len(report["decisions"]), 2)
        self.assertTrue(all(d["state"] == "stale" for d in report["decisions"]))

    def test_estimated_false_produces_review_proposals(self):
        report = run_prune(
            self.root, rules_doc=RULES,
            metrics_doc=self._zero_rows_metrics(False),
            articles_doc={"articles": ARTICLES}, tree_doc=TREE,
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertEqual(report["status"], "ready")
        self.assertFalse(report["estimated"])
        self.assertEqual(len(report["treeProposals"]), 1)
        self.assertEqual(report["treeProposals"][0]["action"], "review")

    def test_estimated_report_written_not_tree(self):
        run_prune(
            self.root, rules_doc=RULES,
            metrics_doc=self._zero_rows_metrics(True),
            articles_doc={"articles": ARTICLES}, tree_doc=TREE,
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        written = json.loads((self.root / "reports/prune.json").read_text(encoding="utf-8"))
        self.assertEqual(written["status"], "observe-only")
        self.assertFalse((self.root / "data/tree.json").exists())


class CLIMetricsStageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir(parents=True, exist_ok=True)
        (self.root / "reports").mkdir(parents=True, exist_ok=True)
        (self.root / "config/metrics.json").write_text(json.dumps({
            "schema": "rules/metrics/v1", "provider": "bing",
            "fallbackProvider": "site-estimate", "siteUrl": "https://example.com/", "limit": 100,
        }, ensure_ascii=False), encoding="utf-8")
        (self.root / "config/prune.json").write_text(json.dumps(RULES, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_unknown_stage_skipped(self):
        r = run_tree_stage("bogus", self.root)
        self.assertTrue(r["skipped"])
        self.assertIn("未知 stage", r["reason"])

    def test_metrics_stage_with_bing(self):
        r = run_tree_stage(
            "metrics", self.root,
            env={provider.ENV_BING_KEY: KEY},
            fetch_fn=lambda url, opts: FakeResponse({"d": [
                {"Query": "/", "Impressions": 120, "Clicks": 12, "Date": "2026-11-28"},
            ]}),
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertEqual(r["stage"], "fetch-metrics")
        self.assertEqual(r["provider"], "bing")
        self.assertFalse(r["degraded"])
        self.assertFalse(r["estimated"])
        self.assertEqual(r["rows"], 1)

    def test_metrics_stage_missing_env_falls_back(self):
        r = run_tree_stage(
            "metrics", self.root, env={},
            fetch_fn=lambda url, opts: FakeResponse({}, text="<a class='result__a'>x</a>"),
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertEqual(r["provider"], "site-estimate")
        self.assertTrue(r["estimated"])
        self.assertFalse(r["degraded"])

    def test_metrics_then_prune_chain(self):
        r = run_metrics_then_prune(
            self.root,
            env={provider.ENV_BING_KEY: KEY},
            fetch_fn=lambda url, opts: FakeResponse({"d": [
                {"Query": "/", "Impressions": 120, "Clicks": 12, "Date": "2026-11-28"},
            ]}),
            now_fn=lambda: "2026-11-28T00:00:00Z",
            articles_doc={"articles": []}, tree_doc=TREE,
        )
        self.assertEqual(r["stage"], "metrics+prune")
        self.assertEqual(r["metrics"]["provider"], "bing")
        self.assertEqual(r["prune"]["stage"], "prune")
        self.assertEqual(r["prune"]["rows"], 1)

    def test_metrics_then_prune_estimated_blocks_proposals(self):
        # 主通道缺 key → site: 兜底 → prune 应 observe-only、不产提案
        r = run_metrics_then_prune(
            self.root, env={},
            fetch_fn=lambda url, opts: FakeResponse({}, text="<a class='result__a'>x</a>"),
            now_fn=lambda: "2026-11-28T00:00:00Z",
            articles_doc={"articles": ARTICLES}, tree_doc=TREE,
        )
        self.assertTrue(r["metrics"]["estimated"])
        self.assertEqual(r["prune"]["status"], "observe-only")
        self.assertEqual(r["prune"]["treeProposals"], [])

    def test_metrics_dry_run_zero_writes(self):
        r = run_tree_stage(
            "metrics", self.root, dry_run=True,
            env={provider.ENV_BING_KEY: KEY},
            fetch_fn=lambda url, opts: FakeResponse({"d": []}),
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertEqual(r["written"], {})
        self.assertFalse((self.root / "data/metrics/latest.json").exists())
        self.assertFalse((self.root / "reports/metrics.json").exists())


if __name__ == "__main__":
    unittest.main()
