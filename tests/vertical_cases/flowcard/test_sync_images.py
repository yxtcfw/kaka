"""主图映射单测：只补已知 navId、默认零网络零写盘、绝不改 navlinks.json。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import sync_images  # noqa: E402


def product(pid, path, share_url=None):
    return {
        "productID": pid,
        "name": f"套餐{pid}",
        "shareUrl": share_url or f"https://x.test/p?tk=t&pro=p{pid}",
        "path": path,
    }


def make_root():
    root = Path(tempfile.mkdtemp())
    (root / "config").mkdir()
    (root / "data").mkdir()
    (root / "config" / "api-nav.json").write_text("{}", encoding="utf-8")
    (root / "data" / "navlinks.json").write_text(json.dumps({
        "schema": "navlinks/v3",
        "items": [
            {"navId": "api-1", "title": "套餐一", "summary": "29元",
             "url": "https://x.test/p1", "tags": ["广电套餐"]},
            {"navId": "api-2", "title": "套餐二", "summary": "19元",
             "url": "https://x.test/p2", "tags": ["联通套餐"]},
        ]}, ensure_ascii=False), encoding="utf-8")
    return root


def http_with_images(url, timeout_ms=15000):
    page = int(url.split("page=")[1].split("&")[0]) if "page=" in url else 1
    data = ([product(1, "https://img.test/a.jpg"),
             product(2, "https://img.test/b.png"),
             product(3, "https://img.test/c.jpg"),
             product(4, "not-a-url")]
            if page == 1 else [])
    return {"status": 200, "text": json.dumps(
        {"code": 0, "count": 4, "data": data}, ensure_ascii=False)}


class SyncImagesTests(unittest.TestCase):
    def test_map_only_known_nav_ids_and_real_images(self):
        out = sync_images.image_map_from_products(
            [product(1, "https://img.test/a.jpg"), product(3, "https://img.test/c.jpg"),
             product(2, "ftp://img.test/d.jpg")],
            {"api-1", "api-2"},
        )
        self.assertEqual(out["items"], [{"navId": "api-1", "image": "https://img.test/a.jpg"}])
        self.assertEqual(out["skipped"], {"unknownNav": 1, "noImage": 1, "invalid": 0})
        self.assertEqual(out["missing"], ["api-2"])

    def test_dry_run_zero_network_and_zero_write(self):
        root = make_root()
        before = (root / "data" / "navlinks.json").read_bytes()
        report = sync_images.run_sync_images(root)
        self.assertFalse(report["ok"])
        self.assertIn("未注入", report["errors"][0])
        self.assertFalse(report["wrote"])
        self.assertFalse((root / "data" / "nav-images.json").exists())
        self.assertEqual((root / "data" / "navlinks.json").read_bytes(), before)

    def test_apply_writes_b_class_only(self):
        root = make_root()
        nav_before = (root / "data" / "navlinks.json").read_bytes()
        report = sync_images.run_sync_images(
            root, http_fn=http_with_images, sleep_fn=lambda ms: None, dry_run=False)
        self.assertTrue(report["ok"])
        self.assertTrue(report["wrote"])
        self.assertEqual(report["file"], "data/nav-images.json")
        self.assertEqual(report["mapped"], 2)
        self.assertEqual(report["skipped"]["unknownNav"], 2)
        doc = json.loads((root / "data" / "nav-images.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], "nav-images/v1")
        self.assertEqual([i["navId"] for i in doc["items"]], ["api-1", "api-2"])
        self.assertEqual((root / "data" / "navlinks.json").read_bytes(), nav_before)


if __name__ == "__main__":
    unittest.main()
