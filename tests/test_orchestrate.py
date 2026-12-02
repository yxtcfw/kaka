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

    def test_default_stage_order_matches_target_pipeline(self):
        self.assertEqual(list(orchestrate.DEFAULT_STAGES), [
            "collect", "metrics", "questions", "tree", "sync", "images",
            "articles", "build"])
        for stage in ("sync", "images", "questions"):
            self.assertIn(stage, orchestrate.DEFAULT_RUNNERS)
        seen = {}

        def fake_sync(root, ctx):
            seen["network"] = ctx["network"]
            seen["dry_run"] = ctx["dry_run"]
            return {"stage": "sync", "ok": True, "skipped": True}

        status = orchestrate.run_pipeline(
            ".", stages=["sync"], runners={"sync": fake_sync},
            network=False, dry_run=True,
        )
        self.assertTrue(status["ok"])
        self.assertFalse(seen["network"])
        self.assertTrue(seen["dry_run"])

    def test_sync_stage_failure_with_network_is_not_masked_as_skipped(self):
        import unittest.mock as mock
        import orchestrate as orch

        fake = {"stage": "sync-catalog", "ok": False, "skipped": False, "failed": 3}
        with mock.patch("sync_catalog.run_catalog_sync", return_value=fake):
            report = orch._sync_stage(Path("."), {"network": True, "dry_run": False})
        self.assertFalse(report["ok"])
        self.assertFalse(report["skipped"])

    def test_images_stage_skips_without_network_and_never_writes(self):
        import unittest.mock as mock
        import orchestrate as orch

        with mock.patch("sync_images.run_sync_images") as run:
            report = orch._images_stage(Path("."), {"network": False, "dry_run": False})
        run.assert_not_called()
        self.assertTrue(report["skipped"])
        self.assertTrue(report["ok"])

    def test_images_stage_with_network_respects_dry_run(self):
        import unittest.mock as mock
        import orchestrate as orch

        fake = {"stage": "sync-images", "ok": True, "wrote": False, "mapped": 60,
                "skipped": {"unknownNav": 1, "noImage": 0, "invalid": 0}}
        with mock.patch("sync_images.run_sync_images", return_value=fake) as run:
            report = orch._images_stage(Path("."), {"network": True, "dry_run": True})
        run.assert_called_once_with(Path("."), network=True, dry_run=True)
        self.assertEqual(report["stage"], "images")
        self.assertTrue(report["ok"])
        self.assertFalse(report["skipped"])
        self.assertEqual(report["skipReasons"]["unknownNav"], 1)

    def test_collect_stage_platform_skips_are_not_stage_skip(self):
        import unittest.mock as mock
        import orchestrate as orch

        fake = {"stage": "collect", "count": 10, "wrote": True,
                "skipped": [{"platform": "google", "reason": "请求超时"},
                            {"platform": "sogou", "reason": "HTTP 502"}]}
        with mock.patch("collect.collect", return_value=(None, fake)):
            report = orch._collect_stage(Path("."), {
                "network": True, "dry_run": False,
                "now_fn": lambda: "2026-12-02",
            })
        self.assertTrue(report["ok"])
        self.assertFalse(report["skipped"])
        self.assertEqual(len(report["skipReasons"]), 2)

    def test_collect_stage_global_skip_still_marks_skipped(self):
        import unittest.mock as mock
        import orchestrate as orch

        fake = {"stage": "collect", "count": 0, "wrote": False,
                "skipped": [{"platform": "*", "reason": "未注入 fetch_fn，网络采集未启用"}]}
        with mock.patch("collect.collect", return_value=(None, fake)):
            report = orch._collect_stage(Path("."), {
                "network": False, "dry_run": True,
                "now_fn": lambda: "2026-12-02",
            })
        self.assertTrue(report["ok"])
        self.assertTrue(report["skipped"])
        self.assertIn("未注入", report["reason"])

    def test_questions_stage_passes_metrics_doc_and_apply(self):
        import unittest.mock as mock
        import orchestrate as orch

        metrics_doc = {"schema": "metrics/v1", "rows": []}
        with mock.patch("tree.cli.run_tree_stage", return_value={
                "stage": "questions", "ok": True}) as run:
            report = orch._questions_stage(Path("."), {
                "dry_run": False, "apply": True,
                "now_fn": lambda: "2026-12-02",
                "metrics_doc": metrics_doc,
            })
        self.assertTrue(report["ok"])
        kwargs = run.call_args.kwargs
        self.assertIs(kwargs["metrics_doc"], metrics_doc)
        self.assertTrue(kwargs["apply"])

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


class AuditFixTests(unittest.TestCase):
    """本地实跑检测修复项：R3 reason 文本化、R4 预写 status、S1 counts、S2 合并判定、O4 去 rawStage。"""

    def test_r3_dict_reason_is_valid_json(self):
        summary = orchestrate._summary({
            "ok": True, "reason": "", "summary": {"rows": 0, "degraded": False},
        })
        parsed = json.loads(summary)
        self.assertEqual(parsed["rows"], 0)
        self.assertFalse(parsed["degraded"])

    def test_s2_stage_state_single_source(self):
        ok, reason = orchestrate._stage_state({"skipped": True, "reason": "no-data"})
        self.assertTrue(ok)
        self.assertEqual(reason, "no-data")
        ok, reason = orchestrate._stage_state({"ok": False, "reason": "provider-error"})
        self.assertFalse(ok)
        self.assertEqual(reason, "provider-error")
        self.assertEqual(orchestrate._stage_ok({"ok": False, "error": "x"}), False)

    def test_s1_counts_embedded_no_rawstage(self):
        with tempfile.TemporaryDirectory() as td:
            status = orchestrate.run_pipeline(
                td, dry_run=True,
                runners={"collect": lambda root, ctx: {
                    "stage": "collect", "ok": True, "signals": 12, "added": 3,
                }},
                stages=["collect"],
            )
            entry = status["stages"][0]
            self.assertEqual(entry["counts"], {"signals": 12, "added": 3})
            self.assertNotIn("rawStage", entry)

    def test_r4_status_written_before_build_stage(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            seen = {}

            def fake_build(base, ctx):
                # build 阶段读到的磁盘 status 应是本轮已预写（含前序阶段）
                disk = json.loads((root / "data" / "status.json").read_text(encoding="utf-8"))
                seen["stages"] = [s["stage"] for s in disk["stages"]]
                return {"stage": "build", "ok": True}

            orchestrate.run_pipeline(
                root, dry_run=False,
                runners={
                    "collect": lambda base, ctx: {"stage": "collect", "ok": True, "signals": 5},
                    "build": fake_build,
                },
                stages=["collect", "build"],
            )
            self.assertEqual(seen["stages"], ["collect"])


if __name__ == "__main__":
    unittest.main()
