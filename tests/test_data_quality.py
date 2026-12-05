"""数据质量层单测：关键信息抽取、品类过滤、分类排序与审计留痕。"""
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

import data_quality  # noqa: E402
import regions  # noqa: E402


def write_json(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")


class ExtractTests(unittest.TestCase):
    def setUp(self):
        self.cfg = data_quality.load_json(REPO / "config" / "data-quality.json", {})
        self.rcfg = regions.load_region_config(REPO)
        self.lex = regions.load_lexicon(REPO)

    def test_extracts_key_facts_from_detail_body(self):
        nav = {"navId": "u-1", "title": "测试卡【29元192G+100分钟】",
               "url": "https://example.com/p?tk=a&goods_id=1"}
        detail = {"navId": "u-1", "title": nav["title"], "body": (
            "月租：29\n通用流量：192\n定向流量：0\n通话：100\n"
            "年龄要求：18-60周岁\n合约期限：12个月\n首充要求：快递处充值100元\n"
            "配送方式：菜鸟\n激活方式：快递激活\n发货地区：北京 上海\n")}
        facts = data_quality.extract_key_facts(nav, detail, self.cfg, self.rcfg, self.lex, "")
        self.assertEqual(facts["monthlyFee"], "29")
        self.assertEqual(facts["generalFlow"], "192")
        self.assertEqual(facts["voiceMinutes"], "100")
        self.assertEqual(facts["ageRange"], "18-60周岁")
        self.assertEqual(facts["contract"], "12个月")
        self.assertEqual(facts["regionKind"], "allowlist")
        self.assertEqual(facts["allowCodes"], ["110000", "310000"])
        self.assertEqual(facts["costPerformance"], round(192 / 29, 2))
        self.assertNotIn("tk=a", facts["urlKey"])

    def test_missing_operator_is_warning_not_fabricated(self):
        nav = {"navId": "u-2", "title": "星恒卡【29元200G】", "url": "https://example.com/2"}
        facts = data_quality.extract_key_facts(nav, {}, self.cfg, self.rcfg, self.lex, "")
        self.assertEqual(facts["operator"], "")
        self.assertFalse(facts["hasDetail"])


class BundleTests(unittest.TestCase):
    def test_bundle_filters_category_sorts_and_exposes_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = data_quality.load_json(REPO / "config" / "data-quality.json", {})
            rcfg = data_quality.load_json(REPO / "config" / "regions.json", {})
            lex = data_quality.load_json(REPO / "config" / "lexicon.json", {})
            write_json(root / "config" / "data-quality.json", cfg)
            write_json(root / "config" / "regions.json", rcfg)
            write_json(root / "config" / "lexicon.json", lex)
            nav_items = [
                {"navId": "a", "title": "A卡【10元100G】", "url": "https://x.test/a", "tags": [], "spec": {}},
                {"navId": "b", "title": "B卡【20元100G】", "url": "https://x.test/b", "tags": [], "spec": {}},
                {"navId": "c", "title": "通天猴三网充电宝显示屏随身wifi", "url": "https://x.test/c", "tags": [], "spec": {}},
            ]
            write_json(root / "data" / "navlinks.json",
                       {"schema": "navlinks/v5", "items": nav_items})
            write_json(root / "data" / "nav-details.json",
                       {"schema": "nav-details/v1", "pages": [
                           {"navId": "a", "title": "A卡", "body": "月租：10\n通用流量：100"},
                           {"navId": "b", "title": "B卡", "body": "月租：20\n通用流量：100"},
                           {"navId": "c", "title": "随身wifi", "body": "充电宝"},
                       ]})
            write_json(root / "data" / "nav-images.json", {"schema": "images/v1", "items": []})

            result = data_quality.build_clean_bundle(root)
            report = result["report"]
            self.assertEqual(report["counts"]["rawItems"], 3)
            self.assertEqual(report["counts"]["accepted"], 2)
            self.assertEqual(report["counts"]["rejected"], 1)
            rejects = json.loads((root / "data" / "clean" / "rejects.json").read_text(encoding="utf-8"))
            self.assertEqual(rejects["items"][0]["reason"], "non-flowcard-category")
            catalog = json.loads((root / "data" / "clean" / "catalog.clean.json").read_text(encoding="utf-8"))
            self.assertEqual(catalog["ranked"], ["a", "b"])
            self.assertTrue((root / "data" / "clean" / "quality-report.json").exists())


if __name__ == "__main__":
    unittest.main()
