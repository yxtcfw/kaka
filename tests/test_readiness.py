"""门禁就绪报告单测：阈值差/归属正确、ready 语义、默认零写盘。"""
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

import readiness  # noqa: E402


def write_json(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class ReadinessTests(unittest.TestCase):
    def test_gates_report_current_threshold_gap_and_owner(self):
        root = Path(tempfile.mkdtemp())
        terms = [f"示例商品{i}" for i in range(5)]
        write_json(root / "data" / "signals.json", {
            "schema": "signals/v1",
            "items": [{"term": term, "source": "baidu"} for term in terms],
        })
        write_json(root / "config" / "signals-tree.json", {
            "schema": "rules/signals-tree/v1",
            "signals": {"signalsMin": 10, "signalsSourcesMin": 2, "signalsNewRateMax": 0.1},
            "growThreshold": {"minUncoveredTerms": 2, "minUnmappedTerms": 2,
                              "requireSignalsPassed": True},
        })
        write_json(root / "data" / "tree.json", {
            "schema": "tree/v1", "version": 0,
            "root": {"id": "n0", "label": "根", "topic": "根", "children": []}, "nodes": [],
        })
        report = readiness.compute_report(root, now_fn=lambda: "2026-11-29T00:00:00Z")
        gates = {gate["id"]: gate for gate in report["gates"]}

        self.assertEqual((gates["signals-count"]["current"], gates["signals-count"]["threshold"]), (5, 10))
        self.assertEqual(gates["signals-count"]["gap"], 5)
        self.assertEqual(gates["signals-count"]["owner"], "script")
        self.assertEqual((gates["signals-sources"]["current"], gates["signals-sources"]["gap"]), (1, 1))
        self.assertEqual(gates["signals-sources"]["owner"], "human")
        self.assertEqual(gates["signals-newRate"]["op"], "<")
        self.assertEqual(gates["signals-newRate"]["gap"], 0.9)
        self.assertEqual(gates["signals-newRate"]["owner"], "human")
        self.assertTrue(gates["uncovered-terms"]["passed"])
        self.assertTrue(gates["unmapped-terms"]["passed"])
        self.assertEqual(report["overall"]["blockedBy"],
                         ["signals-count", "signals-sources", "signals-newRate"])
        self.assertTrue(report["outputs"]["treeEmpty"])

    def test_ready_when_all_gates_pass(self):
        root = Path(tempfile.mkdtemp())
        terms = [f"示例商品{i}" for i in range(10)]
        write_json(root / "data" / "signals.json", {
            "schema": "signals/v1",
            "items": [{"term": term, "source": "baidu" if i < 5 else "sogou"}
                      for i, term in enumerate(terms)],
        })
        write_json(root / "config" / "signals-tree.json", {
            "schema": "rules/signals-tree/v1",
            "signals": {"signalsMin": 10, "signalsSourcesMin": 2, "signalsNewRateMax": 0.1},
            "growThreshold": {"minUncoveredTerms": 0, "minUnmappedTerms": 0,
                              "requireSignalsPassed": True},
            "mapping": {"示例商品": "n1"},
        })
        write_json(root / "data" / "tree.json", {
            "schema": "tree/v1", "version": 1,
            "root": {"id": "n0", "label": "根", "topic": "根", "children": ["n1"]},
            "nodes": [{"id": "n1", "label": "价格", "parent": "n0", "children": [],
                       "keywords": terms}],
        })
        write_json(root / "reports" / ".tree-state.json", {"signatures": terms})
        report = readiness.compute_report(root)
        self.assertTrue(report["overall"]["ready"])
        self.assertEqual(report["overall"]["blockedBy"], [])
        self.assertTrue(all(gate["passed"] for gate in report["gates"]))

    def test_write_only_on_explicit_flag_and_zero_other_write(self):
        root = Path(tempfile.mkdtemp())
        write_json(root / "data" / "signals.json", {"schema": "signals/v1", "items": []})
        report = readiness.compute_report(root)
        before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}

        self.assertIsNone(readiness.write_report(root, report, write=False))
        self.assertFalse((root / "reports").exists())
        self.assertEqual(before, {p.relative_to(root): p.read_bytes()
                                  for p in root.rglob("*") if p.is_file()})

        rel = readiness.write_report(root, report, write=True)
        self.assertEqual(rel, "reports/readiness.json")
        written = json.loads((root / rel).read_text(encoding="utf-8"))
        self.assertEqual(written["schema"], "readiness/v1")
        after = {p.relative_to(root): p.read_bytes()
                 for p in root.rglob("*") if p.is_file() and p.relative_to(root) != Path(rel)}
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
