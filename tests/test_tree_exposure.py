"""曝光回流归因与新候选单测：纯函数、临时 root、零写盘、零网络。"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
SCHEMAS = REPO / "schemas"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree.exposure import build_exposure, merge_exposure_signals  # noqa: E402
from tree.questions import apply_question_tree, build_candidates, run_questions  # noqa: E402

CANDIDATE_SCHEMA = json.loads((SCHEMAS / "question-candidates-v1.json").read_text(encoding="utf-8"))
TREE_SCHEMA = json.loads((SCHEMAS / "question-tree-v1.json").read_text(encoding="utf-8"))


def rules(exposure_min=1000):
    return {
        "schema": "question-tree-rules/v1",
        "version": 1,
        "theme": "test-theme",
        "intentPatterns": {"location": "入口|哪里申领|申领渠道"},
        "objectLexicon": ["测试品类"],
        "questionClasses": [{
            "id": "entry",
            "label": "申领入口在哪里、怎么判断正规",
            "pattern": "入口|哪里申领|申领渠道",
            "intent": "location",
            "definition": "用户需要找到可信入口的问题类。",
            "slug": "topic:entry",
        }],
        "filters": {
            "minTermsPerClass": 2,
            "minSources": 2,
            "dropPureEntity": True,
            "maxCandidatesPerRun": 20,
            "exposureMinImpressions": exposure_min,
        },
        "maxNewClassesPerRun": 2,
    }


def metrics(rows=None):
    return {"schema": "metrics/v1", "provider": "bing", "estimated": False,
            "rows": rows if rows is not None else []}


def row(page, impressions=2000, clicks=30):
    return {"page": page, "impressions": impressions, "clicks": clicks,
            "avgPosition": 3.0, "collectedAt": "2026-12-02"}


class ExposureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_disabled_by_default(self):
        result = build_exposure(self.root, metrics([row("/nav/n1")]))
        self.assertTrue(result["skipped"])
        self.assertIn("disabled", result["reason"])
        self.assertEqual(result["signals"], [])

    def test_attribution_by_nav_topic(self):
        nav = {"schema": "navlinks/v3", "items": [
            {"navId": "n1", "title": "条目一", "tags": ["topic:entry"]}]}
        tree = {"schema": "question-tree/v1", "concepts": [
            {"id": "q-entry", "type": "QuestionConcept", "prefLabel": "入口",
             "slug": "topic:entry", "intent": "location"}]}
        cfg = {"enabled": True, "minImpressions": 1000}
        result = build_exposure(self.root, metrics([row("/nav/n1", 3000, 50)]),
                                config=cfg, nav_doc=nav, tree_doc=tree,
                                rules_doc=rules())
        self.assertFalse(result["skipped"])
        self.assertEqual(result["weights"]["q-entry"]["impressions"], 3000.0)
        self.assertEqual(result["stats"]["attributed"], 1)
        self.assertEqual(result["signals"], [])

    def test_new_terms_only_from_real_page_data(self):
        articles = {"schema": "articles/v1", "articles": [
            {"id": "a1", "title": "申领入口在哪里，怎么判断正规",
             "questionId": [], "origin": "manual"}]}
        cfg = {"enabled": True, "minImpressions": 1000, "maxTermsPerPage": 3}
        result = build_exposure(self.root, metrics([row("/articles/a1", 2500)]),
                                config=cfg, articles_doc=articles,
                                tree_doc={"concepts": []}, rules_doc=rules())
        self.assertEqual(result["stats"]["newTerms"], 1)
        signal = result["signals"][0]
        self.assertEqual(signal["term"], "申领入口在哪里，怎么判断正规")
        self.assertEqual(signal["source"], "exposure:bing")
        self.assertEqual(signal["query"], "/articles/a1")
        self.assertEqual(signal["exposure"]["impressions"], 2500.0)

    def test_below_threshold_and_unmatched_terms_dropped(self):
        articles = {"schema": "articles/v1", "articles": [
            {"id": "a1", "title": "申领入口在哪里怎么判断正规", "questionId": []}]}
        cfg = {"enabled": True, "minImpressions": 1000}
        low = build_exposure(self.root, metrics([row("/articles/a1", 999)]),
                             config=cfg, articles_doc=articles, rules_doc=rules())
        self.assertEqual(low["stats"]["belowThreshold"], 1)
        self.assertEqual(low["signals"], [])
        other = build_exposure(self.root, metrics([row("/articles/a1", 2000)]),
                               config=cfg, articles_doc=articles,
                               rules_doc={"questionClasses": []})
        self.assertEqual(other["signals"], [])

    def test_merge_keeps_history_and_dedupes(self):
        prior = {"schema": "signals/v1", "items": [
            {"term": "既有词", "source": "baidu-suggest", "collectedAt": "2026-01-01"}]}
        exposure = {"signals": [
            {"term": "既有词", "source": "exposure:bing", "query": "/articles/a1"},
            {"term": "新词", "source": "exposure:bing", "query": "/articles/a1"}]}
        merged = merge_exposure_signals(prior, exposure)
        self.assertEqual([i["term"] for i in merged["items"]], ["既有词", "新词"])
        self.assertEqual(merged["items"][0]["source"], "baidu-suggest")

    def test_exposure_exemption_only_when_configured(self):
        items = [{"term": f"申领入口在哪里-{i}", "source": "exposure:bing",
                  "query": "/articles/a1", "exposure": {"impressions": 2000}}
                 for i in range(3)]
        doc = {"schema": "signals/v1", "items": items}
        allowed = build_candidates(doc, rules(1000), root=self.root,
                                   candidate_schema=CANDIDATE_SCHEMA)
        self.assertEqual(len(allowed["doc"]["candidates"]), 3)
        self.assertEqual(allowed["stats"]["exposureExemptClasses"], 1)
        blocked = build_candidates(doc, rules(0), root=self.root,
                                   candidate_schema=CANDIDATE_SCHEMA)
        self.assertEqual(blocked["doc"]["candidates"], [])
        self.assertEqual(blocked["stats"]["droppedMinSources"], 3)

    def test_cli_questions_loads_latest_metrics_from_disk(self):
        from tree.cli import run_tree_stage

        (self.root / "config").mkdir()
        (self.root / "data").mkdir()
        (self.root / "schemas").mkdir()
        (self.root / "data" / "metrics").mkdir()
        (self.root / "config" / "exposure-questions.json").write_text(
            json.dumps({"enabled": True, "minImpressions": 1000}, ensure_ascii=False),
            encoding="utf-8")
        (self.root / "config" / "question-tree-rules.json").write_text(
            json.dumps(rules(), ensure_ascii=False), encoding="utf-8")
        for name in ("question-tree-v1.json", "question-candidates-v1.json"):
            shutil.copy(SCHEMAS / name, self.root / "schemas" / name)
        for rel, doc in (
            ("data/signals.json", {"schema": "signals/v1", "items": []}),
            ("data/metrics/latest.json", metrics([row("/articles/a1", 2500)])),
            ("data/articles.json", {"articles": [
                {"id": "a1", "title": "申领入口在哪里，怎么判断正规", "questionId": []}]}),
            ("data/navlinks.json", {"items": []}),
            ("data/nav-details.json", {"pages": []}),
            ("data/tree.json", {"schema": "question-tree/v1", "concepts": []}),
        ):
            (self.root / rel).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        tree_before = (self.root / "data" / "tree.json").read_bytes()
        report = run_tree_stage("questions", self.root, dry_run=True, apply=False)
        self.assertEqual(report["exposure"]["stats"]["newTerms"], 1)
        self.assertEqual((self.root / "data" / "tree.json").read_bytes(), tree_before)

    def test_auto_apply_writes_tree_with_snapshot_and_is_idempotent(self):
        (self.root / "schemas").mkdir()
        for name in ("question-tree-v1.json", "question-candidates-v1.json"):
            shutil.copy(SCHEMAS / name, self.root / "schemas" / name)
        (self.root / "data").mkdir()
        (self.root / "data" / "tree.json").write_text(
            json.dumps({"schema": "question-tree/v1", "version": 1,
                        "theme": "test-theme", "concepts": []}, ensure_ascii=False),
            encoding="utf-8")
        rule_doc = rules()
        rule_doc["filters"]["minTermsPerClass"] = 1
        report = run_questions(
            self.root,
            signals_doc={"schema": "signals/v1", "items": []},
            rules_doc=rule_doc,
            tree_doc={"schema": "question-tree/v1", "concepts": []},
            metrics_doc=metrics([row("/articles/a1", 2500)]),
            exposure_config={"enabled": True, "minImpressions": 1000},
            articles_doc={"articles": [
                {"id": "a1", "title": "申领入口在哪里，怎么判断正规", "questionId": []}]},
            nav_doc={"items": []}, details_doc={"pages": []},
            now_fn=lambda: "2026-12-02",
            candidate_schema=CANDIDATE_SCHEMA, tree_schema=TREE_SCHEMA,
        )
        self.assertTrue(report["approvalRequired"])
        first = apply_question_tree(self.root, report, now_fn=lambda: "2026-12-02")
        self.assertTrue(first["wrote"])
        self.assertTrue(first.get("snapshot"))
        written = json.loads((self.root / "data" / "tree.json").read_text(encoding="utf-8"))
        self.assertEqual(len(written["concepts"]), 1)
        second = apply_question_tree(self.root, report, now_fn=lambda: "2026-12-02")
        self.assertTrue(second["skipped"])
        self.assertTrue(second.get("unchanged"))

    def test_run_questions_accepts_metrics_doc_and_never_writes(self):
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        report = run_questions(
            self.root,
            signals_doc={"schema": "signals/v1", "items": []},
            rules_doc=rules(),
            tree_doc={"schema": "question-tree/v1", "concepts": []},
            metrics_doc=metrics([row("/articles/a1", 2500)]),
            exposure_config={"enabled": True, "minImpressions": 1000},
            articles_doc={"articles": [
                {"id": "a1", "title": "申领入口在哪里，怎么判断正规", "questionId": []}]},
            nav_doc={"items": []}, details_doc={"pages": []},
            now_fn=lambda: "2026-12-02",
            candidate_schema=CANDIDATE_SCHEMA, tree_schema=TREE_SCHEMA,
        )
        self.assertEqual(report["exposure"]["stats"]["newTerms"], 1)
        self.assertEqual(report["candidates"], 1)
        self.assertFalse(report["wrote"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})


if __name__ == "__main__":
    unittest.main()
