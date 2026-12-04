"""vertical 品类注册表单测：配置驱动、未知品类显式报错、未配置安全降级。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import build_site  # noqa: E402
import vertical  # noqa: E402
import vertical.flowcard as flowcard  # noqa: E402


class StubResp:
    returncode = 0
    stdout = "ok"
    stderr = ""


def make_root(with_vertical=True) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="vertical-registry-"))
    (tmp / "data").mkdir()
    (tmp / "content").mkdir()
    (tmp / "config").mkdir()
    (tmp / "hugo.toml").write_text('baseURL = "/"\n', encoding="utf-8")
    (tmp / "config" / "vertical.json").write_text(json.dumps({
        "schema": "vertical/v1",
        "default": "flowcard" if with_vertical else "",
        "verticals": {"flowcard": {"adapter": "flowcard"}} if with_vertical else {},
    }, ensure_ascii=False), encoding="utf-8")
    (tmp / "config" / "lexicon.json").write_text(
        (ROOT / "config" / "lexicon.json").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp / "data" / "tree.json").write_text(json.dumps({
        "schema": "tree/v1", "version": 1,
        "root": {"id": "n0", "label": "", "topic": "", "children": []}, "nodes": [],
    }, ensure_ascii=False), encoding="utf-8")
    return tmp


class TestVerticalRegistry(unittest.TestCase):
    def test_list_and_default(self):
        root = make_root()
        self.assertEqual(vertical.list_verticals(root), ["flowcard"])
        self.assertEqual(vertical.default_vertical(root), "flowcard")

    def test_get_vertical_loads_adapter(self):
        root = make_root()
        obj = vertical.get_vertical("flowcard", root)
        self.assertIsInstance(obj, flowcard.FlowcardVertical)
        self.assertEqual(obj.name, "flowcard")

    def test_unknown_vertical_raises_explicitly(self):
        root = make_root()
        with self.assertRaises(vertical.UnknownVerticalError):
            vertical.get_vertical("not-registered", root)

    def test_illegal_adapter_rejected(self):
        root = make_root()
        doc = json.loads((root / "config" / "vertical.json").read_text(encoding="utf-8"))
        doc["verticals"]["x"] = {"adapter": "../../os"}
        (root / "config" / "vertical.json").write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(vertical.VerticalError):
            vertical.get_vertical("x", root)

    def test_no_vertical_degrades_to_articles_only(self):
        root = make_root(with_vertical=False)
        report = build_site.run_build(root, runner=lambda cmd, cwd: StubResp())
        self.assertTrue(report["ok"])
        self.assertEqual(report.get("vertical"), "")
        self.assertEqual(report.get("generatedNavPages"), 0)
        self.assertFalse((root / "data" / "regions-runtime.json").exists())

    def test_vertical_registered_renders_cards(self):
        root = make_root(with_vertical=True)
        report = build_site.run_build(root, runner=lambda cmd, cwd: StubResp())
        self.assertTrue(report["ok"])
        self.assertEqual(report.get("vertical"), "flowcard")
        self.assertTrue((root / "data" / "nav-cards-runtime.json").exists())
        self.assertTrue((root / "data" / "ledger-runtime.json").exists())


if __name__ == "__main__":
    unittest.main()
