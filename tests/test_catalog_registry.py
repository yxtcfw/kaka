"""catalog 适配器注册表单测：配置驱动、未知源显式报错、零网络、零写真实仓。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import catalog  # noqa: E402
import catalog.flowcard as flowcard  # noqa: E402


def make_root(sources=None, default="flowcard") -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="catalog-registry-"))
    (tmp / "config").mkdir()
    (tmp / "config" / "catalog-sources.json").write_text(json.dumps({
        "schema": "catalog-sources/v1", "default": default,
        "sources": sources if sources is not None else {
            "flowcard": {"adapter": "flowcard", "configFile": "api-nav.json"},
        },
    }, ensure_ascii=False), encoding="utf-8")
    (tmp / "config" / "api-nav.json").write_text("{}", encoding="utf-8")
    (tmp / "config" / "lexicon.json").write_text(
        (ROOT / "config" / "lexicon.json").read_text(encoding="utf-8"), encoding="utf-8")
    return tmp


class TestCatalogRegistry(unittest.TestCase):
    def test_list_and_default_source(self):
        root = make_root()
        self.assertEqual(catalog.list_sources(root), ["flowcard"])
        self.assertEqual(catalog.default_source(root), "flowcard")

    def test_get_source_loads_adapter(self):
        root = make_root()
        source = catalog.get_source("flowcard", root)
        self.assertIsInstance(source, flowcard.FlowcardSource)
        self.assertEqual(source.name, "flowcard")

    def test_unknown_source_raises_explicitly(self):
        root = make_root()
        with self.assertRaises(catalog.UnknownSourceError):
            catalog.get_source("not-registered", root)

    def test_empty_default_is_none_not_guess(self):
        root = make_root(default="")
        self.assertIsNone(catalog.default_source(root))

    def test_illegal_adapter_name_rejected(self):
        root = make_root(sources={"x": {"adapter": "../../os"}})
        with self.assertRaises(catalog.CatalogError):
            catalog.get_source("x", root)

    def test_source_builds_list_url_without_network(self):
        root = make_root()
        source = catalog.get_source("flowcard", root)
        url = source.build_list_url({"endpoint": "https://api.test/x", "id": "ID",
                                     "page": {"perPage": 20}}, 2)
        self.assertIn("Id=ID", url)
        self.assertIn("page=2", url)

    def test_source_fetch_list_zero_network_by_default(self):
        root = make_root()
        source = catalog.get_source("flowcard", root)
        result = source.fetch_list({"endpoint": "https://api.test/x"})
        self.assertEqual(result["items"], [])
        self.assertIn("未注入", result["meta"]["errors"][0])

    def test_source_builds_detail_request_or_none(self):
        root = make_root()
        source = catalog.get_source("flowcard", root)
        cfg = {"detailEndpoint": "https://api.test/detail", "page": {}}
        req = source.build_detail_request(
            {"url": "https://x.test/p?tk=abc&pro=123"}, cfg)
        self.assertEqual(req[0], "https://api.test/detail")
        self.assertEqual(req[1], {"userid": "abc", "pudiD": "123"})
        self.assertIsNone(source.build_detail_request({"url": "https://x.test/p"}, cfg))

    def test_source_map_item_strips_marketing_on_dedupe(self):
        root = make_root()
        source = catalog.get_source("flowcard", root)
        raw = {"productID": "1", "isp": "示例", "nowPrice": "10", "name": "示例商品",
               "shareUrl": "https://x.test/p?tk=a&pro=1", "words": "营销话术"}
        mapped = source.map_item(raw, source.config)
        self.assertIn("_marketing", mapped)
        self.assertNotIn("营销话术", mapped["summary"])


if __name__ == "__main__":
    unittest.main()
