"""sync_catalog 编排单测：注入 fetch/post，零真实网络、零写真实仓库。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import sync_catalog  # noqa: E402


def make_root() -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="sync-catalog-"))
    (tmp / "config").mkdir()
    (tmp / "data").mkdir()
    (tmp / "config" / "catalog-sources.json").write_text(json.dumps({
        "schema": "catalog-sources/v1", "default": "flowcard",
        "sources": {"flowcard": {"adapter": "flowcard", "configFile": "api-nav.json"}},
    }, ensure_ascii=False), encoding="utf-8")
    (tmp / "config" / "api-nav.json").write_text(json.dumps({
        "schema": "api-nav/v1", "enabled": True,
        "endpoint": "https://api.test/list", "detailEndpoint": "https://api.test/detail",
        "id": "ID", "query": {"Province": "全国", "City": "全国"},
        "page": {"start": 1, "maxPages": 1, "perPage": 20, "timeoutMs": 1000},
        "maxItems": 0, "categoryByIsp": {"广电": "广电套餐"},
        "defaultCategory": "资费套餐", "cardDescMax": 60,
    }, ensure_ascii=False), encoding="utf-8")
    (tmp / "data" / "navlinks.json").write_text(json.dumps({
        "schema": "navlinks/v3", "items": [{
            "navId": "api-9000", "title": "已有卡", "summary": "19元100G",
            "url": "https://x.test/p?tk=user1&pro=9000",
            "tags": ["广电套餐", "广电"], "hasPage": False,
        }]
    }, ensure_ascii=False), encoding="utf-8")
    (tmp / "data" / "nav-details.json").write_text(json.dumps({
        "schema": "nav-details/v1", "pages": []
    }, ensure_ascii=False), encoding="utf-8")
    return tmp


def product(pid="9001"):
    return {
        "productID": pid, "isp": "广电", "taocan": "19元100G",
        "nowPrice": "19", "tyLiuliang": "100", "tonghua": "0",
        "name": "测试卡", "shareUrl": f"https://x.test/p?tk=user1&pro={pid}",
        "words": "不得落盘", "keywords": ["话术"],
    }


class TestSyncCatalog(unittest.TestCase):
    def test_dry_run_zero_write_and_injected_no_network(self):
        root = make_root()
        calls = {"get": 0, "post": 0}

        def http_fn(url, timeout_ms=15000):
            calls["get"] += 1
            return {"status": 200, "text": json.dumps(
                {"code": 0, "count": 1, "data": [product(pid="9000")]}, ensure_ascii=False)}

        def post_fn(url, body, timeout_ms=15000):
            calls["post"] += 1
            return {"code": 0, "data": {"pack": {"name": "测试卡", "noCitys": "北京,西藏"},
                                        "pud": {"productName": "测试卡"}}}

        report = sync_catalog.run_catalog_sync(
            root, http_fn=http_fn, post_fn=post_fn, network=False, dry_run=True,
        )
        self.assertEqual(report["stage"], "sync-catalog")
        self.assertTrue(report["ok"])
        self.assertTrue(report["dryRun"])
        self.assertFalse(report["wrote"])
        self.assertEqual(calls["get"], 1)
        self.assertEqual(calls["post"], 1)
        nav = json.loads((root / "data" / "navlinks.json").read_text(encoding="utf-8"))
        det = json.loads((root / "data" / "nav-details.json").read_text(encoding="utf-8"))
        self.assertEqual(len(nav["items"]), 1)  # dry-run 未新增
        self.assertEqual(det["pages"], [])      # dry-run 未写详情

    def test_apply_writes_both_and_is_idempotent(self):
        root = make_root()

        def http_fn(url, timeout_ms=15000):
            return {"status": 200, "text": json.dumps(
                {"code": 0, "count": 1, "data": [product(pid="9001")]}, ensure_ascii=False)}

        def post_fn(url, body, timeout_ms=15000):
            return {"code": 0, "data": {"pack": {"name": "测试卡", "noCitys": "北京,西藏"},
                                        "pud": {"productName": "测试卡"}}}

        first = sync_catalog.run_catalog_sync(
            root, http_fn=http_fn, post_fn=post_fn, network=False, dry_run=False,
        )
        self.assertTrue(first["ok"])
        self.assertTrue(first["wrote"])
        nav = json.loads((root / "data" / "navlinks.json").read_text(encoding="utf-8"))
        det = json.loads((root / "data" / "nav-details.json").read_text(encoding="utf-8"))
        self.assertEqual(len(nav["items"]), 2)  # 原有 1 + API 新增 1
        self.assertEqual(first["catalog"]["added"], 1)
        self.assertEqual(len(det["pages"]), 2)  # 两个 nav 都转录详情
        self.assertTrue(all("禁发地区：北京,西藏" in p["body"] for p in det["pages"]))
        self.assertNotIn("不得落盘", json.dumps(nav, ensure_ascii=False))
        # 第二次：nav 不重复新增，详情 bodyHash 命中不变
        second = sync_catalog.run_catalog_sync(
            root, http_fn=http_fn, post_fn=post_fn, network=False, dry_run=False,
        )
        self.assertEqual(second["catalog"]["added"], 0)
        self.assertEqual(second["details"]["unchanged"], 2)
        self.assertFalse(second["wrote"])

    def test_no_network_reports_not_ok_not_false_success(self):
        root = make_root()
        report = sync_catalog.run_catalog_sync(root, network=False, dry_run=True)
        self.assertFalse(report["ok"])
        self.assertFalse(report["wrote"])
        # api_nav 的 skipped 是去重统计字典，不能被误当跳过标记而报成功
        self.assertIsInstance(report["catalog"]["skipped"], dict)

    def test_failed_detail_does_not_block_catalog_but_marks_not_ok(self):
        root = make_root()

        def http_fn(url, timeout_ms=15000):
            return {"status": 200, "text": json.dumps(
                {"code": 0, "count": 1, "data": [product(pid="9001")]}, ensure_ascii=False)}

        def post_fn(url, body, timeout_ms=15000):
            return {"code": 0, "data": {}}  # 无 pack → 转录判失败

        report = sync_catalog.run_catalog_sync(
            root, http_fn=http_fn, post_fn=post_fn, network=False, dry_run=True,
        )
        self.assertFalse(report["ok"])
        self.assertEqual(report["catalog"]["added"], 1)  # 列表仍完成（dry-run 内存报告）
        self.assertEqual(report["details"]["failed"], 1)
        self.assertGreater(report["failed"], 0)


if __name__ == "__main__":
    unittest.main()
