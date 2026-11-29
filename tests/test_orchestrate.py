"""全链编排单测（N3）：默认 dry-run 零写盘、阶段顺序、失败留痕、状态落盘。"""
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

import orchestrate  # noqa: E402


class PipelineTests(unittest.TestCase):
    def test_default_dry_run_zero_write_and_stage_order(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            before = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            status = orchestrate.run_pipeline(root)
            after = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
        self.assertEqual(status["schema"], "status/v1")
        self.assertTrue(status["dryRun"])
        self.assertEqual([s["stage"] for s in status["stages"]], list(orchestrate.DEFAULT_STAGES))
        self.assertEqual(before, after)
        self.assertTrue(status["ok"])

    def test_failed_stage_marks_status_failed_but_keeps_running(self):
        calls = []

        def bad(root, ctx):
            calls.append("bad")
            return {"stage": "collect", "ok": False, "reason": "provider-error"}

        def good(root, ctx):
            calls.append("good")
            return {"stage": "build", "ok": True}

        status = orchestrate.run_pipeline(
            ".", stages=["collect", "build"], runners={"collect": bad, "build": good},
        )
        self.assertEqual(calls, ["bad", "good"])
        self.assertFalse(status["ok"])
        stages = {s["stage"]: s for s in status["stages"]}
        self.assertFalse(stages["collect"]["ok"])
        self.assertTrue(stages["build"]["ok"])
        self.assertIn("provider-error", stages["collect"]["reason"])

    def test_exception_is_captured_as_failed_stage(self):
        def boom(root, ctx):
            raise RuntimeError("explode")

        status = orchestrate.run_pipeline(".", stages=["metrics"], runners={"metrics": boom})
        self.assertFalse(status["ok"])
        self.assertIn("RuntimeError", status["stages"][0]["reason"])

    def test_skipped_stage_does_not_fail_pipeline(self):
        def skipped(root, ctx):
            return {"stage": "tree", "skipped": True, "reason": "no-data"}

        status = orchestrate.run_pipeline(".", stages=["tree"], runners={"tree": skipped})
        self.assertTrue(status["ok"])
        self.assertTrue(status["stages"][0]["skipped"])

    def test_status_write_respects_dry_run(self):
        status = {"schema": "status/v1", "ok": True, "stages": []}
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            (root / "reports").mkdir()
            dry = orchestrate.write_status(root, status, dry_run=True)
            self.assertFalse(dry["wrote"])
            self.assertFalse((root / "data" / "status.json").exists())
            written = orchestrate.write_status(root, status, dry_run=False)
            self.assertTrue(written["wrote"])
            self.assertEqual(written["paths"], ["data/status.json", "reports/orchestrate.json"])
            self.assertEqual(json.loads((root / "data" / "status.json").read_text(encoding="utf-8")), status)
            self.assertEqual(json.loads((root / "reports" / "orchestrate.json").read_text(encoding="utf-8")), status)

    def test_metrics_doc_passed_to_next_stage(self):
        seen = {}

        def metrics(root, ctx):
            ctx["metrics_doc"] = {"rows": [{"page": "/a"}]}
            return {"stage": "metrics", "ok": True}

        def tree(root, ctx):
            seen["doc"] = ctx.get("metrics_doc")
            return {"stage": "tree", "ok": True}

        orchestrate.run_pipeline(".", stages=["metrics", "tree"],
                                 runners={"metrics": metrics, "tree": tree})
        self.assertEqual(seen["doc"], {"rows": [{"page": "/a"}]})


if __name__ == "__main__":
    unittest.main()
