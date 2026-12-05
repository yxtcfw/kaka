"""列表页统一说明（排序规则 + 数据整理日期）契约测试。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import build_site  # noqa: E402


def make_root() -> Path:
    root = Path(tempfile.mkdtemp())
    (root / "config").mkdir()
    (root / "data").mkdir()
    (root / "config" / "collections.json").write_text(
        (REPO / "config" / "collections.json").read_text(encoding="utf-8"), encoding="utf-8")
    return root


class ListMetaTests(unittest.TestCase):
    def test_write_runtime_uses_config_and_fixed_date(self):
        root = make_root()
        report = {}
        doc = build_site._write_list_meta_runtime(root, report, today="2026-12-05")
        self.assertEqual(doc["schema"], "list-meta-runtime/v1")
        self.assertEqual(doc["generatedDate"], "2026-12-05")
        cfg = json.loads((root / "config" / "collections.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["sortRule"], cfg["listSortRule"])
        self.assertEqual(doc["dateLabel"], cfg["listSortDateLabel"])
        self.assertEqual([x["slug"] for x in doc["rankLinks"]],
                         [s["slug"] for s in cfg["collections"]])
        self.assertEqual(len(doc["rankLinks"]), 6)
        self.assertTrue(all(x["note"] and x["title"] for x in doc["rankLinks"]))
        self.assertEqual(report["listMetaRuntimeFile"], "data/list-meta-runtime.json")
        self.assertEqual(report["listMetaRankLinks"], 6)
        written = json.loads((root / "data" / "list-meta-runtime.json").read_text(encoding="utf-8"))
        self.assertEqual(written, doc)

    def test_no_stale_rank_slugs_in_config(self):
        cfg = json.loads((REPO / "config" / "collections.json").read_text(encoding="utf-8"))
        slugs = [s["slug"] for s in cfg["collections"]]
        self.assertIn("best-value", slugs)
        for stale in ("longest-contract", "widest-age"):
            self.assertNotIn(stale, slugs)

    def test_all_list_templates_render_shared_partial(self):
        partial = (REPO / "layouts" / "partials" / "list-meta.html").read_text(encoding="utf-8")
        self.assertIn('index .site.Data "list-meta-runtime"', partial)
        self.assertIn('$meta.sortRule', partial)
        self.assertIn('$meta.generatedDate', partial)
        for name in ("index.html", "list.html", "collections.html", "rank.html", "region.html"):
            with self.subTest(template=name):
                text = (REPO / "layouts" / name).read_text(encoding="utf-8")
                self.assertIn('partial "list-meta.html"', text)

    def test_home_rank_links_are_data_driven(self):
        index = (REPO / "layouts" / "index.html").read_text(encoding="utf-8")
        self.assertIn('$meta.rankLinks', index)
        for stale in ('/ranks/longest-contract/', '/ranks/widest-age/', '按月租升序'):
            self.assertNotIn(stale, index)
        base = (REPO / "layouts" / "baseof.html").read_text(encoding="utf-8")
        self.assertIn('"/ranks/best-value/"', base)
        self.assertNotIn('"/ranks/low-price/"', base)


if __name__ == "__main__":
    unittest.main()
