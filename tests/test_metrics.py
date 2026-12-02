"""R1 回流取数层单测：缺 env 零网络、降级链、脱敏指纹、归一化、estimated、dry-run 零写盘。

全部临时 root + 注入 fetch_fn/env/时钟，零真实网络、零真实 key、不写真实仓库。
"""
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

import metrics  # noqa: E402
from metrics import bing, provider, site_estimate  # noqa: E402
from metrics.normalize import (  # noqa: E402
    bing_date, fingerprint, make_metrics_doc, normalize_page, normalize_rows,
    redact_key, validate_metrics_doc,
)

KEY = "bing-test-key-1234567890"


class FakeResponse:
    def __init__(self, payload, status=200, ok=True, text=""):
        self._payload = payload
        self.status_code = status
        self.ok = ok
        self.text = text or json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload


def bing_payload():
    stamp = 1764211200000  # 2025-11-27T00:00:00Z
    return {"d": [
        {"Query": "/", "Impressions": 120, "Clicks": 12, "AvgClickPosition": 3.45, "Date": f"/Date({stamp}-0000)/"},
        {"Url": "https://example.com/nav/a.html?utm=x", "Impressions": 8, "Clicks": 0, "AvgImpressionPosition": 9, "Date": "2026-11-26"},
        {"Query": "零数据", "Impressions": 0, "Clicks": 0},
    ]}


class TestNormalize(unittest.TestCase):
    def test_normalize_page(self):
        self.assertEqual(normalize_page("https://www.example.com/nav/a.html?utm=x", "example.com"), "/nav/a.html")
        self.assertEqual(normalize_page("https://other.com/blog/x.html", "example.com"), "/blog/x.html")
        self.assertEqual(normalize_page("nav/a.html"), "/nav/a.html")
        self.assertEqual(normalize_page("https://example.com/nav/a/", "example.com"), "/nav/a")
        self.assertEqual(normalize_page(""), "/")

    def test_bing_date(self):
        self.assertEqual(bing_date("/Date(1764211200000-0000)/"), "2025-11-27")
        self.assertEqual(bing_date("2026-11-26"), "2026-11-26")
        self.assertEqual(bing_date("bad", "2026-01-01"), "2026-01-01")

    def test_fingerprint_and_redact(self):
        self.assertEqual(fingerprint(""), "none")
        fp = fingerprint(KEY)
        self.assertRegex(fp, r"^[0-9a-f]{8}$")
        msg = f"failed apikey={KEY} and {KEY}"
        out = redact_key(msg, KEY)
        self.assertNotIn(KEY, out)
        self.assertIn("apikey=***", out)
        self.assertIn("***", out)

    def test_normalize_rows_dedupe_and_filter(self):
        rows = normalize_rows([
            {"page": "/nav/a.html", "impressions": 5, "clicks": 1, "avgPosition": 2, "collectedAt": "2026-11-27"},
            {"page": "/nav/a.html?utm=x", "impressions": 9, "clicks": 2, "avgPosition": 3, "collectedAt": "2026-11-27"},
            {"page": "/zero", "impressions": 0, "clicks": 0},
        ])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["page"], "/nav/a.html")
        self.assertEqual(rows[0]["impressions"], 9)

    def test_contract_validation(self):
        doc = make_metrics_doc("bing", [{"page": "/", "impressions": 1, "clicks": 1, "avgPosition": 2, "collectedAt": "2026-11-27"}])
        self.assertEqual(validate_metrics_doc(doc), [])
        self.assertIn("bad-schema", validate_metrics_doc({"schema": "wrong", "rows": []}))
        self.assertIn("rows-not-list", validate_metrics_doc({"schema": metrics.METRICS_SCHEMA, "rows": {}}))


class TestBingProvider(unittest.TestCase):
    def test_missing_env_zero_network(self):
        calls = []
        result = bing.fetch_bing(
            {}, env={}, domain="https://example.com/",
            fetch_fn=lambda *a, **k: calls.append(a),
        )
        self.assertTrue(result["degraded"])
        self.assertIn("BING_API_KEY", result["reason"])
        self.assertEqual(result["fingerprint"], "none")
        self.assertEqual(calls, [])

    def test_success_parses_d_and_date(self):
        called_url = []
        result = bing.fetch_bing(
            {}, env={provider.ENV_BING_KEY: KEY}, domain="https://example.com/", today="2026-11-28",
            fetch_fn=lambda url, opts: (called_url.append(url) or FakeResponse(bing_payload())),
        )
        self.assertFalse(result["degraded"])
        self.assertEqual(len(result["rows"]), 2)
        self.assertEqual(result["rows"][0]["page"], "/")
        self.assertEqual(result["rows"][0]["collectedAt"], "2025-11-27")
        self.assertEqual(result["rows"][1]["page"], "/nav/a.html")
        self.assertIn("apikey=", called_url[0])
        self.assertNotIn(KEY, result["reason"])
        self.assertRegex(result["fingerprint"], r"^[0-9a-f]{8}$")

    def test_errorcode_redacts_key(self):
        result = bing.fetch_bing(
            {}, env={provider.ENV_BING_KEY: KEY}, domain="https://example.com/",
            fetch_fn=lambda *a, **k: FakeResponse({"ErrorCode": 3, "Message": f"InvalidApiKey {KEY}"}),
        )
        self.assertTrue(result["degraded"])
        self.assertIn("Bing API 3", result["reason"])
        self.assertNotIn(KEY, result["reason"])
        self.assertIn("***", result["reason"])

    def test_http_error_redacts_apikey(self):
        result = bing.fetch_bing(
            {}, env={provider.ENV_BING_KEY: KEY}, domain="https://example.com/",
            fetch_fn=lambda *a, **k: FakeResponse({}, status=401, ok=False, text=f"Unauthorized apikey={KEY}"),
        )
        self.assertTrue(result["degraded"])
        self.assertIn("HTTP 401", result["reason"])
        self.assertNotIn(KEY, result["reason"])


class TestSiteEstimateFallback(unittest.TestCase):
    def test_missing_domain_or_fetch_degrades(self):
        r1 = site_estimate.fetch_site_estimate({}, domain="", fetch_fn=lambda *a, **k: FakeResponse({}))
        self.assertTrue(r1["degraded"])
        r2 = site_estimate.fetch_site_estimate({}, domain="example.com", fetch_fn=None)
        self.assertTrue(r2["degraded"])
        self.assertIn("fetch_fn", r2["reason"])

    def test_count_lower_bound(self):
        html = "<a class='result__a'>a</a><a class='result__a'>b</a>"
        result = site_estimate.fetch_site_estimate(
            {}, domain="example.com", today="2026-11-28",
            fetch_fn=lambda *a, **k: FakeResponse({}, text=html),
        )
        self.assertFalse(result["degraded"])
        self.assertTrue(result["estimated"])
        self.assertEqual(result["rows"][0]["impressions"], 2)


class TestRunFetchMetrics(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir(parents=True, exist_ok=True)
        self.config = {
            "schema": "rules/metrics/v1", "provider": "bing",
            "fallbackProvider": "site-estimate", "siteUrl": "https://example.com/", "limit": 100,
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_primary_success_writes_latest_and_summary(self):
        report = metrics.run_fetch_metrics(
            self.root, config_doc=self.config, manifest_doc={},
            env={provider.ENV_BING_KEY: KEY},
            fetch_fn=lambda url, opts: FakeResponse(bing_payload()),
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertFalse(report["degraded"])
        self.assertEqual(report["provider"], "bing")
        self.assertFalse(report["estimated"])
        latest = json.loads((self.root / "data/metrics/latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest["provider"], "bing")
        self.assertEqual(len(latest["rows"]), 2)
        summary_text = (self.root / "reports/metrics.json").read_text(encoding="utf-8")
        self.assertNotIn(KEY, summary_text)
        summary = json.loads(summary_text)
        self.assertEqual(summary["keyFingerprint"], fingerprint(KEY))

    def test_missing_key_falls_back_to_site_estimate(self):
        report = metrics.run_fetch_metrics(
            self.root, config_doc=self.config, manifest_doc={}, env={},
            fetch_fn=lambda url, opts: FakeResponse({}, text="<a class='result__a'>x</a>"),
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertEqual(report["provider"], "site-estimate")
        self.assertTrue(report["estimated"])
        self.assertFalse(report["degraded"])
        self.assertEqual([c["provider"] for c in report["fallbackChain"]], ["bing", "site-estimate"])

    def test_both_fail_degrades_no_latest_but_summary(self):
        report = metrics.run_fetch_metrics(
            self.root, config_doc=self.config, manifest_doc={}, env={},
            fetch_fn=None, now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertTrue(report["degraded"])
        self.assertEqual(report["rows"], 0)
        self.assertFalse((self.root / "data/metrics/latest.json").exists())
        summary = json.loads((self.root / "reports/metrics.json").read_text(encoding="utf-8"))
        self.assertTrue(summary["degraded"])
        self.assertEqual(summary["keyFingerprint"], "none")

    def test_dry_run_zero_writes(self):
        report = metrics.run_fetch_metrics(
            self.root, config_doc=self.config, manifest_doc={},
            env={provider.ENV_BING_KEY: KEY}, dry_run=True,
            fetch_fn=lambda url, opts: FakeResponse(bing_payload()),
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertFalse(report["degraded"])
        self.assertEqual(report["written"], {})
        self.assertFalse((self.root / "data/metrics/latest.json").exists())
        self.assertFalse((self.root / "reports/metrics.json").exists())

    def test_unknown_provider_skips(self):
        config = dict(self.config, provider="not-exist", fallbackProvider="site-estimate")
        report = metrics.run_fetch_metrics(
            self.root, config_doc=config, manifest_doc={}, env={},
            fetch_fn=lambda *a, **k: FakeResponse({}, text=""),
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        self.assertEqual(report["provider"], "site-estimate")
        self.assertEqual(report["fallbackChain"][0]["provider"], "not-exist")
        self.assertEqual(report["fallbackChain"][0]["reason"], "未知 provider: not-exist")

    def test_paths_derived_from_root(self):
        # 确认写盘都在临时 root 内（半沙箱纪律）
        report = metrics.run_fetch_metrics(
            self.root, config_doc=self.config, manifest_doc={},
            env={provider.ENV_BING_KEY: KEY},
            fetch_fn=lambda url, opts: FakeResponse(bing_payload()),
            now_fn=lambda: "2026-11-28T00:00:00Z",
        )
        for rel in report["written"].values():
            path = self.root / rel
            self.assertTrue(path.exists())
            self.assertTrue(str(path).startswith(str(self.root)))


class AuditFixTests(unittest.TestCase):
    """本地实跑检测修复项：R1 零行不覆盖 latest、R2 零行留 reason。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir(parents=True, exist_ok=True)
        (self.root / "data" / "metrics").mkdir(parents=True, exist_ok=True)
        self.config = {
            "schema": "rules/metrics/v1", "provider": "bing",
            "fallbackProvider": "site-estimate", "siteUrl": "https://example.com/", "limit": 100,
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_r2_bing_zero_rows_sets_reason_not_degraded(self):
        result = bing.fetch_bing(
            self.config, env={provider.ENV_BING_KEY: KEY},
            fetch_fn=lambda url, opts: FakeResponse({"d": []}), guard=None,
            domain="example.com", today="2026-12-02", limit=10,
        )
        self.assertEqual(result["rows"], [])
        self.assertFalse(result["degraded"])
        self.assertIn("0 行", result["reason"])

    def test_r1_zero_rows_does_not_overwrite_existing_latest(self):
        latest = self.root / "data" / "metrics" / "latest.json"
        latest.write_text(json.dumps({"schema": "metrics-doc/v1", "provider": "bing",
                                      "rows": [{"page": "/old", "impressions": 9}]}),
                          encoding="utf-8")
        before = latest.read_text(encoding="utf-8")
        report = metrics.run_fetch_metrics(
            self.root, config_doc=self.config, manifest_doc={},
            env={provider.ENV_BING_KEY: KEY},
            fetch_fn=lambda url, opts: FakeResponse({"d": []}),
            now_fn=lambda: "2026-12-02T00:00:00Z",
        )
        self.assertEqual(report["rows"], 0)
        self.assertEqual(latest.read_text(encoding="utf-8"), before)
        # 摘要报告仍落盘
        self.assertTrue((self.root / "reports" / "metrics.json").exists())


if __name__ == "__main__":
    unittest.main()
