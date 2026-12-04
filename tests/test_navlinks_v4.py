"""navlinks/v4 契约与数据统一处理单测（零网络、零真实数据依赖）。"""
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

from catalog._common import derive_operator, spec as build_spec  # noqa: E402
from schema.validate_navlinks import (  # noqa: E402
    validate_navlinks, _is_dynamic_hash, nav_id_suffix,
)
from schema.migrate_navlinks_v4 import migrate_navlinks, migrate_files  # noqa: E402
from schema.migrate_navlinks_v5 import migrate_navlinks as migrate_v5  # noqa: E402


def v4_item(nav_id: str = "flowcard-x1abc", **overrides) -> dict:
    d = {
        "navId": nav_id, "title": "示例套餐", "summary": "示例摘要",
        "url": "https://x.test/p?id=x1", "source": "flowcard",
        "operator": "联通", "tags": ["套餐"],
    }
    d.update(overrides)
    return d


def v4_doc(items: list[dict]) -> dict:
    return {"schema": "navlinks/v4", "version": 4, "items": items}


class OperatorDerivationTests(unittest.TestCase):
    def test_from_tags_priority(self):
        self.assertEqual(derive_operator(["联通套餐", "广电"], "电信卡", ""), "联通")

    def test_from_title_and_summary(self):
        self.assertEqual(derive_operator(["x"], "中国电信-冬沪卡", ""), "电信")
        self.assertEqual(derive_operator(["x"], "", "移动套餐说明"), "移动")

    def test_unknown_returns_empty_no_fabrication(self):
        self.assertEqual(derive_operator(["haomifi", "current:230"], "G1奔赴卡", ""), "")


class ContractTests(unittest.TestCase):
    def test_valid_doc_no_errors(self):
        errors, warnings = validate_navlinks(v4_doc([v4_item()]), REPO)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_duplicate_navid_rejected(self):
        errors, _ = validate_navlinks(v4_doc([v4_item("flowcard-x1abc"), v4_item("flowcard-x1abc")]), REPO)
        self.assertTrue(any("NV001" in e for e in errors))

    def test_dynamic_hash_suffix_rejected(self):
        long_hash = "9ac11246c5a7783c5c0f6bf27738b9b5e2403f737127db0e8db4a2af59bc9790"
        errors, _ = validate_navlinks(v4_doc([v4_item(f"haomifi-{long_hash}")]), REPO)
        self.assertTrue(any("NV002" in e for e in errors))
        self.assertTrue(_is_dynamic_hash(long_hash))

    def test_stable_display_id_accepted(self):
        errors, _ = validate_navlinks(v4_doc([v4_item("haomifi-73628174",
                                                     source="haomifi", operator="")]), REPO)
        self.assertEqual(errors, [])

    def test_empty_operator_is_warning_not_error(self):
        errors, warnings = validate_navlinks(
            v4_doc([v4_item(operator="")]), REPO)
        self.assertEqual(errors, [])
        self.assertTrue(any("NV006" in w for w in warnings))

    def test_invalid_source_and_operator_rejected(self):
        errors, _ = validate_navlinks(
            v4_doc([v4_item(source="unknown-src"), v4_item("flowcard-x2abc", operator="网通")]), REPO)
        self.assertTrue(any("enum" in e for e in errors))

    def test_nav_id_suffix(self):
        self.assertEqual(nav_id_suffix("haomifi-73628174"), "73628174")


class MigrationTests(unittest.TestCase):
    def test_v3_to_v4_idempotent(self):
        v3 = {
            "schema": "navlinks/v3", "version": 3,
            "items": [
                {"navId": "api-9", "title": "广电套餐", "summary": "",
                 "url": "https://x.test/p?pro=9", "tags": ["广电套餐"]},
                {"navId": "lm3-5", "title": "联通卡", "summary": "",
                 "url": "https://x.test/l#/d?goods_id=5", "tags": ["联通"]},
            ],
        }
        once = migrate_navlinks(v3)
        twice = migrate_navlinks(once)
        self.assertEqual(once, twice)
        self.assertEqual(once["schema"], "navlinks/v4")
        self.assertEqual(once["version"], 4)
        self.assertEqual(once["items"][0]["source"], "flowcard")
        self.assertEqual(once["items"][0]["operator"], "广电")
        self.assertEqual(once["items"][1]["operator"], "联通")
        # 入参未被修改
        self.assertNotIn("operator", v3["items"][0])

    def test_collision_still_rejected(self):
        dup = {
            "schema": "navlinks/v3", "version": 3,
            "items": [v4_item("flowcard-dup1abc"), v4_item("flowcard-dup1abc")],
        }
        with self.assertRaises(ValueError):
            migrate_navlinks(dup)

    def test_migrate_files_dry_run_zero_write(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            (root / "data" / "navlinks.json").write_text(
                json.dumps({"schema": "navlinks/v3", "version": 3, "items": []}), encoding="utf-8")
            report = migrate_files(root, dry_run=True)
            self.assertTrue(report["dryRun"])
            self.assertFalse(report["wrote"])
            self.assertEqual(json.loads((root / "data" / "navlinks.json").read_text())["version"], 3)


class V5ContractTests(unittest.TestCase):
    def _v5_doc(self, **overrides):
        item = v4_item(spec={"monthlyFee": "29", "generalFlow": "192",
                             "restrictedAreas": ["新疆", "西藏"]})
        item.update(overrides)
        return {"schema": "navlinks/v5", "version": 5, "items": [item]}

    def test_v5_spec_accepted(self):
        errors, warnings = validate_navlinks(self._v5_doc(), REPO)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_v5_unknown_spec_key_rejected(self):
        doc = self._v5_doc(spec={"monthlyFee": "29", "inventedField": "x"})
        errors, _ = validate_navlinks(doc, REPO)
        self.assertTrue(any("NV007" in e and "inventedField" in e for e in errors))

    def test_v5_wrong_version_rejected(self):
        doc = self._v5_doc()
        doc["version"] = 4
        errors, _ = validate_navlinks(doc, REPO)
        self.assertTrue(any("NV007" in e for e in errors))

    def test_v4_doc_still_valid(self):
        errors, _ = validate_navlinks(v4_doc([v4_item()]), REPO)
        self.assertEqual(errors, [])

    def test_migration_no_fabricated_spec(self):
        old = v4_doc([v4_item()])
        new = migrate_v5(old)
        self.assertEqual(new["schema"], "navlinks/v5")
        self.assertEqual(new["version"], 5)
        self.assertNotIn("spec", new["items"][0])
        self.assertEqual(old["version"], 4)

    def test_spec_helper_keeps_only_source_values(self):
        out = build_spec(monthlyFee="29", generalFlow="0", ageRange="18-65周岁",
                         restrictedAreas=["新疆", ""], invented="x")
        self.assertEqual(out, {"monthlyFee": "29", "ageRange": "18-65周岁",
                               "restrictedAreas": ["新疆"]})


if __name__ == "__main__":
    unittest.main()
