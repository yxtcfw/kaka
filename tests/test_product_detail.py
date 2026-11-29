"""product_detail 注入式单测：零真实网络、零写真实仓库。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import product_detail as pd  # noqa: E402


def _response():
    return {
        "code": 0, "message": "操作失败，请重新尝试",  # 实测误导性 message
        "data": {
            "priceUnit": "月",
            "pack": {
                "name": "29元192G",
                "packageDetail": "<p>原套餐29元包192G，超出资费：5元/G。</p>",
                "ages": "18-65", "contractPeriod": "12个月", "noCitys": "新疆/西藏",
                "actMeth": "激活后使用", "expressMeth": "包邮", "rechargeLink": "首充50",
            },
            "pud": {"productName": "广电飞花卡", "taocan": "29元192G高速流量",
                    "tyLiuliang": "192", "tonghua": "0", "nowPrice": "29"},
        },
    }


class TestProductDetail(unittest.TestCase):
    def test_parse_promo_params(self):
        tk, pro = pd.parse_promo_params("https://x.com/p?tk=推广位&pro=商品&utm=x")
        self.assertEqual((tk, pro), ("推广位", "商品"))

    def test_html_to_text_preserves_all_words(self):
        text = pd.html_to_text("<p>原套餐29元&nbsp;包192G<br>超出资费5元/G</p>")
        self.assertIn("原套餐29元 包192G", text)
        self.assertIn("超出资费5元/G", text)
        self.assertNotIn("<p>", text)

    def test_build_detail_text_objective_fields(self):
        body = pd.build_detail_text(_response())
        for label in ("套餐名称", "套餐资费", "首充要求", "年龄要求", "合约期限",
                      "禁发地区", "通用流量", "月租费用"):
            self.assertIn(f"{label}：", body)
        self.assertIn("29元/月", body)
        self.assertNotIn("操作失败", body)  # message 不入正文

    def test_objective_intro_separates_excluded_regions(self):
        body = pd.build_detail_text(_response())
        segments = pd.objective_intro("广电飞花卡", body)
        titles = [s["title"] for s in segments]
        self.assertIn("禁发地区", titles)
        self.assertIn("谁能办理", titles)
        area_seg = next(s for s in segments if s["title"] == "禁发地区")
        self.assertIn("不办理", area_seg["text"])  # 语义不反转

    def test_run_sync_zero_network_by_default(self):
        with tempfile.TemporaryDirectory() as td:
            report = pd.run_sync(td)
            self.assertTrue(report["skipped"])
            self.assertIn("未注入", report["reason"])

    def test_run_sync_dry_run_zero_write_and_code_zero_accept(self):
        def post_fn(url, body, timeout):
            self.assertEqual(body, {"userid": "tk1", "pudiD": "pro1"})
            return _response()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "config").mkdir()
            (root / "data").mkdir()
            (root / "config" / "api-nav.json").write_text(
                json.dumps({"detailEndpoint": "https://api.test/detail"}), encoding="utf-8")
            (root / "data" / "navlinks.json").write_text(json.dumps({
                "items": [{"navId": "api-1", "productId": 1,
                           "title": "广电飞花卡",
                           "promoUrl": "https://x.com/p?tk=tk1&pro=pro1"}],
            }, ensure_ascii=False), encoding="utf-8")
            details = {"schema": "nav-details/v1", "pages": []}
            (root / "data" / "nav-details.json").write_text(
                json.dumps(details, ensure_ascii=False), encoding="utf-8")
            report = pd.run_sync(root, post_fn=post_fn, dry_run=True)
            self.assertEqual(report["created"], 1)
            self.assertEqual(report["failed"], 0)
            self.assertFalse(report["wrote"])
            after = json.loads((root / "data" / "nav-details.json").read_text(encoding="utf-8"))
            self.assertEqual(after["pages"], [])

    def test_run_sync_writes_fact_layer_on_apply(self):
        def post_fn(url, body, timeout):
            return _response()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "config").mkdir()
            (root / "data").mkdir()
            (root / "config" / "api-nav.json").write_text(
                json.dumps({"detailEndpoint": "https://api.test/detail"}), encoding="utf-8")
            (root / "data" / "navlinks.json").write_text(json.dumps({
                "items": [{"navId": "api-1", "productId": 1, "title": "广电飞花卡",
                           "promoUrl": "https://x.com/p?tk=tk1&pro=pro1"}],
            }, ensure_ascii=False), encoding="utf-8")
            (root / "data" / "nav-details.json").write_text(
                json.dumps({"schema": "nav-details/v1", "pages": []}, ensure_ascii=False),
                encoding="utf-8")
            report = pd.run_sync(root, post_fn=post_fn, dry_run=False)
            self.assertTrue(report["wrote"])
            doc = json.loads((root / "data" / "nav-details.json").read_text(encoding="utf-8"))
            self.assertEqual(len(doc["pages"]), 1)
            self.assertIn("月租费用：29元/月", doc["pages"][0]["body"])
            self.assertEqual(doc["pages"][0]["source"], "official-api-transcript")


if __name__ == "__main__":
    unittest.main()
