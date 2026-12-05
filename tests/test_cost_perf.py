"""性价比计算与全站排序单测：零网络、零写真实仓库。

验证：G/元 计算口径、缺值不伪造、降序+缺值末尾稳定排序、
collection_rules 通用增强（点号路径/数值比较）与六榜单配置契约。
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import cost_perf  # noqa: E402
import collection_rules  # noqa: E402


def card(nav_id: str, fee, flow, **extra) -> dict:
    spec = {}
    if fee is not None:
        spec["monthlyFee"] = fee
    if flow is not None:
        spec["generalFlow"] = flow
    spec.update(extra)
    return {"navId": nav_id, "title": nav_id, "spec": spec}


class CostPerformanceTests(unittest.TestCase):
    def test_basic_ratio(self):
        self.assertEqual(cost_perf.cost_performance(card("a", "29", "192")), 6.62)
        self.assertEqual(cost_perf.cost_performance(card("b", 19, 200)), 10.53)

    def test_missing_or_nonpositive_returns_none(self):
        self.assertIsNone(cost_perf.cost_performance(card("a", None, "192")))
        self.assertIsNone(cost_perf.cost_performance(card("b", "29", None)))
        self.assertIsNone(cost_perf.cost_performance(card("c", "0", "192")))
        self.assertIsNone(cost_perf.cost_performance(card("d", "29", "0")))
        self.assertIsNone(cost_perf.cost_performance({"navId": "e"}))
        self.assertIsNone(cost_perf.cost_performance(None))

    def test_transcribed_text_tolerated(self):
        self.assertEqual(cost_perf.cost_performance(card("a", "29元", "192G")), 6.62)

    def test_enrich_writes_only_when_value_exists(self):
        hit = card("a", "29", "192")
        cost_perf.enrich_card(hit)
        self.assertEqual(hit["spec"]["costPerformance"], 6.62)
        miss = card("b", None, "192")
        cost_perf.enrich_card(miss)
        self.assertNotIn("costPerformance", miss["spec"])

    def test_rank_desc_missing_last_stable(self):
        items = [
            card("a", "29", "192"),   # 6.62
            card("b", "19", "200"),   # 10.53
            card("c", None, "192"),   # missing
            card("d", "19", "200"),   # 10.53 tie -> navId d after b
        ]
        for c in items:
            cost_perf.enrich_card(c)
        ranked = cost_perf.rank_cards(items)
        self.assertEqual([c["navId"] for c in ranked], ["b", "d", "a", "c"])

    def test_rank_does_not_mutate_input(self):
        items = [card("a", "29", "192"), card("b", "19", "200")]
        original = [c["navId"] for c in items]
        cost_perf.rank_cards(items)
        self.assertEqual([c["navId"] for c in items], original)


class CollectionRulesEnhancementTests(unittest.TestCase):
    def test_dotted_field_path(self):
        c = {"spec": {"costPerformance": 6.62}}
        self.assertEqual(collection_rules._values(c, "field", "spec.costPerformance"), ["6.62"])
        self.assertEqual(collection_rules._values(c, "field", "spec.missing"), [])

    def test_numeric_compare_ops(self):
        self.assertTrue(collection_rules._match_any(["29"], {"op": "lte", "value": "29"}))
        self.assertTrue(collection_rules._match_any(["300"], {"op": "gte", "value": "300"}))
        self.assertFalse(collection_rules._match_any(["5地"], {"op": "lte", "value": "5"}))
        self.assertTrue(collection_rules._match_any(["无"], {"op": "equals", "value": "无"}))

    def test_extract_value_from_dotted_path(self):
        c = card("a", "29", "192")
        c["spec"]["costPerformance"] = 6.62
        spec = {"value": {"source": "field", "field": "spec.costPerformance",
                          "pattern": "^(\\d+(?:\\.\\d+)?)$", "group": 1, "cast": "float"}}
        self.assertEqual(collection_rules.extract_value(c, spec), 6.62)


class CollectionsConfigTests(unittest.TestCase):
    def setUp(self):
        self.specs = collection_rules.load_specs(REPO)
        self.items = []
        doc = json.loads((REPO / "data" / "nav-cards-runtime.json").read_text(encoding="utf-8"))
        for c in doc.get("items") or []:
            cost_perf.enrich_card(c)
            self.items.append(c)
        self.items = cost_perf.rank_cards(self.items)

    def test_six_specs_and_value_is_cost_performance(self):
        self.assertEqual(len(self.specs), 6)
        for spec in self.specs:
            self.assertEqual(spec["value"]["field"], "spec.costPerformance")
            self.assertEqual(spec["sort"]["direction"], "desc")
            self.assertEqual(spec["sort"]["missing"], "skip")

    def test_all_views_nonempty_and_descending(self):
        views = collection_rules.build_views(REPO, self.items, self.specs)
        for spec in self.specs:
            key = spec["viewKey"]
            got = views.get(key) or []
            self.assertGreater(len(got), 0, f"{key} 不应为空")
            vals = [collection_rules.extract_value(c, spec) for c in got]
            self.assertEqual(vals, sorted(vals, reverse=True), f"{key} 应降序")

    def test_best_value_top_is_highest_ratio(self):
        views = collection_rules.build_views(REPO, self.items, self.specs)
        top = views["bestValue"][0]
        values = [collection_rules.extract_value(c, self.specs[0]) for c in self.items]
        expected = max(v for v in values if v is not None)
        self.assertEqual(collection_rules.extract_value(top, self.specs[0]), expected)


if __name__ == "__main__":
    unittest.main()
