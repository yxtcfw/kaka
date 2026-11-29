"""dispatch 单测：默认零网络、token 只走 env、指纹脱敏、失败不伪装成功。"""
from __future__ import annotations

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import dispatch  # noqa: E402

FAKE_TOKEN = "ghp_SUPERSECRET1234567890"


class Recorder:
    def __init__(self, status=204, body=""):
        self.status = status
        self.body = body
        self.calls = []

    def __call__(self, url, headers=None, body=None):
        self.calls.append({"url": url, "headers": dict(headers or {}), "body": body})
        return self.status, self.body


class DispatchTests(unittest.TestCase):
    def test_default_dry_run_zero_network_zero_token(self):
        rec = Recorder()
        report = dispatch.dispatch("yxtcfw", "kaka", "pipeline-weekly.yml",
                                   http_fn=rec, token=FAKE_TOKEN)
        self.assertTrue(report["skipped"])
        self.assertFalse(report["sent"])
        self.assertEqual(rec.calls, [])
        self.assertNotIn(FAKE_TOKEN, json.dumps(report))

    def test_missing_token_skips_even_with_send(self):
        rec = Recorder()
        report = dispatch.dispatch("yxtcfw", "kaka", "pipeline-weekly.yml",
                                   send=True, http_fn=rec, token=None, environ={})
        self.assertTrue(report["skipped"])
        self.assertIn("token", report["reason"])
        self.assertEqual(rec.calls, [])

    def test_send_with_injected_http(self):
        rec = Recorder(204, "")
        report = dispatch.dispatch("yxtcfw", "kaka", "pipeline-weekly.yml",
                                   inputs={"network": "true"}, send=True,
                                   http_fn=rec, token=FAKE_TOKEN)
        self.assertTrue(report["ok"])
        self.assertTrue(report["sent"])
        self.assertEqual(len(rec.calls), 1)
        call = rec.calls[0]
        self.assertIn("/repos/yxtcfw/kaka/actions/workflows/pipeline-weekly.yml/dispatches", call["url"])
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {FAKE_TOKEN}")
        payload = json.loads(call["body"].decode("utf-8"))
        self.assertEqual(payload["ref"], "main")
        self.assertEqual(payload["inputs"], {"network": "true"})

    def test_single_workflow_can_dispatch_site_deploy(self):
        """部署由流水线单条显式触发；批量白名单仍排除 site-deploy。"""
        rec = Recorder(204, "")
        report = dispatch.dispatch("yxtcfw", "kaka", "site-deploy.yml",
                                   send=True, http_fn=rec,
                                   environ={"GH_TOKEN": FAKE_TOKEN})
        self.assertTrue(report["ok"])
        self.assertTrue(report["sent"])
        self.assertEqual(len(rec.calls), 1)
        self.assertIn("/actions/workflows/site-deploy.yml/dispatches", rec.calls[0]["url"])
        self.assertNotIn(FAKE_TOKEN, json.dumps(report))
        with self.assertRaises(ValueError):
            dispatch.parse_targets("site-deploy.yml")

    def test_token_only_from_env(self):
        rec = Recorder()
        report = dispatch.dispatch("yxtcfw", "kaka", "tree-weekly.yml",
                                   send=True, http_fn=rec,
                                   environ={"GITHUB_TOKEN": FAKE_TOKEN})
        self.assertTrue(report["ok"])
        self.assertEqual(rec.calls[0]["headers"]["Authorization"], f"Bearer {FAKE_TOKEN}")

    def test_fingerprint_is_8_hex_and_no_leak(self):
        fp = dispatch.fingerprint(FAKE_TOKEN)
        self.assertEqual(len(fp), 8)
        self.assertNotEqual(fp, "none")
        self.assertNotIn(FAKE_TOKEN, fp)
        report = dispatch.dispatch("yxtcfw", "kaka", "x.yml", token=FAKE_TOKEN)
        self.assertEqual(report["keyFingerprint"], fp)
        self.assertNotIn(FAKE_TOKEN, json.dumps(report))

    def test_error_is_redacted(self):
        rec = Recorder(401, f"Bad credentials token {FAKE_TOKEN}")
        report = dispatch.dispatch("yxtcfw", "kaka", "x.yml", send=True,
                                   http_fn=rec, token=FAKE_TOKEN)
        self.assertFalse(report["ok"])
        self.assertNotIn(FAKE_TOKEN, json.dumps(report))
        self.assertEqual(report["status"], 401)

    def test_non_2xx_not_reported_as_success(self):
        rec = Recorder(422, "validation failed")
        report = dispatch.dispatch("yxtcfw", "kaka", "x.yml", send=True,
                                   http_fn=rec, token=FAKE_TOKEN)
        self.assertFalse(report["ok"])
        self.assertIn("422", json.dumps(report))

    def test_parse_targets_default_and_whitelist(self):
        self.assertEqual(dispatch.parse_targets(None), ["pipeline-weekly.yml"])
        self.assertEqual(
            dispatch.parse_targets("pipeline-weekly.yml, pipeline-weekly.yml"),
            ["pipeline-weekly.yml"],
        )
        with self.assertRaises(ValueError):
            dispatch.parse_targets("tree-weekly.yml")
        with self.assertRaises(ValueError):
            dispatch.parse_targets("../../etc/passwd.yml")
        with self.assertRaises(ValueError):
            dispatch.parse_targets("site-deploy.yml")

    def test_batch_send_all_with_injected_http(self):
        rec = Recorder()
        report = dispatch.dispatch_batch("yxtcfw", "kaka", "pipeline-weekly.yml",
                                         send=True, http_fn=rec, token=FAKE_TOKEN)
        self.assertTrue(report["ok"])
        self.assertTrue(report["sent"])
        self.assertEqual(len(rec.calls), 1)
        self.assertNotIn(FAKE_TOKEN, json.dumps(report))
        self.assertTrue(all("dispatches" in call["url"] for call in rec.calls))

    def test_batch_cli_dry_run_zero_network(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = dispatch.main(["--targets", "pipeline-weekly.yml"])
        report = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        self.assertTrue(report["skipped"])
        self.assertEqual(report["targets"], ["pipeline-weekly.yml"])
        self.assertTrue(all(item["skipped"] for item in report["items"]))


if __name__ == "__main__":
    unittest.main()
