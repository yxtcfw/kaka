"""M2 接入层单测：prompt 结构 / adapter 字段白名单与降级 / grow 真模型提案 /
硬约束仍由 grow 拒绝非法提案 / 门禁零模型调用。

全部临时 root + 注入 suggest_fn / fetch_fn / env，零网络、不写真实仓库。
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

from models import (FORBIDDEN, build_grow_prompt, make_suggest_fn,  # noqa: E402
                    normalize_suggestion)
from tree import empty_tree, run_grow_tree  # noqa: E402
from tree.cli import run_tree_stage  # noqa: E402


def _tree_doc():
    doc = empty_tree()
    doc["root"].update({"label": "根", "topic": "根主题"})
    doc["nodes"].append({
        "id": "n1", "label": "申领入口", "topic": "申领入口主题",
        "parent": "n0", "children": [], "keywords": ["申领"], "origin": "manual",
    })
    doc["root"]["children"] = ["n1"]
    return doc


def _signals(terms, *, count=None, sources=3):
    return {
        "schema": "signals/v1",
        "items": [{"term": t, "source": f"s{i % sources}", "collectedAt": "2026-11-29T00:00:00Z"}
                  for i, t in enumerate(terms)],
    }


def _rules():
    # 放宽三道门禁以进入调用段：其余用例测门禁时另设严格值
    return {
        "schema": "rules/signals-tree/v1",
        "signals": {"signalsMin": 1, "signalsSourcesMin": 1, "signalsNewRateMax": 1.1},
        "growThreshold": {"minUncoveredTerms": 1, "minUnmappedTerms": 1,
                          "requireSignalsPassed": True},
        "maxNodes": 24, "maxDepth": 3, "maxNewNodesPerRun": 3,
        "maxKeywordsPerNode": 30, "minTermsPerNode": 2,
        "mapping": {}, "autoNodePatterns": {}, "stopWords": [],
        "minTermLength": 2, "maxTermLength": 20,
    }


class _TmpRoot:
    def __enter__(self):
        self.d = tempfile.TemporaryDirectory()
        self.root = Path(self.d.name)
        (self.root / "config").mkdir(exist_ok=True)
        (self.root / "data").mkdir(exist_ok=True)
        (self.root / "config" / "signals-tree.json").write_text(
            json.dumps(_rules(), ensure_ascii=False), encoding="utf-8")
        (self.root / "data" / "tree.json").write_text(
            json.dumps(_tree_doc(), ensure_ascii=False), encoding="utf-8")
        (self.root / "data" / "signals.json").write_text(
            json.dumps(_signals(["基础费多少", "副卡申领", "流量不够", "到期价格", "限制地区", "年龄限制"]),
                       ensure_ascii=False), encoding="utf-8")
        return self.root

    def __exit__(self, *_e):
        self.d.cleanup()


class TestPrompt(unittest.TestCase):
    def test_messages_structure(self):
        msgs = build_grow_prompt(["基础费多少", "副卡申领"], _rules(), _tree_doc(),
                                 {"parentIds": ["n0", "n1"], "nodeSummary": [],
                                  "minTermsPerNode": 2})
        self.assertEqual([m["role"] for m in msgs], ["system", "user"])
        self.assertIn("grouped", msgs[0]["content"])
        self.assertIn("newNodes", msgs[0]["content"])
        payload = json.loads(msgs[1]["content"].split("\n", 1)[1])
        self.assertEqual(payload["terms"], ["基础费多少", "副卡申领"])
        self.assertIn("n0", payload["candidateParentIds"])

    def test_terms_dedupe_and_truncate(self):
        terms = ["基础费多少"] * 5 + ["副卡申领"]
        msgs = build_grow_prompt(terms, {}, _tree_doc(), {"parentIds": ["n0"]})
        payload = json.loads(msgs[1]["content"].split("\n", 1)[1])
        self.assertEqual(payload["terms"], ["基础费多少", "副卡申领"])

    def test_forbidden_fields_spelled_out(self):
        msgs = build_grow_prompt([], {}, _tree_doc(), {})
        for field in ("questionId", "author", "url", "origin"):
            self.assertIn(field, msgs[0]["content"])


class TestNormalize(unittest.TestCase):
    def test_drops_script_fields(self):
        out = normalize_suggestion({
            "grouped": {"n1": ["基础费"]},
            "newNodes": [{"label": "价格", "parent": "n0", "topic": "t",
                          "keywords": ["基础费"], "id": "evil", "questionId": "x",
                          "author": "evil", "url": "http://evil"}],
            "note": "ok", "byline": "evil",
        })
        blob = json.dumps(out, ensure_ascii=False)
        for f in FORBIDDEN:
            self.assertNotIn(f'"{f}"', blob)
        self.assertEqual(out["newNodes"][0]["label"], "价格")

    def test_missing_parent_dropped(self):
        out = normalize_suggestion({
            "newNodes": [{"label": "A"}, {"label": "B", "parent": "n0"}],
        })
        self.assertEqual(len(out["newNodes"]), 1)
        self.assertEqual(out["newNodes"][0]["label"], "B")

    def test_non_dict_raises(self):
        with self.assertRaises(Exception):
            normalize_suggestion("not json")

    def test_prefix_note(self):
        out = normalize_suggestion({"note": "原因"}, note_prefix="model:openrouter fp:1234abcd")
        self.assertIn("model:openrouter", out["note"])


class TestAdapterFallback(unittest.TestCase):
    def test_no_key_falls_back_not_none(self):
        with _TmpRoot() as root:
            fn = make_suggest_fn(
                {"defaultProvider": "openrouter", "providers": [
                    {"id": "openrouter", "enabled": True, "requiresKey": True,
                     "keysEnv": "NO_SUCH_KEY", "models": ["openrouter/free"]}]},
                root=root, env={}, dry_run=True,
            )
            result = fn(["基础费多少", "副卡申领"], _rules(), _tree_doc(),
                        {"parentIds": ["n0", "n1"], "minTermsPerNode": 2, "maxNewNodes": 1})
            self.assertIsInstance(result, dict)
            self.assertIn("回退", result["note"])
            self.assertTrue(set(result) <= {"grouped", "newNodes", "note"})

    def test_on_result_only_fingerprint(self):
        meta_seen = []
        with _TmpRoot() as root:
            fn = make_suggest_fn(
                {"providers": [{"id": "mock", "enabled": True, "requiresKey": False,
                                "models": ["mock-deterministic"]}]},
                root=root, env={}, dry_run=True, on_result=meta_seen.append,
            )
            fn(["基础费多少"], _rules(), _tree_doc(),
               {"parentIds": ["n0"], "minTermsPerNode": 2, "maxNewNodes": 1})
            self.assertEqual(len(meta_seen), 1)
            self.assertNotIn("secret", json.dumps(meta_seen))
            self.assertIsNone(meta_seen[0]["usedKeyFingerprint"])


class TestGrowIntegration(unittest.TestCase):
    def test_model_suggestion_produces_proposal(self):
        # 注入 suggest_fn 模拟模型产出合法提案；grow 的硬约束仍生效
        calls = []

        def fake_suggest(terms, rules, tree, opts):
            calls.append(terms)
            return {
                "grouped": {"n1": ["基础费多少"]},
                "newNodes": [{"label": "到期价格", "parent": "n0",
                              "topic": "价格", "keywords": ["到期价格", "额外价格"]}],
                "note": "model fake",
            }

        with _TmpRoot() as root:
            report = run_grow_tree(root, suggest_fn=fake_suggest, dry_run=True)
            self.assertFalse(report["skipped"])
            self.assertEqual(report["modelCalls"], 1)
            self.assertGreaterEqual(report["proposedNodes"], 1)
            self.assertEqual(len(calls), 1)

    def test_grow_rejects_invalid_parent_from_model(self):
        def fake_suggest(terms, rules, tree, opts):
            return {"grouped": {}, "newNodes": [
                {"label": "非法父节点", "parent": "n999", "keywords": ["词"]},
                {"label": "合法节点", "parent": "n0", "keywords": ["词2"]},
            ], "note": ""}

        with _TmpRoot() as root:
            report = run_grow_tree(root, suggest_fn=fake_suggest, dry_run=True)
            rejected = [r["reason"] for r in report["rejectedNodes"]]
            self.assertIn("invalid-parent", rejected)
            self.assertEqual(report["proposedNodes"], 1)

    def test_gate_rejects_before_model_called(self):
        calls = []

        def fake_suggest(terms, rules, tree, opts):
            calls.append(1)
            return {"grouped": {}, "newNodes": [], "note": ""}

        with _TmpRoot() as root:
            # 严格阈值：uncovered/unmapped 都达不到
            strict = _rules()
            strict["growThreshold"] = {"minUncoveredTerms": 999, "minUnmappedTerms": 999,
                                       "requireSignalsPassed": True}
            # 两个门禁字段均为 999，词数远达不到，先于模型调用跳过
            report = run_grow_tree(root, rules_doc=strict, suggest_fn=fake_suggest, dry_run=True)
            self.assertTrue(report["skipped"])
            self.assertEqual(report["modelCalls"], 0)
            self.assertEqual(calls, [])

    def test_cli_provider_wires_adapter(self):
        with _TmpRoot() as root:
            (root / "config" / "model.config.json").write_text(json.dumps({
                "defaultProvider": "mock",
                "providers": [{"id": "mock", "enabled": True, "requiresKey": False,
                               "models": ["mock-deterministic"]}],
            }, ensure_ascii=False), encoding="utf-8")
            report = run_tree_stage("grow", root, provider="mock", dry_run=True)
            self.assertFalse(report["skipped"])
            self.assertEqual(report["modelCalls"], 1)


if __name__ == "__main__":
    unittest.main()
