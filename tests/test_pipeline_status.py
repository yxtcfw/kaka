"""pipeline_status 单测：真实 outcome 汇总、报告摘要、零伪造、dry-run 零写盘。

全部零网络：报告用临时目录注入，CI 环境变量不参与断言（只验证存在时透传）。
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import pipeline_status  # noqa: E402


def make_root(reports: dict | None = None) -> Path:
    root = Path(tempfile.mkdtemp())
    (root / "data").mkdir()
    (root / "reports").mkdir()
    for name, doc in (reports or {}).items():
        (root / "reports" / f"{name}.json").write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return root


class ParseStageArgsTests(unittest.TestCase):
    def test_parses_outcome_and_soft_flag(self):
        parsed = pipeline_status.parse_stage_args(
            ["collect=success", "sync=failure:soft", "images=skipped"])
        self.assertEqual(parsed["collect"], {"outcome": "success", "ok": True,
                                            "skipped": False, "soft": False})
        self.assertEqual(parsed["sync"], {"outcome": "failure", "ok": False,
                                          "skipped": False, "soft": True})
        self.assertTrue(parsed["images"]["skipped"])

    def test_rejects_unknown_stage_and_outcome(self):
        with self.assertRaises(SystemExit):
            pipeline_status.parse_stage_args(["nope=success"])
        with self.assertRaises(SystemExit):
            pipeline_status.parse_stage_args(["collect=maybe"])
        with self.assertRaises(SystemExit):
            pipeline_status.parse_stage_args(["collect"])


class BuildStatusTests(unittest.TestCase):
    def test_stage_order_is_fixed_and_build_always_pending(self):
        root = make_root()
        status = pipeline_status.build_status(
            root, pipeline_status.parse_stage_args(["collect=success"]),
            provider="openrouter", network=True)
        self.assertEqual([s["stage"] for s in status["stages"]],
                         pipeline_status.STAGES)
        build = status["stages"][-1]
        self.assertEqual(build["stage"], "build")
        self.assertTrue(build["skipped"], "状态生成于构建前，不得把 build 写成已完成")
        self.assertIn("下一轮", build["reason"])

    def test_missing_outcome_is_skipped_not_assumed_ok(self):
        root = make_root()
        status = pipeline_status.build_status(root, {}, provider="", network=False)
        for entry in status["stages"][:-1]:
            self.assertTrue(entry["skipped"], f"{entry['stage']} 未传 outcome 必须标 skipped")
            self.assertIn("未传入", entry["reason"])

    def test_soft_failure_keeps_run_ok_but_leaves_trace(self):
        root = make_root()
        status = pipeline_status.build_status(
            root, pipeline_status.parse_stage_args(
                ["sync=failure:soft", "images=failure:soft", "collect=success"]),
            provider="openrouter", network=True)
        self.assertTrue(status["ok"], "continue-on-error 的降级步不让整轮判失败")
        sync = next(s for s in status["stages"] if s["stage"] == "sync")
        self.assertFalse(sync["ok"])
        self.assertIn("continue-on-error", sync["reason"])

    def test_hard_failure_marks_run_failed(self):
        root = make_root()
        status = pipeline_status.build_status(
            root, pipeline_status.parse_stage_args(["metrics=failure"]),
            provider="openrouter", network=True)
        self.assertFalse(status["ok"])
        self.assertFalse(next(s for s in status["stages"]
                              if s["stage"] == "metrics")["ok"])

    def test_report_summary_and_counts_come_from_report(self):
        root = make_root({"write-articles": {
            "generated": [{"id": "a"}, {"id": "b"}], "modelCalls": 2,
            "articleCount": 7, "qualityRejects": [], "skippedNoMaterial": []}})
        status = pipeline_status.build_status(
            root, pipeline_status.parse_stage_args(["articles=success"]),
            provider="openrouter", network=True)
        entry = next(s for s in status["stages"] if s["stage"] == "articles")
        self.assertEqual(entry["counts"], {"generated": 2, "modelCalls": 2,
                                           "articleCount": 7})
        self.assertIn("generated=2", entry["reason"])

    def test_no_report_stage_states_what_it_wrote(self):
        root = make_root()
        status = pipeline_status.build_status(
            root, pipeline_status.parse_stage_args(["collect=success"]),
            provider="openrouter", network=True)
        entry = next(s for s in status["stages"] if s["stage"] == "collect")
        self.assertIn("signals.json", entry["reason"])
        self.assertNotIn("counts", entry)

    def test_topics_report_counts_added_and_no_evidence(self):
        root = make_root({"nav-topics": {
            "added": ["topic:pricing"], "noEvidence": ["claim-risk"]}})
        status = pipeline_status.build_status(
            root, pipeline_status.parse_stage_args(["topics=success"]),
            provider="openrouter", network=True)
        entry = next(s for s in status["stages"] if s["stage"] == "topics")
        self.assertEqual(entry["counts"], {"added": 1, "noEvidence": 1})
        self.assertIn("零证据", entry["reason"])


class CliTests(unittest.TestCase):
    def _run(self, argv):
        """main() 会把状态 JSON 打到 stdout；测试里吞掉，避免污染 unittest 输出。"""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = pipeline_status.main(argv)
        return code, buf.getvalue()

    def test_dry_run_writes_nothing(self):
        root = make_root()
        before = {str(p.relative_to(root)): p.read_bytes()
                  for p in root.rglob("*") if p.is_file()}
        code, out = self._run(["--root", str(root), "--stage", "collect=success"])
        self.assertEqual(code, 0)
        after = {str(p.relative_to(root)): p.read_bytes()
                 for p in root.rglob("*") if p.is_file()}
        self.assertEqual(before, after, "dry-run 必须零写盘")
        self.assertFalse((root / "data" / "status.json").exists())
        self.assertIn('"dryRun": true', out)

    def test_apply_writes_status_json(self):
        root = make_root()
        code, _ = self._run(["--root", str(root), "--apply", "--network",
                             "--stage", "collect=success"])
        self.assertEqual(code, 0)
        doc = json.loads((root / "data" / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], "status/v1")
        self.assertEqual(doc["stage"], "content-pipeline")
        self.assertFalse(doc["dryRun"])
        self.assertTrue(doc["network"])
        self.assertEqual([s["stage"] for s in doc["stages"]], pipeline_status.STAGES)


if __name__ == "__main__":
    unittest.main()
