#!/usr/bin/env python3
"""创作素材包守门测试：字段白名单、缺失标注、外链清洗、三类场景。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = ROOT / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from make_material_pack import build_material_packs  # noqa: E402
from tree.store import atomic_write_json  # noqa: E402


class TestMaterialPack(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "data" / "clean").mkdir(parents=True)
        (self.root / "config").mkdir(parents=True)
        facts = [
            {
                "navId": "n1", "title": "卡一", "operator": "移动", "monthlyFee": "39",
                "generalFlow": "155", "voiceMinutes": "100", "firstCharge": "100元",
                "contract": "12个月", "costPerformance": 3.97, "regionKind": "denylist",
                "denyCodes": ["540000"], "url": "https://example.com/apply?tk=abc",
            },
            {
                "navId": "n2", "title": "卡二", "operator": "广电", "monthlyFee": "29",
                "generalFlow": "192", "voiceMinutes": "", "firstCharge": "",
                "contract": "", "costPerformance": 6.62, "regionKind": "allowlist",
                "allowCodes": ["110000"], "url": "https://example.com/apply?promoCode=x",
            },
        ]
        catalog = {
            "schema": "clean-catalog/v1", "generatedAt": "2026-12-05T00:00:00Z",
            "ranked": ["n2", "n1"], "all": ["n2", "n1"],
            "byOperator": {"移动": ["n1"], "广电": ["n2"]},
            "byRegion": {"110000": {"name": "北京市", "available": ["n2"], "blocked": ["n1"]}},
            "specialRegions": {},
        }
        details = {
            "schema": "nav-details/v1",
            "pages": [
                {"navId": "n1", "title": "卡一", "body": "详情 https://apply.example/promo?tk=secret", "intro": ""},
                {"navId": "n2", "title": "卡二", "body": "仅发北京", "intro": ""},
            ],
            "_cleanMeta": {"generatedAt": "2026-12-05T00:00:00Z"},
        }
        atomic_write_json(self.root / "data" / "clean" / "key-facts.json",
                          {"schema": "key-facts/v1", "generatedAt": "2026-12-05T00:00:00Z", "items": facts})
        atomic_write_json(self.root / "data" / "clean" / "catalog.clean.json", catalog)
        atomic_write_json(self.root / "data" / "nav-details.json", details)

    def tearDown(self):
        self.tmp.cleanup()

    def test_schema_file_has_required_contract(self):
        doc = json.loads((ROOT / "schemas" / "material-pack.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(doc.get("$id"), "material-pack/v1")
        for key in ("single", "compare", "pitfall", "stats", "sourceVersion"):
            self.assertIn(key, doc.get("required") or [])

    def test_single_scene_fields_and_missing_marking(self):
        doc = build_material_packs(self.root)
        card = doc["single"]["n1"]["cards"][0]
        self.assertEqual(card["fields"]["月租"], "39元/月")
        self.assertEqual(card["fields"]["通用流量"], "155GB")
        self.assertEqual(card["fields"]["通话"], "100分钟")
        self.assertEqual(card["fields"]["地区口径"], "禁发地区")
        n2 = doc["single"]["n2"]["cards"][0]
        self.assertIn("材料未提供", n2["fields"].values())
        self.assertIn("通话", n2["missing"])

    def test_copy_text_has_no_links_or_promo_tokens(self):
        doc = build_material_packs(self.root)
        for scene in list(doc["single"].values()) + list(doc["compare"].values()) + list(doc["pitfall"].values()):
            text = scene["copyText"]
            self.assertNotIn("http://", text)
            self.assertNotIn("https://", text)
            self.assertNotIn("promoCode", text)
            self.assertNotIn("tk=", text)

    def test_compare_and_pitfall_scenes(self):
        doc = build_material_packs(self.root)
        overall = doc["compare"]["overall-top"]
        self.assertEqual([c["navId"] for c in overall["cards"]], ["n2", "n1"])
        self.assertEqual(overall["reviewType"], "review-compare")
        region = doc["compare"]["region-110000"]
        self.assertEqual([c["navId"] for c in region["cards"]], ["n2"])
        pitfall = doc["pitfall"]["pitfall-firstCharge"]
        self.assertEqual([c["navId"] for c in pitfall["cards"]], ["n1"])
        self.assertEqual(pitfall["reviewType"], "review-pitfall")
        self.assertTrue(any(e["navId"] == "n1" for e in pitfall["evidence"]))

    def test_stats_counts_and_schema(self):
        doc = build_material_packs(self.root)
        self.assertEqual(doc["schema"], "material-pack/v1")
        self.assertEqual(doc["stats"]["singleCount"], 2)
        self.assertEqual(doc["stats"]["cardCount"], 2)
        self.assertGreaterEqual(doc["stats"]["compareCount"], 1)
        self.assertGreaterEqual(doc["stats"]["pitfallCount"], 1)

    def test_copy_templates_are_zero_js(self):
        for rel in ("layouts/nav.html", "layouts/rank.html", "layouts/prompts.html"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("material-copy__text", text)
            self.assertNotIn("<script", text.lower())
            self.assertNotIn("onclick=", text.lower())
            self.assertNotIn("addeventlistener", text.lower())
        self.assertTrue((ROOT / "content" / "prompts" / "_index.md").exists())


if __name__ == "__main__":
    unittest.main()
