"""文章创作闭环单测（N6）：Fact Sheet / 命题卡 / 质量门禁 / 人工稿保护 / prompt 调研声明 / dry-run。

全部零网络（fetch_fn 注入）、零写真实仓库（临时 root）。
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

import articles  # noqa: E402


class Resp:
    def __init__(self, payload):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._raw


BRIEF_JSON = {
    "reader_situation": "想办资费卡的人",
    "core_question": "办之前要核对什么？",
    "one_sentence_answer": "先核对月租与限制",
    "scope_boundary": "只谈有 nav 详情页支撑的要点",
    "must_cover": ["办理条件", "套外资费"],
    "must_avoid": ["编造评价"],
    "intent": "problem",
    "parent_title": "根",
}

ARTICLE_JSON = {
    "titleCandidates": ["月租29元适合谁？"],
    "intro": [
        {"title": "处境", "text": "29元/月含100GB，办理条件要求18周岁以上。"},
        {"title": "差异", "text": "不同于旧方案，套外资费需要单独核对。"},
        {"title": "判断", "text": "适合预算固定、能接受核对限制的人。"},
        {"title": "限制", "text": "办理条件与套外资费都应以页面原文为准。"},
    ],
    "cardDesc": "月租与套外资费核对要点。",
    "claims": [{"text": "29元/月", "navIds": ["nav-1"]}],
}


def fake_fetch(messages_by_call=None):
    """按 system prompt 判定返回命题卡或文章 JSON，记录请求次数。"""
    calls = []

    def fetch(req, timeout=None):
        payload = json.loads(req.data.decode("utf-8"))
        system = payload["messages"][0]["content"]
        calls.append(payload)
        content = BRIEF_JSON if "命题卡" in system else ARTICLE_JSON
        return Resp({"choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}],
                     "model": "fake-model", "usage": {}})

    return fetch, calls


def model_config():
    return {
        "defaultProvider": "openrouter", "cooldownSec": 0, "maxCallsPerRun": 4,
        "providers": [{
            "id": "openrouter", "enabled": True, "requiresKey": True,
            "keysEnv": "ARTICLE_TEST_KEY", "baseUrl": "https://example.invalid/v1",
            "models": ["fake-model"], "jsonMode": True,
        }],
    }


def sample_docs():
    """N5：无 sources_doc，nav 详情页正文字段改 body。"""
    return {
        "tree_doc": {"schema": "tree/v1", "version": 1,
                     "root": {"id": "n0", "label": "根", "topic": "根", "children": ["n1"]},
                     "nodes": [{"id": "n1", "label": "资费", "topic": "资费", "slug": "topic:pricing",
                                "parent": "n0", "children": [], "keywords": ["月租", "流量"],
                                "origin": "curated"}]},
        "nav_doc": {"items": [{"navId": "nav-1", "title": "入口A", "category": "资费",
                               "url": "https://a.example", "specs": {},
                               "nodeTags": ["topic:pricing"]}]},
        "details_doc": {"pages": [{"navId": "nav-1", "title": "入口A明细",
                                   "body": "月租费用：29元/月\n通用流量：100GB\n年龄要求：18周岁\n首充要求：无\n超出资费：按页面说明",
                                   "intro": [], "outbound": "https://a.example"}]},
    }


def light_cfg():
    return {
        "enabled": True, "maxRewrites": 0, "fuzzyWords": [], "maxFuzzyHits": 0,
        "bannedMetaPhrases": [], "minFactValuesInBody": 0,
        "density": {"windowChars": 300, "minConcretePerWindow": 1,
                    "concretePatterns": [r"\d"]},
        "numberAlignment": {"enabled": True,
                            "pattern": r"\d+(?:\.\d+)?\s*(?:元|G|GB|个月|周岁|分钟|条|%)",
                            "allowedNumbers": [], "maxUnmatched": 0},
        "excludedNumberWords": ["5G"],
        "requireJudgement": False, "judgementWords": [], "parallelListPatterns": [],
    }


class FactSheetTests(unittest.TestCase):
    def test_fact_sheet_only_from_nav_details_body(self):
        docs = sample_docs()
        sheet = articles.build_fact_sheet(docs["details_doc"], docs["nav_doc"])
        self.assertEqual(sheet["schema"], "fact-sheet/v1")
        self.assertEqual(sheet["factLayer"], "nav-details")
        values = [f["value"] for f in sheet["facts"]]
        self.assertIn("29元/月", values)
        for fact in sheet["facts"]:
            self.assertNotIn("grade", fact)
            self.assertNotIn("sourceId", fact)

    def test_fact_sheet_empty_without_nav_details(self):
        docs = sample_docs()
        sheet = articles.build_fact_sheet({"pages": []}, docs["nav_doc"])
        self.assertEqual(sheet["facts"], [])

    def test_rank_skips_empty_body_page(self):
        docs = sample_docs()
        docs["details_doc"]["pages"][0]["body"] = ""
        ranked = articles.rank_nav_pages_for_node(
            docs["tree_doc"]["nodes"][0], docs["nav_doc"], docs["details_doc"])
        self.assertEqual(ranked, [])

    def test_material_pack_has_no_user_quotes(self):
        docs = sample_docs()
        sheet = articles.build_fact_sheet(docs["details_doc"], docs["nav_doc"])
        ranked = articles.rank_nav_pages_for_node(
            docs["tree_doc"]["nodes"][0], docs["nav_doc"], docs["details_doc"])
        pack = articles.build_material_pack(docs["tree_doc"]["nodes"][0], ranked, sheet)
        self.assertEqual(pack["userQuotes"], [])
        self.assertGreaterEqual(len(pack["comparisons"]), 1)
        self.assertIsNotNone(pack.get("pitfall"))
        self.assertIsNotNone(pack.get("surprisingNumber"))

    def test_digest_has_nav_id_no_grade(self):
        facts = [{"field": "monthly_fee", "navId": "nav-1", "value": "29元"}]
        text = articles.fact_sheet_digest(facts, {})
        self.assertIn("nav-1", text)
        self.assertNotIn("L3", text)
        self.assertNotIn("据平台整理约为", text)


class BriefTests(unittest.TestCase):
    def test_deterministic_brief_has_no_fee_digits(self):
        brief = articles.deterministic_brief({"label": "资费", "topic": "资费"})
        blob = json.dumps(brief, ensure_ascii=False)
        self.assertNotRegex(blob, r"\d+\s*(?:元|G|个月)")

    def test_normalize_brief_rejects_fee_digits(self):
        fallback = articles.deterministic_brief({"label": "资费"})
        out = articles.normalize_brief({"core_question": "29元怎么选？", "intent": "guide"}, fallback)
        self.assertEqual(out["core_question"], fallback["core_question"])
        self.assertEqual(out["intent"], "guide")

    def test_prompt_uses_nav_titles(self):
        messages = articles.build_brief_prompt({"topic": "资费", "navTitles": ["入口A"]})
        self.assertIn("入口A", messages[1]["content"])
        self.assertNotIn("{navTitles}", messages[1]["content"])


class QualityTests(unittest.TestCase):
    def test_number_must_match_nav_facts(self):
        result = articles.check_content_quality({
            "body": "29元/月更适合，另外还有100GB。",
            "facts": [{"value": "29元/月"}], "cfg": light_cfg(),
        })
        self.assertFalse(result["ok"])
        self.assertIn("number-alignment", [f["gate"] for f in result["failures"]])

    def test_research_number_is_rejected(self):
        """模型自行调研产出的数字不在 nav 事实层时仍被拦。"""
        result = articles.check_content_quality({
            "body": "检索显示888元月租更划算。",
            "facts": [{"value": "29元"}], "cfg": light_cfg(),
        })
        self.assertIn("number-alignment", [f["gate"] for f in result["failures"]])

    def test_generation_words_are_not_numbers(self):
        result = articles.check_content_quality({
            "body": "5G 网络下 29元月租适合固定预算。",
            "facts": [{"value": "29元"}], "cfg": light_cfg(),
        })
        self.assertTrue(result["ok"], result["failures"])

    def test_fuzzy_and_must_cover(self):
        cfg = light_cfg()
        cfg["fuzzyWords"] = ["通常"]
        result = articles.check_content_quality({
            "body": "通常都可以，办理条件已注明。",
            "brief": {"must_cover": ["办理条件", "套外资费"]}, "facts": [], "cfg": cfg,
        })
        gates = [f["gate"] for f in result["failures"]]
        self.assertIn("fuzzy", gates)
        self.assertIn("must-cover", gates)

    def test_no_l3_gate_exists(self):
        result = articles.check_content_quality({
            "body": "29元只在部分入口出现。",
            "facts": [{"value": "29元", "grade": "L3", "not_for": ["price"]}], "cfg": light_cfg(),
        })
        self.assertNotIn("grade-consistency", [f["gate"] for f in result["failures"]])

    def test_quality_failure_banned_title(self):
        reason = articles.quality_failure({"title": "auto-abc", "body": "正文"},
                                          {"bannedTitlePatterns": ["^auto-"]})
        self.assertEqual(reason, "banned-title")

    def test_normalize_bundle_drops_script_fields_and_illegal_nav_ids(self):
        base = {"id": "article-n1", "navIds": ["nav-1"], "title": "标题"}
        out = articles.normalize_bundle({
            "intro": [{"title": "段", "text": "正文"}], "cardDesc": "描述",
            "id": "evil", "author": "evil", "url": "https://evil",
            "claims": [{"text": "29元", "navIds": ["evil"]}],
        }, base)
        blob = json.dumps(out, ensure_ascii=False)
        for word in ("evil", "author", "url"):
            self.assertNotIn(word, blob)
        self.assertEqual(out["claims"], [])


class PromptInputTests(unittest.TestCase):
    def test_input_placeholders_filled(self):
        ctx = {"treeContext": "当前节点：资费", "brief": {"core_question": "怎么选？"},
               "navDigest": "月租费用：29元/月",
               "title": "资费", "cardDesc": "描述", "navIds": ["nav-1"]}
        messages = articles.build_article_prompt(ctx, articles.DEFAULT_ARTICLE_CONFIG)
        user = messages[1]["content"]
        for token in ("当前节点：资费", "月租费用：29元/月", "平实"):
            self.assertIn(token, user)
        self.assertNotIn("{researchNotes}", user)
        self.assertNotIn("{treeContext}", user)

    def test_research_declared_in_prompt_with_skip_semantics(self):
        """调研由 prompt 声明：有能力可自行补充，无能力跳过，不得伪造来源。"""
        messages = articles.build_article_prompt({}, articles.DEFAULT_ARTICLE_CONFIG)
        system = messages[0]["content"]
        self.assertIn("调研由你自己判断", system)
        self.assertIn("若不具备", system)
        self.assertIn("不得编造来源", system)
        self.assertIn("不进事实层", system)
        self.assertNotIn("{researchNotes}", json.dumps(messages, ensure_ascii=False))

    def test_config_prompt_matches_default(self):
        """配置文件 prompt 与默认契约同步：无 researchNotes 占位符、版本 article-v6。"""
        cfg = articles.load_article_config(REPO)
        blob = json.dumps(cfg, ensure_ascii=False)
        self.assertNotIn("{researchNotes}", blob)
        self.assertEqual(cfg.get("promptVersion"), "article-v6")
        self.assertIn("若不具备", cfg.get("system", ""))


class RunTests(unittest.TestCase):
    def test_nav_gate_skips_without_model(self):
        docs = sample_docs()
        docs["details_doc"] = {"pages": []}
        calls = []
        report = articles.run_write_articles(
            ".", provider="mock", dry_run=True, on_result=calls.append,
            env={}, **docs,
        )
        self.assertTrue(report["skipped"])
        self.assertIn("nav-details", report["reason"])
        self.assertEqual(report["modelCalls"], 0)
        self.assertEqual(calls, [])

    def test_no_sources_doc_still_produces(self):
        """N5 核心：没有 sources.json 也能产稿。"""
        docs = sample_docs()
        fetch, _ = fake_fetch()
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True,
            env={"ARTICLE_TEST_KEY": "sk-test"}, fetch_fn=fetch,
            model_config=model_config(), quality_cfg=light_cfg(),
            brief_cfg={"overrides": {"n1": BRIEF_JSON}}, **docs,
        )
        self.assertFalse(report["skipped"])
        self.assertEqual(len(report["generated"]), 1)

    def test_manual_article_never_overwritten(self):
        docs = sample_docs()
        docs["articles_doc"] = {"articles": [{"id": "article-n1", "nodeId": "n1",
                                              "title": "人工稿", "body": "人工正文", "origin": "manual"}]}
        fetch, _ = fake_fetch()
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True, env={"ARTICLE_TEST_KEY": "sk-test"},
            fetch_fn=fetch, model_config=model_config(), **docs,
        )
        self.assertEqual(report["skippedProtected"], ["n1"])
        self.assertEqual(report["generated"], [])
        self.assertEqual(report["articleCount"], 1)

    def test_success_writes_article_with_nav_ids(self):
        docs = sample_docs()
        fetch, calls = fake_fetch()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "config").mkdir()
            (root / "data").mkdir()
            (root / "reports").mkdir()
            report = articles.run_write_articles(
                root, provider="openrouter", dry_run=False,
                env={"ARTICLE_TEST_KEY": "sk-test"}, fetch_fn=fetch,
                model_config=model_config(), quality_cfg=light_cfg(),
                rules={"protectedOrigins": ["manual"]},
                brief_cfg={"overrides": {"n1": BRIEF_JSON}},
                **docs,
            )
            self.assertFalse(report["skipped"])
            self.assertEqual(len(report["generated"]), 1)
            self.assertGreaterEqual(report["modelCalls"], 1)
            self.assertTrue((root / "data" / "articles.json").is_file())
            self.assertTrue((root / "reports" / "write-articles.json").is_file())
            saved = json.loads((root / "data" / "articles.json").read_text(encoding="utf-8"))
            article = saved["articles"][0]
            self.assertEqual(article["origin"], "auto")
            self.assertEqual(article["navIds"], ["nav-1"])
            self.assertNotIn("sourceId", article)
            self.assertNotIn("citationIds", article)
            self.assertNotIn("参考信源", article["body"])
            self.assertIn("29元/月", article["body"])
            self.assertGreaterEqual(len(calls), 1)

    def test_dry_run_never_writes(self):
        docs = sample_docs()
        fetch, _ = fake_fetch()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "config").mkdir()
            (root / "data").mkdir()
            before = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            articles.run_write_articles(
                root, provider="openrouter", dry_run=True,
                env={"ARTICLE_TEST_KEY": "sk-test"}, fetch_fn=fetch,
                model_config=model_config(), quality_cfg=light_cfg(),
                brief_cfg={"overrides": {"n1": BRIEF_JSON}}, **docs,
            )
            after = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            self.assertEqual(before, after)

    def test_fact_layer_scoped_to_selected_nav_only(self):
        """集成：当前节点命中 5 条 nav，事实层只收口到选题选中的前 3 篇。

        5 条均带同一 slug 且含可对齐的事实数字，确保任意 3 条组合都能产稿；
        收口证据落在文章的 navIds 严格等于 selected、navDetails 子集于 selected，
        而非全量 5 条。这正是 run.py「facts/citations 共用 selected 集合」的直接结果。
        """
        docs = sample_docs()
        items, pages = [], []
        body_ok = "月租费用：29元/月\n通用流量：100GB\n年龄要求：18周岁\n首充要求：无\n超出资费：按页面说明"
        for i in range(1, 6):
            nid = f"nav-{i}"
            items.append({"navId": nid, "title": f"入口{i}", "category": "资费",
                          "url": f"https://{i}.example", "specs": {},
                          "nodeTags": ["topic:pricing"]})
            pages.append({"navId": nid, "title": f"入口{i}明细", "body": body_ok,
                          "intro": [], "outbound": f"https://{i}.example"})
        docs["nav_doc"] = {"items": items}
        docs["details_doc"] = {"pages": pages}
        fetch, _ = fake_fetch()
        selection_cfg = {"mode": "top3", "count": 3, "seed": "integration-seed"}
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for d in ("config", "data", "reports"):
                (root / d).mkdir()
            report = articles.run_write_articles(
                root, provider="openrouter", dry_run=False,
                env={"ARTICLE_TEST_KEY": "sk-test"}, fetch_fn=fetch,
                model_config=model_config(), quality_cfg=light_cfg(),
                rules={"protectedOrigins": ["manual"]},
                brief_cfg={"overrides": {"n1": BRIEF_JSON}},
                selection_cfg=selection_cfg, **docs,
            )
            # 选题：5 条候选只取 3 条
            sel = report["selection"]["nodes"][0]
            self.assertEqual(sel["slug"], "topic:pricing")
            self.assertEqual(sel["candidateCount"], 5)
            self.assertEqual(len(sel["selected"]), 3)
            selected = set(sel["selected"])
            self.assertTrue(selected <= {f"nav-{i}" for i in range(1, 6)})

            # 生成成功且事实引用严格限定在选中集合
            self.assertFalse(report["skipped"])
            self.assertEqual(len(report["generated"]), 1)
            saved = json.loads((root / "data" / "articles.json").read_text(encoding="utf-8"))
            article = saved["articles"][0]
            self.assertEqual(set(article["navIds"]), selected)
            detail_ids = {p.get("navId") for p in article["navDetails"]}
            self.assertTrue(detail_ids and detail_ids <= selected)
            # facts 与 navIds 共用 selected 集合过滤，number-alignment 门禁保证
            # 正文数字只能来自选中 nav 的事实层，文章生成成功即证明收口生效。


if __name__ == "__main__":
    unittest.main()
