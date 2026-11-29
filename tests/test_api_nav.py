"""api_nav 注入式单测：零真实网络、零写真实仓库。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import api_nav  # noqa: E402


def _product(pid=5260, url="https://lingqu.haokalingqu.cn/pdetails?tk=abc&pro=xyz"):
    return {
        "productID": pid, "isp": "广电", "taocan": "29元192G高速流量",
        "nowPrice": "29", "tyLiuliang": "192", "tonghua": "0",
        "name": "广电飞花卡3.0", "shareUrl": url,
        "words": "营销话术不得落盘", "keywords": ["话术"],
    }


class TestApiNav(unittest.TestCase):
    def test_build_url_carries_id_and_paging(self):
        cfg = {"endpoint": "https://api.test/x", "id": "ID1",
               "query": {"Province": "全国"}, "page": {"perPage": 20}}
        url = api_nav.build_url(cfg, 2)
        self.assertIn("Id=ID1", url)
        self.assertIn("Province=", url)
        self.assertIn("page=2", url)
        self.assertIn("limit=20", url)

    def test_fetch_all_injected_no_network(self):
        calls = []

        def http_fn(url, timeout):
            calls.append(url)
            page = int(urllib_parse_qs(url).get("page", ["0"])[0])
            return {"status": 200, "text": json.dumps({
                "code": 0, "count": 2,
                "data": [_product(pid=page)] if page <= 2 else [],
            }, ensure_ascii=False)}

        cfg = {"endpoint": "https://api.test/x", "id": "ID",
               "page": {"start": 1, "maxPages": 3, "perPage": 20}, "maxItems": 0}
        result = api_nav.fetch_all(cfg, http_fn=http_fn, sleep_fn=lambda ms: None)
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["meta"]["count"], 2)
        self.assertEqual(result["meta"]["errors"], [])
        self.assertEqual(len(calls), 3)

    def test_fetch_all_zero_network_by_default(self):
        result = api_nav.fetch_all({"endpoint": "https://api.test/x"})
        self.assertEqual(result["items"], [])
        self.assertIn("未注入", result["meta"]["errors"][0])

    def test_fetch_all_records_errors_not_fabricate(self):
        def http_fn(url, timeout):
            return {"status": 500, "text": ""}

        cfg = {"endpoint": "https://api.test/x", "page": {"start": 1, "maxPages": 2}}
        result = api_nav.fetch_all(cfg, http_fn=http_fn, sleep_fn=lambda ms: None)
        self.assertEqual(result["items"], [])
        self.assertEqual(len(result["meta"]["errors"]), 2)

    def test_desc_excludes_marketing_words(self):
        desc = api_nav.desc_from_product(_product())
        self.assertIn("广电", desc)
        self.assertIn("192G", desc)
        self.assertNotIn("营销话术", desc)
        self.assertNotIn("话术", desc)

    def test_map_product_specs_and_rel(self):
        cfg = {"categoryByIsp": {"广电": "广电套餐"}, "rel": "sponsored nofollow noopener"}
        mapped = api_nav.map_product(_product(), cfg)
        self.assertEqual(mapped["category"], "广电套餐")
        self.assertEqual(mapped["navId"], "api-5260")
        self.assertNotIn("tonghua", mapped["specs"])  # 0 值不上屏
        self.assertEqual(mapped["specs"]["tyLiuliang"], "192")
        self.assertEqual(mapped["rel"], "sponsored nofollow noopener")
        self.assertIn("words", mapped["_marketing"])  # 内部字段，落盘前剔除

    def test_dedupe_keeps_pro_distinct_and_strips_marketing(self):
        items = [_product(pid=1, url="https://x.com/p?tk=same&pro=a"),
                 _product(pid=2, url="https://x.com/p?tk=same&pro=b"),
                 _product(pid=1, url="https://x.com/p?tk=same&pro=a")]
        result = api_nav.dedupe_products(items, {})
        self.assertEqual(len(result["items"]), 2)  # pro 不同不该被误并
        self.assertEqual(result["duplicates"], 1)
        for item in result["items"]:
            self.assertNotIn("_marketing", item)
            self.assertNotIn("words", item)

    def test_merge_nav_idempotent_and_preserves_manual(self):
        existing = [{"navId": "manual-1", "title": "人工稿", "url": "https://manual.test/x"}]
        fresh = [{"navId": "api-1", "productId": 1, "url": "https://x.com/p?tk=t&pro=a"},
                 {"navId": "api-2", "productId": 2, "url": "https://x.com/p?tk=t&pro=b"}]
        merged = api_nav.merge_nav(existing, fresh)
        self.assertEqual(len(merged["added"]), 2)
        self.assertEqual(len(merged["items"]), 3)
        again = api_nav.merge_nav(merged["items"], fresh)
        self.assertEqual(again["added"], [])

    def test_run_sync_dry_run_zero_write(self):
        def http_fn(url, timeout):
            return {"status": 200, "text": json.dumps({
                "code": 0, "count": 1, "data": [_product()],
            }, ensure_ascii=False)}

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "config").mkdir()
            (root / "data").mkdir()
            (root / "config" / "api-nav.json").write_text("{}", encoding="utf-8")
            (root / "data" / "navlinks.json").write_text(
                json.dumps({"schema": "navlinks/v1", "items": []}, ensure_ascii=False), encoding="utf-8")
            report = api_nav.run_sync(root, http_fn=http_fn, dry_run=True)
            self.assertTrue(report["dryRun"])
            self.assertFalse(report["wrote"])
            self.assertEqual(report["added"], 1)
            after = json.loads((root / "data" / "navlinks.json").read_text(encoding="utf-8"))
            self.assertEqual(after["items"], [])


def urllib_parse_qs(url):
    from urllib.parse import parse_qs, urlsplit
    return parse_qs(urlsplit(url).query)


if __name__ == "__main__":
    unittest.main()
