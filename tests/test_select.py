"""选题取材单测：top3 稳定排序、sequential 轮转游标、无命中、dry-run 零写盘。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

from articles.nav_selector import (DEFAULT_SELECTION, load_selection_config,  # noqa: E402
                             select_nav_ids)


def nav_doc(tags: dict[str, list[str]]) -> dict:
    return {"items": [{"navId": nid, "title": nid, "nodeTags": ts}
                      for nid, ts in tags.items()]}


class SelectTests(unittest.TestCase):
    def test_top3_stable_and_reproducible(self):
        doc = nav_doc({f"n{i}": ["topic:x"] for i in range(6)})
        cfg = dict(DEFAULT_SELECTION, mode="top3", count=3, seed="s1")
        a, _ = select_nav_ids("topic:x", doc, cfg)
        b, _ = select_nav_ids("topic:x", doc, cfg)
        self.assertEqual(a, b)
        self.assertEqual(len(a), 3)

    def test_top3_only_tags_matching_slug(self):
        doc = nav_doc({"a": ["topic:x"], "b": ["topic:y"], "c": ["topic:x", "topic:y"]})
        cfg = dict(DEFAULT_SELECTION, mode="top3", count=3, seed="s")
        got, meta = select_nav_ids("topic:x", doc, cfg)
        self.assertEqual(set(got), {"a", "c"})
        self.assertEqual(meta["candidateCount"], 2)

    def test_sequential_rotates_and_persists_pointer(self):
        doc = nav_doc({f"n{i}": ["topic:x"] for i in range(5)})
        cfg = dict(DEFAULT_SELECTION, mode="sequential", count=2,
                   statePath="reports/.selection-state.json")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            first, m1 = select_nav_ids("topic:x", doc, cfg, root=root)
            second, m2 = select_nav_ids("topic:x", doc, cfg, root=root)
            self.assertEqual(first, ["n0", "n1"])
            self.assertEqual(second, ["n2", "n3"])
            self.assertEqual(m2["pointer"], 2)
            state = json.loads((root / "reports" / ".selection-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["pointers"]["topic:x"], 4)

    def test_sequential_dry_run_no_write(self):
        doc = nav_doc({f"n{i}": ["topic:x"] for i in range(4)})
        cfg = dict(DEFAULT_SELECTION, mode="sequential", count=2,
                   statePath="reports/.selection-state.json")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            select_nav_ids("topic:x", doc, cfg, root=root, dry_run=True)
            self.assertFalse((root / "reports" / ".selection-state.json").exists())

    def test_no_match_returns_empty(self):
        doc = nav_doc({"a": ["topic:x"]})
        got, meta = select_nav_ids("topic:none", doc, dict(DEFAULT_SELECTION))
        self.assertEqual(got, [])
        self.assertEqual(meta["candidateCount"], 0)

    def test_load_config_from_file(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "config").mkdir()
            (root / "config" / "selection.json").write_text(
                json.dumps({"mode": "sequential", "count": 5}), encoding="utf-8")
            cfg = load_selection_config(root)
            self.assertEqual(cfg["mode"], "sequential")
            self.assertEqual(cfg["count"], 5)


if __name__ == "__main__":
    unittest.main()
