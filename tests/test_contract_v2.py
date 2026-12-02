"""契约 v2 迁移单测：questionId 全链一致、问题类不持有内容引用。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCHEMAS = REPO / "schemas"
if str(REPO / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO / "scripts"))


class ContractV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = json.loads((SCHEMAS / "content-items-v2.json").read_text(encoding="utf-8"))

    def test_v2_schema_replaces_tree_id(self):
        self.assertEqual(self.contract["schema"], "content-items/v2")
        self.assertEqual(self.contract["version"], 2)
        self.assertEqual(self.contract["supersedes"], "content-items/v1")
        self.assertIn("questionId", self.contract["coreFields"])
        self.assertNotIn("treeId", self.contract["coreFields"])
        rules = {r["id"]: r["rule"] for r in self.contract["validation"]}
        self.assertIn("questionId", rules["V015"])
        self.assertIn("questionId", rules["V016"])
        self.assertNotIn("treeId", rules["V015"] + rules["V016"])

    def test_question_tree_schema_points_to_question_id(self):
        doc = json.loads((SCHEMAS / "question-tree-v1.json").read_text(encoding="utf-8"))
        self.assertIn("questionId", doc["x-slotMapping"]["id"])
        self.assertNotIn("treeId", doc["x-slotMapping"]["id"])
        forbidden = set(doc["x-forbiddenFields"])
        self.assertTrue({"articles", "articleIds", "navIds", "contentRefs", "body", "evidence"}.issubset(forbidden))

    def test_repo_articles_use_question_id(self):
        path = REPO / "data" / "articles.json"
        if not path.is_file():
            self.skipTest("骨架仓无文章数据")
        articles = json.loads(path.read_text(encoding="utf-8"))["articles"]
        self.assertTrue(articles)
        tree = json.loads((REPO / "data" / "tree.json").read_text(encoding="utf-8"))
        valid_ids = {c["id"] for c in tree["concepts"]}
        for article in articles:
            self.assertNotIn("treeId", article)
            qids = article.get("questionId")
            self.assertIsInstance(qids, list)
            self.assertTrue(qids)
            self.assertTrue(set(qids).issubset(valid_ids), qids)

    def test_tree_concepts_hold_no_content_reference(self):
        path = REPO / "data" / "tree.json"
        if not path.is_file():
            self.skipTest("骨架仓无树数据")
        tree = json.loads(path.read_text(encoding="utf-8"))
        banned = {"articles", "articleIds", "navIds", "contentRefs", "contents", "body", "evidence"}
        for concept in tree.get("concepts") or []:
            self.assertFalse(banned.intersection(concept.keys()), concept["id"])

    def test_build_outputs_question_labels(self):
        source = (REPO / "scripts" / "build_site.py").read_text(encoding="utf-8")
        self.assertIn("_question_labels", source)
        for name in ("single.html", "bloglist.html"):
            tpl = (REPO / "layouts" / name).read_text(encoding="utf-8")
            self.assertIn(".questionLabels", tpl)
            self.assertNotIn(".Params.questionId }}<span", tpl)


    def test_evidence_scope_enum_in_contract(self):
        """批次2：blog.meta.evidenceScope 枚举与 general 门禁规则入契约。"""
        blog_meta = self.contract["types"]["blog"]["meta"]
        self.assertIn("evidenceScope", blog_meta)
        field = blog_meta["evidenceScope"]
        self.assertEqual(field["type"], "enum")
        self.assertEqual(set(field["values"]), {"nav-backed", "general"})
        self.assertFalse(field["required"])
        rules = {r["id"]: r["rule"] for r in self.contract["validation"]}
        self.assertIn("V017", rules)
        self.assertIn("general", rules["V017"])

    def test_production_writes_evidence_scope(self):
        """批次1产线：run.py 产物在 meta 写 evidenceScope，quality 有 general 门禁。"""
        run_src = (REPO / "scripts" / "articles" / "run.py").read_text(encoding="utf-8")
        self.assertIn('"evidenceScope": evidence_scope', run_src)
        quality_src = (REPO / "scripts" / "articles" / "quality.py").read_text(encoding="utf-8")
        self.assertIn("def check_general_evidence", quality_src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
