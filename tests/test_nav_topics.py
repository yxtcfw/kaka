"""nav↔问题树自动关联单测：精度门槛、topN、只增不删、幂等、dry-run 零写盘。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

from articles.link_topics import (DEFAULT_RULES, load_rules, plan_links,  # noqa: E402
                                  run_link_topics)


def make_root(tmp: Path, *, concepts: list[dict], cards: list[dict],
              bodies: list[dict] | None = None, rules: dict | None = None) -> Path:
    (tmp / "data").mkdir(parents=True, exist_ok=True)
    (tmp / "config").mkdir(parents=True, exist_ok=True)
    (tmp / "reports").mkdir(parents=True, exist_ok=True)
    (tmp / "data" / "navlinks.json").write_text(
        json.dumps({"schema": "navlinks/v3", "items": cards}, ensure_ascii=False), encoding="utf-8")
    (tmp / "data" / "tree.json").write_text(
        json.dumps({"schema": "question-tree/v1", "concepts": concepts}, ensure_ascii=False), encoding="utf-8")
    (tmp / "data" / "nav-details.json").write_text(
        json.dumps({"schema": "nav-details/v1", "pages": bodies or []}, ensure_ascii=False), encoding="utf-8")
    (tmp / "config" / "nav-topic-rules.json").write_text(
        json.dumps(rules if rules is not None else DEFAULT_RULES, ensure_ascii=False), encoding="utf-8")
    return tmp


def concept(slug: str, keywords: list[str] | None = None) -> dict:
    return {"id": "q-" + slug.split(":")[-1], "slug": slug,
            "prefLabel": slug, "keywords": keywords or [], "altLabel": []}


class LinkTopicsTests(unittest.TestCase):
    def test_high_precision_gate_blocks_generic_body_terms(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 正文只有通用转录词“销户方式”，没有配置的高精度词 → 零关联。
            rules = dict(DEFAULT_RULES, featureTerms={"topic:claim-risk": ["低价"]})
            make_root(root, concepts=[concept("topic:claim-risk")],
                      cards=[{"navId": "n1", "title": "卡", "tags": []}],
                      bodies=[{"navId": "n1", "body": "销户方式：APP"}], rules=rules)
            doc, report = plan_links(root, load_rules(root))
            self.assertEqual(report["added"], 0)
            self.assertEqual(report["noEvidence"], ["topic:claim-risk"])
            self.assertEqual(doc["items"][0]["tags"], [])

    def test_top3_and_evidence_ranking(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rules = dict(DEFAULT_RULES, topN=2,
                         featureTerms={"topic:spec-params": ["全国通用"]})
            cards = [{"navId": f"n{i}", "title": f"卡{i}", "tags": []} for i in range(4)]
            bodies = [{"navId": f"n{i}", "body": "全国通用" if i in (1, 2, 3) else "无"} for i in range(4)]
            make_root(root, concepts=[concept("topic:spec-params", ["192G"])],
                      cards=cards, bodies=bodies, rules=rules)
            doc, report = plan_links(root, load_rules(root))
            topic = report["topics"][0]
            self.assertEqual(topic["candidateCount"], 3)
            self.assertEqual(len(topic["selected"]), 2)
            self.assertEqual(set(topic["selected"]), {"n1", "n2", "n3"}.intersection(topic["selected"]))
            self.assertTrue(all(any(h in "全国通用" for h in e["bodyHits"])
                                for e in topic["evidence"]))

    def test_only_adds_tags_never_removes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rules = dict(DEFAULT_RULES, topN=1,
                         featureTerms={"topic:pricing": ["基础费"]})
            cards = [{"navId": "n1", "title": "卡", "tags": ["手动标签", "topic:entry"]}]
            make_root(root, concepts=[concept("topic:pricing")],
                      cards=cards, bodies=[{"navId": "n1", "body": "基础费"}], rules=rules)
            doc, report = plan_links(root, load_rules(root))
            self.assertEqual(report["added"], 1)
            self.assertEqual(doc["items"][0]["tags"], ["手动标签", "topic:entry", "topic:pricing"])

    def test_idempotent_plan_and_apply(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rules = dict(DEFAULT_RULES, topN=1, featureTerms={"topic:eligibility": ["身份证"]})
            cards = [{"navId": "n1", "title": "卡", "tags": []}]
            make_root(root, concepts=[concept("topic:eligibility")],
                      cards=cards, bodies=[{"navId": "n1", "body": "需要身份证"}], rules=rules)
            first, _ = plan_links(root, load_rules(root))
            (root / "data" / "navlinks.json").write_text(
                json.dumps(first, ensure_ascii=False), encoding="utf-8")
            second, report2 = plan_links(root, load_rules(root))
            self.assertEqual(first, second)
            self.assertEqual(report2["added"], 0)

    def test_dry_run_zero_write_and_apply_writes_report(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rules = dict(DEFAULT_RULES, topN=1, featureTerms={"topic:operators": ["丙网"]})
            make_root(root, concepts=[concept("topic:operators")],
                      cards=[{"navId": "n1", "title": "丙网卡", "tags": []}], rules=rules)
            before = (root / "data" / "navlinks.json").read_text(encoding="utf-8")
            dry = run_link_topics(root, dry_run=True, rules=load_rules(root))
            self.assertEqual(dry["wrote"], [])
            self.assertEqual((root / "data" / "navlinks.json").read_text(encoding="utf-8"), before)
            self.assertFalse((root / "reports" / "nav-topics.json").exists())

            applied = run_link_topics(root, dry_run=False, rules=load_rules(root),
                                      now_fn=lambda: "2026-12-04T00:00:00+00:00")
            self.assertEqual(applied["added"], 1)
            self.assertIn("data/navlinks.json", applied["wrote"])
            saved = json.loads((root / "data" / "navlinks.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["items"][0]["tags"], ["topic:operators"])
            self.assertTrue((root / "reports" / "nav-topics.json").is_file())
            self.assertTrue((root / applied["snapshot"]).is_file())

    def test_missing_rules_falls_back_to_no_evidence(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            make_root(root, concepts=[concept("topic:claim-risk")],
                      cards=[{"navId": "n1", "title": "卡", "tags": []}])
            (root / "config" / "nav-topic-rules.json").unlink()
            rules = load_rules(root)
            self.assertEqual(rules["featureTerms"], {})
            _, report = plan_links(root, rules)
            self.assertEqual(report["added"], 0)
            self.assertEqual(report["noEvidence"], ["topic:claim-risk"])


if __name__ == "__main__":
    unittest.main()
