"""批次 1 单测：通用抽问题引擎 + 问题契约门禁。

全部使用临时 root 与注入文档，不发网络、不调模型、不写真实仓库。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
SCHEMAS = REPO / "schemas"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree import (  # noqa: E402
    apply_question_tree, build_candidates, group_proposal, is_question_tree,
    run_questions, tree_nodes,
)
from tree.curate import build_curated_tree  # noqa: E402
from tree.grow import run_grow_tree  # noqa: E402
from tree.cli import STAGES, run_tree_stage  # noqa: E402
from tree.contracts import (  # noqa: E402
    candidate_semantic_errors,
    load_schema,
    validate_candidate_contract,
    validate_tree_contract,
    validate,
)
from tree.questions import _concept_id  # noqa: E402

TREE_SCHEMA = json.loads((SCHEMAS / "question-tree-v1.json").read_text(encoding="utf-8"))
CANDIDATE_SCHEMA = json.loads((SCHEMAS / "question-candidates-v1.json").read_text(encoding="utf-8"))


def rules_for(theme, label, pattern, intent, entity):
    return {
        "schema": "question-tree-rules/v1",
        "version": 1,
        "theme": theme,
        "intentPatterns": {intent: pattern},
        "objectLexicon": [entity],
        "questionClasses": [{
            "id": "entry",
            "label": label,
            "pattern": pattern,
            "intent": intent,
            "definition": f"用户需要{label}的问题类，覆盖识别与判断方法。",
            "slug": "topic:entry",
        }],
        "filters": {
            "minTermsPerClass": 3,
            "minSources": 1,
            "dropPureEntity": True,
            "maxCandidatesPerRun": 20,
        },
        "maxNewClassesPerRun": 2,
    }


def signals_for(terms, source="baidu-suggest"):
    return {
        "schema": "signals/v1",
        "items": [
            {"term": t, "source": source, "query": "示例查询", "collectedAt": "2026-11-30"}
            for t in terms
        ],
    }


class TestContractsGate(unittest.TestCase):
    def test_tree_schema_loads_and_valid_sample_passes(self):
        doc = {
            "schema": "question-tree/v1", "version": 1, "theme": "flow-card",
            "concepts": [{
                "id": "q-entry-legitimacy", "type": "QuestionConcept",
                "prefLabel": "申领入口在哪里、怎么判断正规",
                "definition": "用户需要找到可信申领入口并判断正规性的问题类。",
                "intent": "location", "keywords": ["示例商品哪里申领正规"],
                "slug": "topic:entry",
            }],
        }
        errors, warnings = validate_tree_contract(doc, schema_doc=TREE_SCHEMA, include_warnings=True)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_tree_contract_rejects_content_reference(self):
        doc = {
            "schema": "question-tree/v1", "version": 1, "theme": "t",
            "concepts": [{
                "id": "q-entry-legitimacy", "type": "QuestionConcept",
                "prefLabel": "申领入口在哪里", "definition": "覆盖入口识别的问题类说明。",
                "intent": "location", "keywords": ["申领入口"], "slug": "topic:entry",
                "articleIds": ["blog-1"],
            }],
        }
        errors, _ = validate_tree_contract(doc, schema_doc=TREE_SCHEMA)
        self.assertTrue(any("QT001" in e or "articleIds" in e for e in errors))

    def test_tree_contract_rejects_sym_related_as_cycle_false_positive(self):
        doc = {
            "schema": "question-tree/v1", "version": 1, "theme": "t",
            "concepts": [
                {
                    "id": "q-entry-legitimacy", "type": "QuestionConcept",
                    "prefLabel": "申领入口在哪里", "definition": "覆盖入口识别的问题类说明。",
                    "intent": "location", "keywords": ["申领入口"], "slug": "topic:a",
                    "related": ["q-plan-comparison"],
                },
                {
                    "id": "q-plan-comparison", "type": "QuestionConcept",
                    "prefLabel": "方案怎么对比", "definition": "覆盖方案比较的问题类说明。",
                    "intent": "comparison", "keywords": ["方案对比"], "slug": "topic:b",
                    "related": ["q-entry-legitimacy"],
                },
            ],
        }
        errors, _ = validate_tree_contract(doc, schema_doc=TREE_SCHEMA)
        self.assertEqual(errors, [])

    def test_candidate_contract_rejects_embedded_evidence(self):
        doc = {
            "schema": "question-candidates/v1", "version": 1, "theme": "t",
            "candidates": [{
                "term": "申领入口在哪", "source": "baidu", "query": "申领",
                "candidateQuestion": "申领入口在哪里", "intent": "location",
                "confidence": 0.8, "evidence": ["term", "source", "query"],
                "status": "candidate", "evidenceText": "整段原文",
            }],
        }
        errors = validate_candidate_contract(doc, schema_doc=CANDIDATE_SCHEMA)
        self.assertTrue(any("evidenceText" in e for e in errors))

    def test_candidate_contract_checks_orphan_match_only_with_tree(self):
        doc = {
            "schema": "question-candidates/v1", "version": 1, "theme": "t",
            "candidates": [{
                "term": "申领入口在哪", "source": "baidu", "query": "申领",
                "candidateQuestion": "申领入口在哪里", "intent": "location",
                "confidence": 0.8, "evidence": ["term", "source", "query"],
                "status": "accepted", "matchedConceptId": "q-nope", "reason": "人工确认",
            }],
        }
        self.assertEqual(validate_candidate_contract(doc, schema_doc=CANDIDATE_SCHEMA), [])
        tree = {"concepts": [{"id": "q-entry-legitimacy"}]}
        errors = validate_candidate_contract(doc, tree_doc=tree, schema_doc=CANDIDATE_SCHEMA)
        self.assertTrue(any("QC005" in e for e in errors))

    def test_missing_schema_is_explicit_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            errors, _ = validate_tree_contract({"schema": "question-tree/v1"}, root=tmp)
            self.assertTrue(any("missing schema file" in e for e in errors))
            self.assertIsNone(load_schema(tmp, "question-tree-v1.json"))

    def test_validator_supports_declared_subset_only(self):
        schema = {"type": "object", "required": ["a"], "properties": {"a": {"type": "integer", "minimum": 2}}}
        self.assertEqual(validate({"a": 3}, schema), [])
        errors = validate({"a": 1}, schema)
        self.assertTrue(any("below minimum" in e for e in errors))
        # 未声明的关键字不参与校验，不伪造通过结论
        self.assertEqual(validate({"a": 2}, {**schema, "unevaluatedProperties": False}), [])


class TestBuildCandidates(unittest.TestCase):
    def setUp(self):
        self.schema = CANDIDATE_SCHEMA

    def test_empty_rules_produce_no_candidates(self):
        result = build_candidates(signals_for(["示例商品哪里申领正规"]), {}, candidate_schema=self.schema)
        self.assertEqual(result["doc"]["candidates"], [])
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["stats"]["droppedNoClass"], 1)

    def test_three_themes_use_same_engine(self):
        cases = [
            ("flow-card", "申领入口在哪里、怎么判断正规", "哪里申领|申领入口|正规", "location", "示例商品"),
            ("insurance", "理赔需要准备哪些材料", "理赔材料|报案准备", "procedure", "保险"),
            ("digital", "手机要怎么按需求选", "手机怎么选|选购", "selection", "手机"),
        ]
        for theme, label, pattern, intent, entity in cases:
            with self.subTest(theme=theme):
                terms = [f"{entity}测试词{i}{pattern.split('|')[0]}" for i in range(3)]
                rules = rules_for(theme, label, pattern, intent, entity)
                result = build_candidates(
                    signals_for(terms), rules,
                    now_fn=lambda: "2026-11-30", candidate_schema=self.schema,
                )
                self.assertEqual(result["errors"], [])
                self.assertEqual(len(result["doc"]["candidates"]), 3)
                self.assertEqual(result["doc"]["theme"], theme)
                self.assertEqual(result["doc"]["collectedAt"], "2026-11-30")
                self.assertTrue(all(c["status"] == "candidate" for c in result["doc"]["candidates"]))
                self.assertTrue(all(c["intent"] == intent for c in result["doc"]["candidates"]))
                self.assertTrue(all(c["evidence"] == ["term", "source", "query"] for c in result["doc"]["candidates"]))

    def test_pure_entity_terms_are_dropped(self):
        rules = rules_for("flow-card", "申领入口在哪里", "哪里申领|申领入口", "location", "示例商品")
        result = build_candidates(signals_for(["示例商品示例商品"]), rules, candidate_schema=self.schema)
        self.assertEqual(result["doc"]["candidates"], [])
        self.assertEqual(result["stats"]["droppedPureEntity"], 1)

    def test_duplicate_term_source_pairs_are_dropped(self):
        rules = rules_for("flow-card", "申领入口在哪里", "哪里申领", "location", "示例商品")
        doc = signals_for(["示例商品哪里申领正规", "示例商品哪里申领正规"])
        result = build_candidates(doc, rules, candidate_schema=self.schema)
        self.assertEqual(len(result["doc"]["candidates"]), 1)

    def test_min_sources_filters_question_class(self):
        rules = rules_for("flow-card", "申领入口在哪里", "哪里申领|申领入口", "location", "示例商品")
        rules["filters"]["minSources"] = 2
        doc = signals_for(["示例商品哪里申领正规", "示例商品申领入口在哪"])
        result = build_candidates(doc, rules, candidate_schema=self.schema)
        self.assertEqual(result["doc"]["candidates"], [])
        self.assertEqual(result["stats"]["droppedMinSources"], 2)

    def test_intent_only_terms_do_not_become_candidates(self):
        rules = rules_for("flow-card", "申领入口在哪里", "哪里申领", "location", "示例商品")
        rules["intentPatterns"] = {"location": "正规|申领入口|哪里"}
        result = build_candidates(signals_for(["正规方案推荐"]), rules, candidate_schema=self.schema)
        self.assertEqual(result["doc"]["candidates"], [])
        self.assertEqual(result["stats"]["intentOnly"], 1)

    def test_invalid_intent_pattern_is_ignored(self):
        rules = rules_for("flow-card", "申领入口在哪里", "哪里申领", "flow-card-specific", "示例商品")
        result = build_candidates(signals_for(["示例商品哪里申领正规"]), rules, candidate_schema=self.schema)
        self.assertEqual(result["doc"]["candidates"], [])

    def test_bad_regex_does_not_crash(self):
        rules = rules_for("flow-card", "申领入口在哪里", "[", "location", "示例商品")
        result = build_candidates(signals_for(["示例商品哪里申领正规"]), rules, candidate_schema=self.schema)
        self.assertEqual(result["doc"]["candidates"], [])

    def test_output_always_passes_candidate_contract(self):
        rules = rules_for("flow-card", "申领入口在哪里、怎么判断正规", "哪里申领", "location", "示例商品")
        result = build_candidates(signals_for(["示例商品哪里申领正规"] * 3), rules, candidate_schema=self.schema)
        self.assertEqual(validate_candidate_contract(result["doc"], schema_doc=self.schema), [])


class TestGroupProposal(unittest.TestCase):
    def setUp(self):
        self.rules = rules_for("flow-card", "申领入口在哪里、怎么判断正规", "哪里申领", "location", "示例商品")

    def candidate(self, term, status="candidate", question=None, intent="location", matched=None, reason=None):
        row = {
            "term": term, "source": "baidu-suggest", "query": "申领",
            "candidateQuestion": question or "申领入口在哪里、怎么判断正规",
            "intent": intent, "confidence": 0.8,
            "evidence": ["term", "source", "query"], "status": status,
        }
        if matched:
            row["matchedConceptId"] = matched
        if reason:
            row["reason"] = reason
        return row

    def test_accepted_matching_existing_class_goes_to_grouped(self):
        doc = {"candidates": [
            self.candidate("词1", "accepted", matched="q-entry-legitimacy", reason="人工确认"),
            self.candidate("词2", "accepted", matched="q-entry-legitimacy", reason="人工确认"),
        ]}
        tree = {"concepts": [{"id": "q-entry-legitimacy"}]}
        result = group_proposal(doc, tree, self.rules, tree_schema=TREE_SCHEMA)
        self.assertEqual(result["newNodes"], [])
        self.assertEqual(result["grouped"]["q-entry-legitimacy"], ["词1", "词2"])

    def test_accepted_orphan_is_rejected_not_promoted(self):
        doc = {"candidates": [self.candidate("词1", "accepted", matched="q-nope", reason="人工确认")]}
        result = group_proposal(doc, {"concepts": []}, self.rules, tree_schema=TREE_SCHEMA)
        self.assertTrue(any(x["reason"] == "orphan-matched-concept-id" for x in result["rejected"]))
        self.assertEqual(result["newNodes"], [])

    def test_candidate_cluster_produces_question_concept(self):
        doc = {"candidates": [self.candidate(f"示例商品哪里申领正规{i}") for i in range(3)]}
        result = group_proposal(doc, {"concepts": []}, self.rules, tree_schema=TREE_SCHEMA)
        self.assertEqual(len(result["newNodes"]), 1)
        node = result["newNodes"][0]
        self.assertEqual(node["id"], "q-entry")
        self.assertEqual(node["id"], _concept_id("申领入口在哪里、怎么判断正规", "entry"))
        self.assertEqual(node["type"], "QuestionConcept")
        self.assertEqual(node["intent"], "location")
        self.assertEqual(len(node["keywords"]), 3)
        self.assertEqual(result["validationErrors"], [])

    def test_min_terms_gate(self):
        doc = {"candidates": [self.candidate(f"词{i}") for i in range(2)]}
        result = group_proposal(doc, {"concepts": []}, self.rules, tree_schema=TREE_SCHEMA)
        self.assertEqual(result["newNodes"], [])
        self.assertTrue(any(x["reason"] == "minTermsPerClass" for x in result["rejected"]))

    def test_max_new_classes_gate(self):
        rules = dict(self.rules)
        rules["questionClasses"] = [
            dict(self.rules["questionClasses"][0], id="entry-a", label="入口在哪里怎么判断", pattern="入口"),
            dict(self.rules["questionClasses"][0], id="entry-b", label="渠道在哪里怎么核实", pattern="渠道"),
        ]
        doc = {"candidates": [
            self.candidate(f"入口词{i}", question="入口在哪里怎么判断") for i in range(3)
        ] + [self.candidate(f"渠道词{i}", question="渠道在哪里怎么核实") for i in range(3)]}
        result = group_proposal(doc, {"concepts": []}, rules, tree_schema=TREE_SCHEMA)
        self.assertEqual(len(result["newNodes"]), 2)

    def test_contract_failure_rejects_whole_proposal_batch(self):
        strict = json.loads(json.dumps(TREE_SCHEMA))
        strict["definitions"]["QuestionConcept"]["properties"]["type"]["const"] = "NotAQuestion"
        doc = {"candidates": [self.candidate(f"词{i}") for i in range(3)]}
        result = group_proposal(doc, {"concepts": []}, self.rules, tree_schema=strict)
        self.assertEqual(result["newNodes"], [])
        self.assertTrue(result["validationErrors"])
        self.assertTrue(any(x["reason"] == "contract-validation-failed" for x in result["rejected"]))

    def test_rejected_candidates_never_enter_proposal(self):
        doc = {"candidates": [self.candidate(f"词{i}", "rejected") for i in range(5)]}
        result = group_proposal(doc, {"concepts": []}, self.rules, tree_schema=TREE_SCHEMA)
        self.assertEqual(result["grouped"], {})
        self.assertEqual(result["newNodes"], [])


class TestRunQuestionsAndCLI(unittest.TestCase):
    def test_run_questions_injected_docs_zero_write(self):
        rules = rules_for("flow-card", "申领入口在哪里、怎么判断正规", "哪里申领|申领入口|正规", "location", "示例商品")
        signals = signals_for(["示例商品哪里申领正规", "示例商品申领入口在哪", "正规申领渠道"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config" / "question-tree-rules.json").write_text(
                json.dumps(rules, ensure_ascii=False), encoding="utf-8"
            )
            before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            report = run_questions(
                root, signals_doc=signals, rules_doc=rules,
                now_fn=lambda: "2026-11-30",
                candidate_schema=CANDIDATE_SCHEMA, tree_schema=TREE_SCHEMA,
            )
            after = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            self.assertEqual(before, after)
            self.assertFalse(report["wrote"])
            self.assertEqual(report["candidates"], 3)
            self.assertEqual(report["newNodesCount"], 1)
            self.assertTrue(report["approvalRequired"])

    def test_run_questions_uses_disk_docs(self):
        rules = rules_for("flow-card", "申领入口在哪里、怎么判断正规", "哪里申领|申领入口|正规", "location", "示例商品")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for sub in ("config", "schemas", "data"):
                (root / sub).mkdir()
            (root / "config" / "question-tree-rules.json").write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
            (root / "data" / "signals.json").write_text(json.dumps(signals_for(["示例商品哪里申领正规", "示例商品申领入口在哪", "正规申领渠道"]), ensure_ascii=False), encoding="utf-8")
            (root / "schemas" / "question-tree-v1.json").write_text(json.dumps(TREE_SCHEMA, ensure_ascii=False), encoding="utf-8")
            (root / "schemas" / "question-candidates-v1.json").write_text(json.dumps(CANDIDATE_SCHEMA, ensure_ascii=False), encoding="utf-8")
            report = run_questions(root, now_fn=lambda: "2026-11-30")
            self.assertEqual(report["validationErrors"], [])
            self.assertEqual(report["candidates"], 3)
            self.assertEqual(report["newNodesCount"], 1)

    def test_cli_stage_dispatch(self):
        self.assertIn("questions", STAGES)
        with tempfile.TemporaryDirectory() as tmp:
            report = run_tree_stage("questions", Path(tmp), now_fn=lambda: "2026-11-30")
            self.assertEqual(report["stage"], "questions")
            self.assertTrue(report["skipped"])
            self.assertFalse(report["wrote"])

    def test_real_repo_applied_tree_is_idempotent_and_zero_write(self):
        """批次 3：问题树已写入后，真跑识别重复 ID、零提案、零写盘。"""
        if not (REPO / "data" / "signals.json").is_file():
            self.skipTest("骨架副本仓无 data/signals.json")
        rules = json.loads(
            (REPO / "config" / "question-tree-rules.json").read_text(encoding="utf-8")
        )
        self.assertEqual(rules["theme"], "flow-card")
        watched = ("data/signals.json", "data/tree.json")
        before = {name: (REPO / name).read_bytes() for name in watched}

        report = run_questions(REPO, now_fn=lambda: "2026-11-30")

        after = {name: (REPO / name).read_bytes() for name in watched}
        self.assertEqual(before, after)
        self.assertEqual(report["theme"], "flow-card")
        self.assertEqual(report["validationErrors"], [])
        self.assertGreaterEqual(report["candidates"], 300)
        self.assertEqual(report["newNodesCount"], 0)
        self.assertEqual(len(report["rejected"]), 9)
        self.assertTrue(all(x["reason"] == "duplicate-id" for x in report["rejected"]))
        self.assertFalse(report["approvalRequired"])
        self.assertFalse(report["wrote"])

    def test_real_rules_require_two_sources_per_class(self):
        """批次 2：每类问题至少跨两个采集来源，单源词不足以支撑提案。"""
        if not (REPO / "data" / "signals.json").is_file():
            self.skipTest("骨架副本仓无 data/signals.json")
        rules = json.loads(
            (REPO / "config" / "question-tree-rules.json").read_text(encoding="utf-8")
        )
        signals = json.loads((REPO / "data" / "signals.json").read_text(encoding="utf-8"))
        built = build_candidates(signals, rules, now_fn=lambda: "2026-11-30", root=REPO)
        self.assertEqual(built["errors"], [])
        by_question: dict[str, set] = {}
        for row in built["doc"]["candidates"]:
            by_question.setdefault(row["candidateQuestion"], set()).add(row["source"])
        self.assertEqual(len(by_question), 9)
        self.assertTrue(all(len(sources) >= 2 for sources in by_question.values()))


class TestQuestionTreeApply(unittest.TestCase):
    """批次 3：已审提案写入 tree.json、快照、幂等与旧写手护栏。"""

    def setUp(self):
        self.node = {
            "id": "q-entry-location", "type": "QuestionConcept",
            "prefLabel": "申领入口在哪里、怎么判断正规",
            "definition": "用户需要找到可信申领入口并判断渠道是否正规的问题类。",
            "intent": "location", "keywords": ["示例商品哪里申领正规"],
            "slug": "topic:entry",
        }
        self.report = {
            "stage": "questions", "theme": "flow-card",
            "newNodes": [dict(self.node)], "validationErrors": [],
        }

    def _root(self, tmp):
        root = Path(tmp)
        (root / "schemas").mkdir()
        (root / "data").mkdir()
        (root / "schemas" / "question-tree-v1.json").write_text(
            json.dumps(TREE_SCHEMA, ensure_ascii=False), encoding="utf-8"
        )
        (root / "data" / "tree.json").write_text(
            json.dumps({"schema": "tree/v1", "version": 0, "root": {"id": "n0", "children": []}, "nodes": []}, ensure_ascii=False),
            encoding="utf-8",
        )
        return root

    def test_apply_writes_snapshot_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp)
            first = apply_question_tree(root, self.report, now_fn=lambda: "2026-11-30")
            self.assertTrue(first["wrote"])
            self.assertEqual(first["reason"], "applied")
            self.assertTrue((root / first["snapshot"]).is_file())
            doc = json.loads((root / "data" / "tree.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["schema"], "question-tree/v1")
            self.assertEqual(doc["concepts"][0]["id"], "q-entry-location")
            self.assertEqual(doc["concepts"][0]["origin"], "auto-reviewed")

            second = apply_question_tree(root, self.report, now_fn=lambda: "2026-11-30")
            self.assertTrue(second["unchanged"])
            self.assertFalse(second["wrote"])

    def test_apply_rejects_invalid_proposal_without_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp)
            before = (root / "data" / "tree.json").read_bytes()
            bad = dict(self.node, body="不能进树的正文")
            report = dict(self.report, newNodes=[bad])
            result = apply_question_tree(root, report, now_fn=lambda: "2026-11-30")
            self.assertTrue(result["skipped"])
            self.assertEqual(result["reason"], "contract-validation-failed")
            self.assertTrue(result["validationErrors"])
            self.assertEqual((root / "data" / "tree.json").read_bytes(), before)

    def test_apply_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp)
            before = (root / "data" / "tree.json").read_bytes()
            result = apply_question_tree(root, self.report, now_fn=lambda: "2026-11-30", dry_run=True)
            self.assertEqual(result["reason"], "dry-run")
            self.assertFalse(result["wrote"])
            self.assertEqual((root / "data" / "tree.json").read_bytes(), before)

    def test_compat_view_and_legacy_writers_refuse_new_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp)
            doc = {"schema": "question-tree/v1", "version": 1, "theme": "flow-card",
                   "concepts": [dict(self.node)]}
            (root / "data" / "tree.json").write_text(
                json.dumps(doc, ensure_ascii=False), encoding="utf-8"
            )
            self.assertTrue(is_question_tree(doc))
            view = tree_nodes(doc)
            self.assertEqual(view[0]["label"], "申领入口在哪里、怎么判断正规")
            self.assertEqual(view[0]["coreQuestion"], view[0]["prefLabel"])

            before = (root / "data" / "tree.json").read_bytes()
            curated = build_curated_tree(
                root, rules_doc={"nodes": [{"id": "x", "label": "x", "pattern": "词"}], "parents": []},
                signals_doc=signals_for(["示例商品哪里申领正规"]), dry_run=True,
            )
            self.assertTrue(curated["skipped"])
            self.assertIn("question-tree/v1", curated["reason"])
            grown = run_grow_tree(root, tree_doc=doc, dry_run=True)
            self.assertTrue(grown["skipped"])
            self.assertIn("question-tree/v1", grown["reason"])
            self.assertEqual((root / "data" / "tree.json").read_bytes(), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
