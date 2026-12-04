"""FAQ 采集器单测：解析、HTML 清洗、合并幂等、人工段保留、注入 I/O 零网络。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from catalog import faq


def fake_raw() -> dict:
    return {"data": {"totalCount": 3, "list": [
        {"id": 1, "typeId": 18, "title": "产品是否正规？",
         "content": "<p>运营商统一审核发货。</p>"},
        {"id": 2, "typeId": 1, "title": "怎么激活",
         "content": "<p>一、上门激活</p><p>&nbsp; &nbsp;90%的情况由快递员激活。</p>"},
        {"id": 1, "typeId": 18, "title": "重复条目", "content": "<p>应去重</p>"},
        {"id": 3, "typeId": 99, "title": "未知分类", "content": "<p>归其他组</p>"},
    ]}}


class CleanAnswerTests(unittest.TestCase):
    def test_strips_tags_and_nbsp(self):
        text = faq.clean_answer("<p>第一行</p><p>&nbsp; &nbsp; 第二行</p><br>第三行")
        self.assertEqual(text, "第一行\n第二行\n第三行")

    def test_empty(self):
        self.assertEqual(faq.clean_answer(None), "")
        self.assertEqual(faq.clean_answer("<p> </p>"), "")


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.cfg = faq.load_config(Path(__file__).resolve().parent.parent)

    def test_build_url_has_display_position(self):
        url = faq.build_list_url(self.cfg)
        self.assertIn("displayPosition=2", url)
        self.assertIn("/sysQuestion/list", url)

    def test_parse_dedup_and_group(self):
        items = faq.parse_list(fake_raw(), self.cfg)
        self.assertEqual(len(items), 3)
        self.assertIn("haoka87-1", [i["id"] for i in items])
        groups = {i["group"] for i in items}
        self.assertIn("通用办理", groups)
        self.assertIn("其他", groups)

    def test_parse_bad_payload(self):
        self.assertEqual(faq.parse_list({}, self.cfg), [])
        self.assertEqual(faq.parse_list({"data": {}}, self.cfg), [])
        self.assertEqual(faq.parse_list(None, self.cfg), [])


class MergeTests(unittest.TestCase):
    def setUp(self):
        self.cfg = faq.load_config(Path(__file__).resolve().parent.parent)
        self.items = faq.parse_list(fake_raw(), self.cfg)

    def test_manual_segment_preserved(self):
        doc = faq.empty_doc(self.cfg)
        doc["segments"][1]["groups"] = [
            {"id": "manual-1", "label": "领卡前",
             "items": [{"id": "m-1", "question": "人工条", "answer": "保留", "group": "领卡前"}]}
        ]
        merged = faq.merge_faqs(doc, self.items, self.cfg)
        manual = next(s for s in merged["segments"] if s["id"] == "manual")
        self.assertEqual(manual["groups"][0]["items"][0]["question"], "人工条")
        self.assertEqual(merged["summary"]["manualCount"], 1)

    def test_idempotent(self):
        first = faq.merge_faqs(None, self.items, self.cfg)
        second = faq.merge_faqs(first, self.items, self.cfg)
        self.assertEqual(json.dumps(first, ensure_ascii=False, sort_keys=True),
                         json.dumps(second, ensure_ascii=False, sort_keys=True))

    def test_summary_counts(self):
        merged = faq.merge_faqs(None, self.items, self.cfg)
        self.assertEqual(merged["summary"]["officialCount"], 3)
        self.assertEqual(merged["summary"]["total"], 3)


class SyncTests(unittest.TestCase):
    def test_injected_http_no_network_and_write(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calls = []
            def http_fn(url, timeout_ms=15000):
                calls.append(url)
                return fake_raw()
            report = faq.run_faq_sync(root, http_fn=http_fn, dry_run=False)
            self.assertTrue(report["ok"])
            self.assertEqual(report["fetched"], 3)
            self.assertTrue(report["wrote"])
            self.assertEqual(len(calls), 1)
            doc = json.loads((root / faq.DATA_REL).read_text(encoding="utf-8"))
            self.assertEqual(doc["summary"]["total"], 3)

    def test_dry_run_never_writes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            def http_fn(url, timeout_ms=15000):
                return fake_raw()
            report = faq.run_faq_sync(root, http_fn=http_fn, dry_run=True)
            self.assertFalse(report["wrote"])
            self.assertFalse((root / faq.DATA_REL).exists())

    def test_default_no_network_no_http(self):
        with tempfile.TemporaryDirectory() as td:
            report = faq.run_faq_sync(Path(td), dry_run=True)
            self.assertEqual(report["fetched"], 0)
            self.assertFalse(report["ok"])
            self.assertFalse(report["network"])


if __name__ == "__main__":
    unittest.main()
