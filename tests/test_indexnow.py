import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import indexnow  # noqa: E402

KEY = "0123456789abcdef0123456789abcdef"


class IndexNowTests(unittest.TestCase):
    def _fixture(self, *, urls=None, enabled=True, with_sitemap=True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "config").mkdir()
        (root / "public").mkdir()
        (root / "hugo.toml").write_text('baseURL = "https://example.com/"\n', encoding="utf-8")
        cfg = dict(indexnow.DEFAULT_CONFIG)
        cfg["enabled"] = enabled
        (root / "config" / "indexnow.json").write_text(
            json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        if with_sitemap:
            page_urls = urls or [
                "https://example.com/",
                "https://example.com/a/",
                "https://example.com/a/",
            ]
            body = "".join(f"<url><loc>{u}</loc></url>" for u in page_urls)
            sitemap = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                f"{body}</urlset>"
            )
            (root / "public" / "sitemap.xml").write_text(sitemap, encoding="utf-8")
        return root

    def test_validate_key(self):
        self.assertTrue(indexnow.validate_key("a" * 8))
        self.assertTrue(indexnow.validate_key("A" * 128))
        self.assertTrue(indexnow.validate_key("abcd-123"))
        self.assertFalse(indexnow.validate_key(""))
        self.assertFalse(indexnow.validate_key("short"))
        self.assertFalse(indexnow.validate_key("!" * 12))

    def test_payload_shape(self):
        payload = indexnow.build_payload(
            "example.com", KEY, f"https://example.com/{KEY}.txt",
            ["https://example.com/a/"])
        self.assertEqual(set(payload), {"host", "key", "keyLocation", "urlList"})
        self.assertEqual(payload["host"], "example.com")
        self.assertEqual(payload["key"], KEY)
        self.assertEqual(payload["keyLocation"], f"https://example.com/{KEY}.txt")
        self.assertEqual(payload["urlList"], ["https://example.com/a/"])

    def test_read_sitemap_urls_dedupe(self):
        root = self._fixture()
        urls = indexnow.read_sitemap_urls(root / "public" / "sitemap.xml")
        self.assertEqual(urls, ["https://example.com/", "https://example.com/a/"])

    def test_filter_urls_drops_foreign_host(self):
        kept, foreign = indexnow.filter_urls(
            ["https://example.com/", "https://other.test/x", "/relative/"],
            "example.com")
        self.assertEqual(kept, ["https://example.com/"])
        self.assertEqual(foreign, 2)

    def test_write_key_file(self):
        root = self._fixture()
        path = indexnow.write_key_file(root / "public", KEY)
        self.assertEqual(path.name, f"{KEY}.txt")
        self.assertEqual(path.read_text(encoding="utf-8"), KEY)

    def test_dry_run_skips_network_and_hides_key(self):
        root = self._fixture()
        calls = []

        def http_fn(endpoint, data, headers, timeout):
            calls.append((endpoint, data))
            return 200, "OK"

        report = indexnow.run_indexnow(root, env={"INDEXNOW_KEY": KEY}, http_fn=http_fn)
        self.assertTrue(report["ok"])
        self.assertEqual(report["reason"], "dry_run")
        self.assertEqual(calls, [])
        self.assertNotIn(KEY, json.dumps(report, ensure_ascii=False))
        self.assertEqual(report["keyFingerprint"], indexnow.key_fingerprint(KEY))

    def test_missing_key_skips(self):
        root = self._fixture()
        report = indexnow.run_indexnow(root, env={})
        self.assertTrue(report["ok"])
        self.assertEqual(report["reason"], "missing_key")

    def test_send_posts_expected_payload(self):
        root = self._fixture()
        calls = []

        def http_fn(endpoint, data, headers, timeout):
            calls.append((endpoint, json.loads(data), headers, timeout))
            return 200, "OK"

        report = indexnow.run_indexnow(
            root, send=True, env={"INDEXNOW_KEY": KEY}, http_fn=http_fn)
        self.assertTrue(report["ok"])
        self.assertEqual(report["status"], 200)
        self.assertEqual(len(calls), 1)
        endpoint, payload, headers, _timeout = calls[0]
        self.assertEqual(endpoint, "https://api.indexnow.org/indexnow")
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(payload["host"], "example.com")
        self.assertEqual(payload["key"], KEY)
        self.assertEqual(payload["keyLocation"], f"https://example.com/{KEY}.txt")
        self.assertEqual(payload["urlList"], ["https://example.com/", "https://example.com/a/"])
        self.assertNotIn(KEY, json.dumps(report, ensure_ascii=False))

    def test_send_failure_redacts_response(self):
        root = self._fixture()

        def http_fn(endpoint, data, headers, timeout):
            return 403, f"Forbidden key={KEY}"

        report = indexnow.run_indexnow(
            root, send=True, env={"INDEXNOW_KEY": KEY}, http_fn=http_fn)
        self.assertFalse(report["ok"])
        self.assertEqual(report["reason"], "http_403")
        self.assertNotIn(KEY, report["responseTail"])

    def test_config_key_fallback(self):
        root = self._fixture()
        cfg = json.loads((root / "config" / "indexnow.json").read_text(encoding="utf-8"))
        cfg["key"] = KEY
        (root / "config" / "indexnow.json").write_text(
            json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        report = indexnow.run_indexnow(root, env={})
        self.assertTrue(report["ok"])
        self.assertEqual(report["reason"], "dry_run")
        self.assertEqual(report["keyFingerprint"], indexnow.key_fingerprint(KEY))

    def test_env_overrides_config_key(self):
        root = self._fixture()
        cfg = json.loads((root / "config" / "indexnow.json").read_text(encoding="utf-8"))
        cfg["key"] = "a" * 32
        (root / "config" / "indexnow.json").write_text(
            json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        other = "b" * 32
        report = indexnow.run_indexnow(root, env={"INDEXNOW_KEY": other})
        self.assertEqual(report["keyFingerprint"], indexnow.key_fingerprint(other))

    def test_config_and_workflow_wiring(self):
        cfg = json.loads((ROOT / "config" / "indexnow.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["schema"], "indexnow/v1")
        self.assertEqual(cfg["endpoint"], "https://api.indexnow.org/indexnow")
        self.assertEqual(cfg["keyEnv"], "INDEXNOW_KEY")

        workflow = (ROOT / ".github" / "workflows" / "site-deploy.yml").read_text(
            encoding="utf-8")
        self.assertIn("Write IndexNow key file", workflow)
        self.assertIn("scripts/indexnow.py --root . --write-key", workflow)
        self.assertIn("Notify IndexNow", workflow)
        self.assertIn(
            "scripts/indexnow.py --root . --sitemap public/sitemap.xml --send", workflow)


if __name__ == "__main__":
    unittest.main()
