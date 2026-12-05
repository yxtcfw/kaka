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
from articles.facts import DEFAULT_FACT_CONFIG, specs_from_tags  # noqa: E402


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
    "reader_situation": "想办价格卡的人",
    "core_question": "办之前要核对什么？",
    "one_sentence_answer": "先核对基础费与限制",
    "scope_boundary": "只谈有 nav 详情页支撑的要点",
    "must_cover": ["申领条件", "额外价格"],
    "must_avoid": ["编造评价"],
    "intent": "problem",
    "parent_title": "根",
}

ARTICLE_JSON = {
    "titleCandidates": ["基础费29元适合谁？"],
    "intro": [
        {"title": "处境", "text": "29元/月含100GB，申领条件与首次预付、适用条件要求18周岁以上。"},
        {"title": "差异", "text": "不同于旧方案，流量构成与到期价格、费用构成需要单独核对。"},
        {"title": "判断", "text": "适合预算固定、能接受适用限制与限制说明的人。"},
        {"title": "限制", "text": "额外价格与止损办法、异常与补救都应以页面原文为准。"},
    ],
    "cardDesc": "基础费与额外价格核对要点。",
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
                     "nodes": [{"id": "n1", "label": "价格", "topic": "价格", "slug": "topic:pricing",
                                "parent": "n0", "children": [], "keywords": ["基础费", "流量"],
                                "origin": "curated"}]},
        "nav_doc": {"items": [{"navId": "nav-1", "title": "入口A",
                               "url": "https://a.example",
                               "tags": ["价格", "topic:pricing", "29元/月", "100GB通用"]}]},
        "details_doc": {"pages": [{"navId": "nav-1", "title": "入口A明细",
                                   "body": "基础费费用：29元/月\n通用额度：100GB\n年龄要求：18周岁\n首次预付要求：无\n超出价格：按页面说明",
                                   "intro": [], "outbound": "https://a.example"}]},
    }


def test_fact_cfg():
    """测试用领域事实配置：字段映射由调用方注入，骨架默认不含行业词。"""
    return {
        "schema": "fact-sheet/v1",
        "fields": {
            "monthly_fee": {"keys": ["基础费费用", "nowPrice"], "label": "基础费"},
            "general_data": {"keys": ["通用额度"], "label": "通用额度"},
            "activation_fee": {"keys": ["首次预付要求"], "label": "首次预付要求"},
            "age_range": {"keys": ["年龄要求"], "label": "年龄要求"},
            "overage_rate": {"keys": ["超出价格"], "label": "超出价格"},
        },
        "comparisonCards": 3, "navPagesPerNode": 3, "minFactsPerNode": 0,
        "maxFactChars": 240, "pitfallKeys": ["首次预付要求"],
        "surprisingKeys": ["超出价格"], "tagPatterns": [],
    }


def light_cfg():
    return {
        "enabled": True, "maxRewrites": 0, "fuzzyWords": [], "maxFuzzyHits": 0,
        "bannedMetaPhrases": [], "minFactValuesInBody": 0,
        "density": {"windowChars": 300, "minConcretePerWindow": 1,
                    "concretePatterns": [r"\d"]},
        "numberAlignment": {"enabled": True,
                            "pattern": r"\d+(?:\.\d+)?\s*(?:元|GB|G|个月|周岁|分钟|条|%)",
                            "allowedNumbers": [], "maxUnmatched": 0},
        "excludedNumberWords": ["5G"],
        "requireJudgement": False, "judgementWords": [], "parallelListPatterns": [],
    }


def loose_rules():
    """旧语义测试用：关闭新增的只新增/素材/字数/配额约束。"""
    return {
        "newOnly": False,
        "dailyLimit": 0,
        "creationGate": {"requireMaterial": False, "minBodyChars": 0},
        "noNavPolicy": {"allowGeneral": True, "bannedPatterns": [],
                        "excludedNumberWords": []},
    }


def multi_node_docs():
    """轮转测试用：5 个节点 + 各自命中的 nav 详情正文。"""
    nodes = [{"id": f"n{i}", "label": f"节点{i}", "topic": f"节点{i}",
              "slug": f"topic:t{i}", "parent": "n0", "children": [], "keywords": []}
             for i in range(1, 6)]
    tree = {"schema": "tree/v1", "version": 1, "root": {"id": "n0"}, "nodes": nodes}
    nav = {"items": [{"navId": f"nav-{i}", "title": f"入口{i}",
                      "url": f"https://{i}.example", "tags": [f"topic:t{i}"]}
                     for i in range(1, 6)]}
    details = {"pages": [{"navId": f"nav-{i}", "title": f"明细{i}",
                          "body": "基础费费用：29元/月\n通用额度：100GB\n年龄要求：18周岁", "intro": []}
                         for i in range(1, 6)]}
    return tree, nav, details


class FactSheetTests(unittest.TestCase):
    def test_fact_sheet_only_from_nav_details_body(self):
        docs = sample_docs()
        sheet = articles.build_fact_sheet(docs["details_doc"], docs["nav_doc"], test_fact_cfg())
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

    def test_fact_sheet_merges_structured_key_facts(self):
        docs = sample_docs()
        cfg = test_fact_cfg()
        cfg["structuredFields"] = {"monthlyFee": "月租", "generalFlow": "通用流量",
                                   "firstCharge": "首充"}
        key_doc = {"items": [{"navId": "nav-1", "title": "明细1",
                              "monthlyFee": "29", "generalFlow": "100",
                              "firstCharge": "100元"}]}
        sheet = articles.build_fact_sheet(docs["details_doc"], docs["nav_doc"], cfg, key_doc)
        self.assertIn("key-facts", sheet["factSources"])
        self.assertEqual(sheet["keyFactCount"], 3)
        structured = [f for f in sheet["facts"] if f.get("source") == "key-facts"]
        self.assertEqual({f["field"] for f in structured},
                         {"monthlyFee", "generalFlow", "firstCharge"})
        values = [f["value"] for f in structured]
        self.assertIn("29元/月", values)
        self.assertIn("100GB", values)
        self.assertIn("[结构化]", articles.fact_sheet_digest(structured, {}))

    def test_rank_skips_empty_body_page(self):
        docs = sample_docs()
        docs["details_doc"]["pages"][0]["body"] = ""
        ranked = articles.rank_nav_pages_for_node(
            docs["tree_doc"]["nodes"][0], docs["nav_doc"], docs["details_doc"])
        self.assertEqual(ranked, [])

    def test_material_pack_has_no_user_quotes(self):
        docs = sample_docs()
        cfg = test_fact_cfg()
        sheet = articles.build_fact_sheet(docs["details_doc"], docs["nav_doc"], cfg)
        ranked = articles.rank_nav_pages_for_node(
            docs["tree_doc"]["nodes"][0], docs["nav_doc"], docs["details_doc"])
        pack = articles.build_material_pack(docs["tree_doc"]["nodes"][0], ranked, sheet, cfg)
        self.assertEqual(pack["userQuotes"], [])
        self.assertGreaterEqual(len(pack["comparisons"]), 1)
        self.assertIsNotNone(pack.get("pitfall"))
        self.assertIsNotNone(pack.get("surprisingNumber"))

    def test_numeric_facts_cover_all_body_numbers(self):
        docs = sample_docs()
        ranked = articles.rank_nav_pages_for_node(
            docs["tree_doc"]["nodes"][0], docs["nav_doc"], docs["details_doc"])
        numeric = articles.numeric_facts_from_pages(ranked)
        values = [f["value"] for f in numeric]
        for token in ("29元", "100GB", "18周岁"):
            self.assertIn(token, values)
        for fact in numeric:
            self.assertEqual(fact["navId"], "nav-1")
            self.assertEqual(fact["field"], "numeric_quote")

    def test_digest_has_nav_id_no_grade(self):
        facts = [{"field": "monthly_fee", "navId": "nav-1", "value": "29元"}]
        text = articles.fact_sheet_digest(facts, {})
        self.assertIn("nav-1", text)
        self.assertNotIn("L3", text)
        self.assertNotIn("据平台整理约为", text)


class BriefTests(unittest.TestCase):
    def test_skeleton_defaults_carry_no_topic_words(self):
        """骨架默认 prompt 与确定性模板不得含示例商品行业词面。"""
        industry = ("示例商品", "申领入口", "首次预付", "额外价格", "甲网", "乙网")
        for cfg in (articles.DEFAULT_ARTICLE_CONFIG, articles.DEFAULT_BRIEF_CONFIG,
                    DEFAULT_FACT_CONFIG):
            blob = json.dumps(cfg, ensure_ascii=False)
            try:
                blob = blob + json.dumps(articles.deterministic_brief({}, cfg), ensure_ascii=False)
            except (TypeError, ValueError):
                pass
            for word in industry:
                self.assertNotIn(word, blob, f"{word} leaked into skeleton default")
        self.assertEqual(DEFAULT_FACT_CONFIG.get("tagPatterns"), [])

    def test_deterministic_brief_uses_config_templates(self):
        """确定性模板来自 config；换主题只需换模板，不改代码。"""
        cfg = dict(articles.DEFAULT_BRIEF_CONFIG)
        cfg["deterministicTemplates"] = {
            "reader_situation": "读者想问「{label}」",
            "core_question": "{coreQuestion}",
            "one_sentence_answer": "先看{key}",
            "scope_boundary": "只谈{parent}",
            "must_cover": ["条件A", "条件B"],
            "must_avoid": ["臆测"],
        }
        brief = articles.deterministic_brief(
            {"label": "保险怎么选", "topic": "保险", "keywords": ["重疾险"],
             "coreQuestion": "保险怎么选？"}, cfg)
        self.assertEqual(brief["reader_situation"], "读者想问「保险怎么选」")
        self.assertEqual(brief["one_sentence_answer"], "先看重疾险")
        self.assertEqual(brief["must_cover"], ["条件A", "条件B"])
        self.assertEqual(brief["must_avoid"], ["臆测"])
        self.assertNotIn("示例商品", json.dumps(brief, ensure_ascii=False))

    def test_specs_from_tags_uses_config_patterns(self):
        """标签反解规则来自 config；空规则时零反解，不内置行业字段。"""
        self.assertEqual(specs_from_tags(["29元/月", "192G通用"]), {})
        cfg = {"tagPatterns": [{"key": "price", "pattern": r"^(\d+)元$"}]}
        self.assertEqual(specs_from_tags(["29元"], cfg), {"price": "29"})

    def test_deterministic_brief_has_no_fee_digits(self):
        brief = articles.deterministic_brief({"label": "价格", "topic": "价格"})
        blob = json.dumps(brief, ensure_ascii=False)
        self.assertNotRegex(blob, r"\d+\s*(?:元|G|个月)")

    def test_normalize_brief_rejects_fee_digits(self):
        fallback = articles.deterministic_brief({"label": "价格"})
        out = articles.normalize_brief({"core_question": "29元怎么选？", "intent": "guide"}, fallback)
        self.assertEqual(out["core_question"], fallback["core_question"])
        self.assertEqual(out["intent"], "guide")

    def test_prompt_uses_nav_titles(self):
        messages = articles.build_brief_prompt({"topic": "价格", "navTitles": ["入口A"]})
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

    def test_body_number_from_nav_facts_is_accepted(self):
        """正文数字来自 nav 详情页全文（非 7 类结构化字段）时不应被误判无出处。"""
        cfg = light_cfg()
        facts = [{"value": "100GB", "navId": "nav-1", "field": "numeric_quote"}]
        result = articles.check_content_quality({
            "body": "通用额度给到100GB，申领条件要求18周岁。",
            "facts": facts + [{"value": "18周岁", "navId": "nav-1"}], "cfg": cfg,
        })
        self.assertTrue(result["ok"], result["failures"])

    def test_research_number_is_rejected(self):
        """模型自行调研产出的数字不在 nav 事实层时仍被拦。"""
        result = articles.check_content_quality({
            "body": "检索显示888元基础费更划算。",
            "facts": [{"value": "29元"}], "cfg": light_cfg(),
        })
        self.assertIn("number-alignment", [f["gate"] for f in result["failures"]])

    def test_generation_words_are_not_numbers(self):
        result = articles.check_content_quality({
            "body": "5G 网络下 29元基础费适合固定预算。",
            "facts": [{"value": "29元"}], "cfg": light_cfg(),
        })
        self.assertTrue(result["ok"], result["failures"])

    def test_fuzzy_and_must_cover(self):
        cfg = light_cfg()
        cfg["fuzzyWords"] = ["通常"]
        result = articles.check_content_quality({
            "body": "通常都可以，申领条件已注明。",
            "brief": {"must_cover": ["申领条件", "额外价格"]}, "facts": [], "cfg": cfg,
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
        ctx = {"treeContext": "当前节点：价格", "brief": {"core_question": "怎么选？"},
               "navDigest": "基础费费用：29元/月",
               "title": "价格", "cardDesc": "描述", "navIds": ["nav-1"]}
        messages = articles.build_article_prompt(ctx, articles.DEFAULT_ARTICLE_CONFIG)
        user = messages[1]["content"]
        for token in ("当前节点：价格", "基础费费用：29元/月", "平实"):
            self.assertIn(token, user)
        self.assertNotIn("{researchNotes}", user)
        self.assertNotIn("{treeContext}", user)

    def test_schema_is_minimal_free_form(self):
        """自由创作：schema 只约束 title/body/cardDesc，不强制段落与 ID。"""
        schema = articles.build_article_schema(
            {"navIds": ["nav-1"], "allowedFactIds": ["f-nav-1-monthly_fee"]})
        self.assertEqual(set(schema["required"]), {"title", "body", "cardDesc"})
        self.assertFalse(schema["additionalProperties"])
        for key in ("p1", "p2", "p3", "p4", "claims", "evidence"):
            self.assertNotIn(key, schema["properties"])

    def test_normalize_bundle_takes_body_string(self):
        data = {"title": "标题", "cardDesc": "描述",
                "body": "第一段。\n\n第二段。\n\n第三段。"}
        out = articles.normalize_bundle(data, {"navIds": ["nav-1"], "title": ""})
        self.assertEqual(out["body"], "第一段。\n\n第二段。\n\n第三段。")
        self.assertEqual(out["title"], "标题")

    def test_model_title_overrides_placeholder_title(self):
        data = {"title": "合肥办卡先看这三关", "body": "正文", "cardDesc": "描述"}
        base = {"navIds": ["nav-1"], "title": "服务商（自动归类）"}
        out = articles.normalize_bundle(data, base)
        self.assertEqual(out["title"], "合肥办卡先看这三关")

    def test_placeholder_title_kept_when_model_omits_title(self):
        data = {"body": "正文", "cardDesc": "描述"}
        base = {"navIds": ["nav-1"], "title": "服务商（自动归类）"}
        out = articles.normalize_bundle(data, base)
        self.assertEqual(out["title"], "服务商（自动归类）")

    def test_normalize_bundle_still_accepts_legacy_paragraphs(self):
        data = {
            "title": "标题", "cardDesc": "描述",
            "p1": {"title": "一", "text": "处境"},
            "p2": {"title": "二", "text": "拆解"},
            "p3": {"title": "三", "text": "反例"},
            "p4": {"title": "四", "text": "判断"},
            "evidence": [{"factId": "f-1", "quote": "29元"}],
        }
        out = articles.normalize_bundle(data, {"navIds": ["nav-1"], "title": ""})
        self.assertEqual(out["body"], "处境\n\n拆解\n\n反例\n\n判断")
        self.assertEqual(out["evidence"], [{"factId": "f-1", "quote": "29元"}])

    def test_prompt_is_free_form_with_material_delimiters(self):
        """自由创作 prompt：无硬性段落/数字/判断约束，材料用分隔符包裹。"""
        messages = articles.build_article_prompt({}, articles.DEFAULT_ARTICLE_CONFIG)
        system = messages[0]["content"]
        user = messages[1]["content"]
        self.assertIn("不要编造材料里没有的事实", system)
        self.assertIn("自己决定文章结构和详略", system)
        for banned in ("p1..p4", "允许引用的原文数字", "factId", "并列清单"):
            self.assertNotIn(banned, system)
        for token in ("<<<TREE", "<<<BRIEF", "<<<NAV", "<<<FACTS"):
            self.assertIn(token, user)
        self.assertNotIn("{researchNotes}", json.dumps(messages, ensure_ascii=False))

    def test_config_prompt_matches_default(self):
        """配置文件 prompt 与默认契约同步：版本 article-review-v2、小标题分节。"""
        cfg = articles.load_article_config(REPO)
        blob = json.dumps(cfg, ensure_ascii=False)
        self.assertNotIn("{researchNotes}", blob)
        self.assertEqual(cfg.get("promptVersion"), "article-review-v2")
        self.assertIn("<<<NAV", cfg.get("user", ""))
        self.assertIn("不要编造材料里没有的事实", cfg.get("system", ""))
        self.assertIn("## 开头", cfg.get("system", ""))  # v10：2–4 个描述性小标题分节
        self.assertIn("2–4 个描述性小标题", cfg.get("system", ""))
        for banned in ("{allowedNumbers}", "{factIds}", "{bannedWords}", "p1..p4"):
            self.assertNotIn(banned, blob)


class RunTests(unittest.TestCase):
    def test_nav_gate_skips_without_model(self):
        """严格模式（nav-required）：无正文整段跳过、零模型调用。"""
        docs = sample_docs()
        docs["details_doc"] = {"pages": []}
        calls = []
        report = articles.run_write_articles(
            ".", provider="mock", dry_run=True, on_result=calls.append,
            env={}, rules={"factPolicy": "nav-required"}, **docs,
        )
        self.assertTrue(report["skipped"])
        self.assertIn("nav-details", report["reason"])
        self.assertEqual(report["modelCalls"], 0)
        self.assertEqual(calls, [])

    def test_general_channel_without_nav_body(self):
        """软参考模式（reference-with-gate）：无正文走 general 通道，不整段跳过。"""
        docs = sample_docs()
        docs["details_doc"] = {"pages": []}
        fetch, calls = fake_fetch()
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True,
            env={"ARTICLE_TEST_KEY": "sk-test"}, fetch_fn=fetch,
            model_config=model_config(), quality_cfg=light_cfg(),
            rules=loose_rules(),
            brief_cfg={"overrides": {"n1": BRIEF_JSON}}, **docs,
        )
        self.assertFalse(report["skipped"])
        self.assertTrue(report["globalGeneral"])
        self.assertGreaterEqual(report["generalCount"], 1)
        self.assertEqual(report["modelCalls"], 1)

    def test_general_evidence_rejects_numbers(self):
        """general 通道兜底：数字/日期被拒，代际词 5G 豁免。"""
        from articles.quality import check_general_evidence
        self.assertEqual(check_general_evidence("先看 entry 位置，再按官方实时页核对。"), [])
        self.assertEqual(check_general_evidence("这是 5G 网络的通用说明。"), [])
        fails = check_general_evidence("基础费 29元/月，2026年申领，保证申领成功")
        self.assertGreaterEqual(len(fails), 1)
        self.assertTrue(all(f["gate"] == "general-evidence" for f in fails))
        self.assertTrue(any("29元" in f["detail"] for f in fails))

    def test_no_sources_doc_still_produces(self):
        """N5 核心：没有 sources.json 也能产稿。"""
        docs = sample_docs()
        fetch, _ = fake_fetch()
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True,
            env={"ARTICLE_TEST_KEY": "sk-test"}, fetch_fn=fetch,
            model_config=model_config(), quality_cfg=light_cfg(),
            rules=loose_rules(),
            brief_cfg={"overrides": {"n1": BRIEF_JSON}}, **docs,
        )
        self.assertFalse(report["skipped"])
        self.assertEqual(len(report["generated"]), 1)

    def test_exactly_one_model_call_per_article_and_no_brief_call(self):
        """一篇只调一次模型：命题卡确定性生成，门禁失败不回灌重写。"""
        docs = sample_docs()
        fetch, calls = fake_fetch()
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True, on_result=lambda _: None,
            env={"ARTICLE_TEST_KEY": "sk-test"}, fetch_fn=fetch,
            model_config=model_config(), quality_cfg=light_cfg(), **docs,
        )
        self.assertEqual(report["modelCalls"], 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(report["briefGenerated"], [])
        self.assertEqual(report["briefDeterministic"], ["n1"])
        self.assertEqual(report["maxRewrites"], 0)
        self.assertNotIn("命题卡", calls[0]["messages"][0]["content"])

    def test_manual_article_never_overwritten(self):
        # 一题多稿：人工稿原样保留，自动稿另起 article-n1-2，不覆盖旧稿。
        docs = sample_docs()
        docs["articles_doc"] = {"articles": [{"id": "article-n1", "questionId": ["n1"],
                                              "title": "人工稿", "body": "人工正文", "origin": "manual"}]}
        fetch, _ = fake_fetch()
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True, env={"ARTICLE_TEST_KEY": "sk-test"},
            fetch_fn=fetch, model_config=model_config(),
            rules=dict(loose_rules(), newOnly=True), **docs,
        )
        self.assertEqual(report["skippedProtected"], ["n1"])  # 仅报告关联节点，不参与过滤
        self.assertEqual(report["skippedExisting"], [])
        self.assertEqual(len(report["generated"]), 1)
        self.assertEqual(report["generated"][0]["id"], "article-n1-2")
        self.assertGreaterEqual(report["modelCalls"], 1)
        self.assertEqual(report["articleCount"], 2)  # 人工稿 + 新稿并存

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
                rules=dict(loose_rules(), protectedOrigins=["manual"]),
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
        body_ok = "基础费费用：29元/月\n通用额度：100GB\n年龄要求：18周岁\n首次预付要求：无\n超出价格：按页面说明"
        for i in range(1, 6):
            nid = f"nav-{i}"
            items.append({"navId": nid, "title": f"入口{i}",
                          "url": f"https://{i}.example",
                          "tags": ["价格", "topic:pricing", "29元/月", "100GB通用"]})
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
                rules=dict(loose_rules(), protectedOrigins=["manual"]),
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


class AuditFixTests(unittest.TestCase):
    """本地实跑检测优化项：O1 跳过计数、O2 尝试/成功拆分、O3 一题一稿。"""

    def test_o1_skip_counts_visible_in_report(self):
        docs = sample_docs()
        existing = {"articles": [{"id": "article-n1", "questionId": ["n1"],
                                  "origin": "auto", "title": "旧稿",
                                  "body": "旧正文", "generatedAt": "2026-11-29"}]}
        fetch, _ = fake_fetch()
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True,
            env={"ARTICLE_TEST_KEY": "sk-test"}, fetch_fn=fetch,
            model_config=model_config(), quality_cfg=light_cfg(),
            brief_cfg={"overrides": {"n1": BRIEF_JSON}},
            articles_doc=existing, rules=dict(loose_rules(), newOnly=True), **docs,
        )
        self.assertEqual(report["skippedExistingCount"], 0)
        self.assertEqual(report["generated"][0]["id"], "article-n1-2")
        self.assertIn("dailyCap", report)
        self.assertIn("usedToday", report)

    def test_o2_attempts_succeeded_and_modelcalls_compat(self):
        docs = sample_docs()
        fetch, _ = fake_fetch()
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True, fetch_fn=fetch,
            env={"ARTICLE_TEST_KEY": "sk-test"}, model_config=model_config(),
            quality_cfg=light_cfg(), rules=loose_rules(),
            brief_cfg={"overrides": {"n1": BRIEF_JSON}}, **docs,
        )
        # 至少一次命题卡 + 一次文章调用；成功数 <= 尝试数；旧口径 modelCalls 兼容存在。
        self.assertGreaterEqual(report["modelAttempts"], 1)
        self.assertLessEqual(report["modelSucceeded"], report["modelAttempts"])
        self.assertGreaterEqual(report["modelCalls"], 1)
        self.assertEqual(report["modelSucceeded"], 1)

    def test_o3_one_question_multiple_drafts(self):
        """一题多稿：同节点已有稿不再跳过，另起 -2 新稿；旧稿保留。"""
        docs = sample_docs()
        existing = {"articles": [{"id": "article-n1", "questionId": ["n1", "n2"],
                                  "origin": "auto", "title": "旧稿",
                                  "body": "旧正文", "generatedAt": "2026-11-29"}]}
        fetch, _ = fake_fetch()
        calls = []
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True, on_result=calls.append,
            env={"ARTICLE_TEST_KEY": "sk-test"}, fetch_fn=fetch,
            model_config=model_config(), quality_cfg=light_cfg(),
            brief_cfg={"overrides": {"n1": BRIEF_JSON}},
            articles_doc=existing, rules=dict(loose_rules(), newOnly=True), **docs,
        )
        self.assertEqual(report["skippedExistingCount"], 0)
        self.assertEqual(report["generated"][0]["id"], "article-n1-2")
        self.assertGreaterEqual(report["modelAttempts"], 1)
        self.assertTrue(calls)

    def test_article_id_increments_without_overwrite(self):
        self.assertEqual(articles._next_article_id("n1", set(), new_only=True), "article-n1")
        self.assertEqual(articles._next_article_id("n1", {"article-n1"}, new_only=True),
                         "article-n1-2")
        self.assertEqual(
            articles._next_article_id(
                "n1", {"article-n1", "article-n1-2", "article-n1-3"}, new_only=True),
            "article-n1-4",
        )
        self.assertEqual(articles._next_article_id("n1", {"article-n1"}, new_only=False),
                         "article-n1")


class RotationTests(unittest.TestCase):
    """一题多稿轮转：稿少优先、并列从上次后一位起、人工稿不计数、可关闭回退树序。"""

    def test_counts_ascending_fewest_first(self):
        nodes = [{"id": f"n{i}"} for i in range(1, 6)]
        arts = [{"origin": "auto", "questionId": ["n3"]} for _ in range(3)]
        arts += [{"origin": "auto", "questionId": ["n1"]}]
        ordered, meta = articles._rotation_order(nodes, arts)
        self.assertEqual(meta["counts"]["n3"], 3)
        self.assertEqual(ordered[-1]["id"], "n3")  # 稿最多的排最后
        self.assertEqual(ordered[0]["id"], "n2")   # 0 稿且环形最靠前

    def test_tie_cycles_after_last_node(self):
        nodes = [{"id": f"n{i}"} for i in range(1, 6)]
        arts = [{"origin": "auto", "questionId": [f"n{i}"]} for i in range(1, 6)]
        ordered, meta = articles._rotation_order(nodes, arts)
        self.assertEqual(meta["lastNodeId"], "n5")  # 最后一篇 auto 稿的 questionId
        self.assertEqual([n["id"] for n in ordered],
                         ["n1", "n2", "n3", "n4", "n5"])  # n5 后环形回 n1

    def test_manual_articles_not_counted(self):
        nodes = [{"id": "n1"}, {"id": "n2"}]
        arts = [{"origin": "manual", "questionId": ["n1"]} for _ in range(5)]
        ordered, meta = articles._rotation_order(nodes, arts)
        self.assertEqual(meta["counts"], {"n1": 0, "n2": 0})
        self.assertEqual([n["id"] for n in ordered], ["n1", "n2"])

    def test_string_question_id_normalized(self):
        nodes = [{"id": "n1"}, {"id": "n2"}]
        arts = [{"origin": "auto", "questionId": "n2"}]
        ordered, meta = articles._rotation_order(nodes, arts)
        self.assertEqual(meta["counts"], {"n1": 0, "n2": 1})
        self.assertEqual(ordered[0]["id"], "n1")

    def test_rotation_switch_off_falls_back_to_tree_order(self):
        tree, nav, details = multi_node_docs()
        report = articles.run_write_articles(
            ".", provider="mock", dry_run=True, env={},
            tree_doc=tree, nav_doc=nav, details_doc=details,
            rules=dict(loose_rules(), nodeRotation=False),
        )
        self.assertFalse(report["rotation"]["enabled"])
        self.assertEqual(report["rotation"]["order"], ["n1", "n2", "n3", "n4", "n5"])

    def test_rotation_report_present_when_on(self):
        tree, nav, details = multi_node_docs()
        report = articles.run_write_articles(
            ".", provider="mock", dry_run=True, env={},
            tree_doc=tree, nav_doc=nav, details_doc=details,
            rules=dict(loose_rules(), nodeRotation=True),
        )
        self.assertTrue(report["rotation"]["enabled"])
        self.assertIn("counts", report["rotation"])
        self.assertIn("lastNodeId", report["rotation"])

    def test_two_runs_rotate_to_different_nodes(self):
        """端到端：连续两轮在完整素材下落到不同节点，旧稿不覆盖。"""
        tree, nav, details = multi_node_docs()
        fetch, _ = fake_fetch()
        rules = dict(loose_rules(), newOnly=True, dailyLimit=1, nodeRotation=True)
        common = dict(tree_doc=tree, nav_doc=nav, details_doc=details, rules=rules,
                      provider="openrouter", dry_run=True,
                      env={"ARTICLE_TEST_KEY": "sk-test"}, fetch_fn=fetch,
                      model_config=model_config(), quality_cfg=light_cfg(),
                      brief_cfg={"overrides": {}})
        r1 = articles.run_write_articles(".", articles_doc={"articles": []}, **common)
        q1 = r1["generated"][0]["questionId"][0]
        r2 = articles.run_write_articles(
            ".", articles_doc={"articles": r1["generated"]}, **common)
        q2 = r2["generated"][0]["questionId"][0]
        self.assertEqual(q1, "n1")   # 首轮无稿，环形从 n1 起
        self.assertEqual(q2, "n2")   # 次轮 n1 已有稿，轮到后一位
        self.assertNotEqual(q1, q2)
        self.assertEqual(r2["generated"][0]["id"], "article-n2")  # 新节点基础 id


class ManualReferenceTests(unittest.TestCase):
    def test_manual_reference_selects_by_question_id_with_source_id(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = dict(DEFAULT_FACT_CONFIG)
            cfg["fields"] = {"monthly_fee": {"keys": ["基础费费用"], "label": "基础费"}}
            cfg["manualReferences"] = {"enabled": True, "origin": "manual",
                                       "maxPerNode": 2, "maxChars": 200,
                                       "sourceLabel": "人工稿"}
            doc = {"articles": [
                {"id": "m1", "title": "人工稿一", "questionId": ["q1"], "origin": "manual",
                 "body": "基础费费用：29元/月，首次预付100元。"},
                {"id": "a1", "title": "自动稿", "questionId": ["q1"], "origin": "auto",
                 "body": "基础费费用：19元/月。"},
                {"id": "m2", "title": "人工稿二", "questionId": ["q2"], "origin": "manual",
                 "body": "基础费费用：39元/月。"},
            ]}
            ref = articles.manual_reference_for_node(root, "q1", cfg=cfg, articles_doc=doc)
            self.assertEqual(ref["articleIds"], ["m1"])
            values = [str(f.get("value") or "") for f in ref["facts"]]
            self.assertTrue(any(v.startswith("29元") for v in values), values)
            self.assertTrue(all(f.get("sourceId") == "m1" for f in ref["facts"]))
            self.assertIn("人工稿：m1", ref["digest"])
            off_cfg = dict(cfg)
            off_cfg["manualReferences"] = {"enabled": False}
            off = articles.manual_reference_for_node(root, "q1", cfg=off_cfg, articles_doc=doc)
            self.assertEqual(off["facts"], [])

    def test_prompt_carries_manual_digest(self):
        ctx = {"manualDigest": "人工稿一：基础费费用29元/月", "manualRefIds": ["m1"],
               "treeContext": "节点", "title": "价格"}
        user = articles.build_article_prompt(ctx, articles.DEFAULT_ARTICLE_CONFIG)[1]["content"]
        self.assertIn("人工稿一：基础费费用29元/月", user)
        self.assertNotIn("{manualDigest}", user)

    def test_manual_backed_channel_without_nav_body(self):
        docs = sample_docs()
        docs["details_doc"] = {"pages": []}
        docs["articles_doc"] = {"articles": [{
            "id": "m1", "title": "人工稿一", "questionId": ["n1"], "origin": "manual",
            "body": "基础费费用：29元/月\n首次预付要求：无"}]}
        fact_cfg = test_fact_cfg()
        fact_cfg["manualReferences"] = {"enabled": True, "origin": "manual",
                                        "maxPerNode": 2, "maxChars": 200,
                                        "sourceLabel": "人工稿"}

        def fetch(req, timeout=None):
            payload = json.loads(req.data.decode("utf-8"))
            content = {"title": "价格核对", "cardDesc": "先看基础费",
                       "body": "基础费是29元/月，先看首次预付。"}
            return Resp({"choices": [{"message": {
                "content": json.dumps(content, ensure_ascii=False)}}],
                "model": "fake-model", "usage": {}})

        brief = dict(BRIEF_JSON, must_cover=[], must_avoid=[])
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True,
            env={"ARTICLE_TEST_KEY": "sk-test"}, fetch_fn=fetch,
            model_config=model_config(), quality_cfg=light_cfg(),
            fact_cfg=fact_cfg, article_cfg=articles.DEFAULT_ARTICLE_CONFIG,
            brief_cfg={"overrides": {"n1": brief}},
            rules=dict(loose_rules(), factPolicy="reference-with-gate"), **docs,
        )
        self.assertFalse(report["skipped"])
        self.assertTrue(report.get("manualBackedNodes"))
        self.assertEqual(len(report["generated"]), 1)
        self.assertEqual(report["generated"][0]["meta"]["evidenceScope"], "manual-backed")

    def test_manual_sourced_number_passes_quality_gate(self):
        cfg = dict(articles.DEFAULT_QUALITY_CONFIG)
        facts = [{"field": "numeric_quote", "value": "29元/月", "sourceId": "m1",
                  "sourceKind": "manual-article"}]
        ok = articles.check_content_quality(
            {"body": "基础费是29元/月，先看首次预付。", "brief": {}, "facts": facts, "cfg": cfg}, {})
        self.assertTrue(ok["ok"], ok["failures"])
        bad = articles.check_content_quality(
            {"body": "基础费是29元/月，先看首次预付。", "brief": {}, "facts": [], "cfg": cfg}, {})
        self.assertFalse(bad["ok"])
        self.assertTrue(any(f["gate"] == "number-alignment" for f in bad["failures"]))

    def test_v10_prompt_requests_headings_and_meta_records_them(self):
        """测评版：prompt 要求 2–4 个 ## 小标题；模型产出 h2 时文章 meta.hasHeadings=true。"""
        cfg = articles.load_article_config(REPO)
        self.assertEqual(cfg.get("promptVersion"), "article-review-v2")
        self.assertIn("## 开头", cfg.get("system", ""))

        neutral_brief = dict(BRIEF_JSON, must_cover=[], must_avoid=[])
        article_json = {
            "title": "分节文章", "cardDesc": "按小标题分节的正文。",
            "body": "申领前先核对年龄、身份材料与地区限制。\n\n"
                    "## 核对入口\n\n入口要核对实名、配送方式、激活流程与售后路径。\n\n"
                    "## 核对价格\n\n先看基础费构成，再看首次预付、合约期与到期价格，以页面原文为准。",
        }
        prompts = []

        def fetch(req, timeout=None):
            payload = json.loads(req.data.decode("utf-8"))
            prompts.append(payload)
            system = payload["messages"][0]["content"]
            content = neutral_brief if "命题卡" in system else article_json
            return Resp({"choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}],
                         "model": "fake-model", "usage": {}})

        docs = sample_docs()
        docs["details_doc"] = {"pages": []}
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True, fetch_fn=fetch,
            env={"ARTICLE_TEST_KEY": "sk-test"}, model_config=model_config(),
            quality_cfg={"enabled": False},  # 本例只验证 meta 记录，不触发数字/密度门禁
            rules=loose_rules(),
            brief_cfg={"overrides": {"n1": neutral_brief}}, **docs,
        )
        self.assertFalse(report["skipped"])
        self.assertEqual(len(report["generated"]), 1)
        self.assertTrue(report["generated"][0]["meta"]["hasHeadings"])
        # system prompt 中确实带着小标题指令
        self.assertTrue(any("## 开头" in p["messages"][0]["content"] for p in prompts))

    def test_new_only_appends_new_draft_for_existing_auto_article(self):
        docs = sample_docs()
        existing = {"articles": [{"id": "article-n1", "questionId": ["n1"],
                                  "origin": "auto", "title": "旧稿",
                                  "body": "旧正文", "generatedAt": "2026-11-29"}]}
        fetch, _ = fake_fetch()
        calls = []
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True, on_result=calls.append,
            env={"ARTICLE_TEST_KEY": "sk-test"}, fetch_fn=fetch,
            model_config=model_config(), quality_cfg=light_cfg(),
            brief_cfg={"overrides": {"n1": BRIEF_JSON}},
            tree_doc=docs["tree_doc"], nav_doc=docs["nav_doc"],
            details_doc=docs["details_doc"], articles_doc=existing,
            rules=dict(loose_rules(), newOnly=True),
        )
        self.assertEqual([a["id"] for a in report["generated"]], ["article-n1-2"])
        self.assertGreaterEqual(report["modelCalls"], 1)
        self.assertEqual(report["skippedExisting"], [])
        self.assertTrue(calls)

    def test_creation_gate_requires_material(self):
        docs = sample_docs()
        docs["details_doc"] = {"pages": []}
        calls = []
        report = articles.run_write_articles(
            ".", provider="mock", dry_run=True, on_result=calls.append,
            env={}, **docs,
        )
        self.assertTrue(report["skipped"])
        self.assertEqual(report["modelCalls"], 0)
        self.assertEqual(calls, [])

    def test_creation_gate_min_body_chars_rejects(self):
        docs = sample_docs()
        fetch, _ = fake_fetch()
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True,
            env={"ARTICLE_TEST_KEY": "sk-test"}, fetch_fn=fetch,
            model_config=model_config(), quality_cfg={"enabled": False},
            brief_cfg={"overrides": {"n1": BRIEF_JSON}}, **docs,
        )
        self.assertEqual(report["generated"], [])
        self.assertEqual(len(report["creationGateRejects"]), 1)
        self.assertEqual(report["creationGateRejects"][0]["required"], 500)
        self.assertIn("creation-gate", str(report["qualityRejects"][0]["reason"]))

    def _long_body_fetch(self):
        def fetch(req, timeout=None):
            content = {"title": "核对要点", "cardDesc": "先看入口",
                       # 正文需达到 creationGate.minBodyChars=500（2026-12-04 由 300 提高）。
                       "body": "申领前先把入口、价格与限制逐项核清。" * 30}
            return Resp({"choices": [{"message": {
                "content": json.dumps(content, ensure_ascii=False)}}],
                "model": "fake-model", "usage": {}})
        return fetch

    def test_daily_limit_per_run_caps_generated(self):
        tree = {
            "schema": "tree/v1", "version": 1,
            "root": {"id": "n0", "label": "根", "topic": "根",
                     "children": ["n1", "n2", "n3"]},
            "nodes": [
                {"id": fid, "label": f"题{i}", "topic": f"题{i}",
                 "slug": "topic:pricing", "parent": "n0",
                 "children": [], "keywords": [], "origin": "curated"}
                for i, fid in enumerate(("n1", "n2", "n3"), 1)
            ],
        }
        nav = {"items": [
            {"navId": f"nav-{i}", "title": f"入口{i}",
             "url": f"https://{i}.example", "tags": ["topic:pricing"]}
            for i in (1, 2, 3)
        ]}
        details = {"pages": [
            {"navId": f"nav-{i}", "title": f"入口{i}明细",
             "body": "基础费费用：29元/月\n通用额度：100GB",
             "intro": [], "outbound": f"https://{i}.example"}
            for i in (1, 2, 3)
        ]}
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True, fetch_fn=self._long_body_fetch(),
            env={"ARTICLE_TEST_KEY": "sk-test"}, model_config=model_config(),
            quality_cfg={"enabled": False},
            tree_doc=tree, nav_doc=nav, details_doc=details,
        )
        self.assertEqual(report["dailyLimit"], 1)
        self.assertEqual(report["dailyCountMode"], "per-run")
        self.assertEqual(len(report["generated"]), 1)
        self.assertEqual(report["dailyCount"], 1)
        self.assertEqual(len(report["skippedDailyLimit"]), 2)
        self.assertEqual(report["modelCalls"], 1)

    def test_force_does_not_override_in_new_only_mode(self):
        docs = sample_docs()
        existing = {"articles": [{"id": "article-n1", "questionId": ["n1"],
                                  "origin": "auto", "title": "旧稿",
                                  "body": "旧正文", "generatedAt": "2026-11-29"}]}
        report = articles.run_write_articles(
            ".", provider="openrouter", dry_run=True, fetch_fn=self._long_body_fetch(),
            env={"ARTICLE_TEST_KEY": "sk-test"}, model_config=model_config(),
            quality_cfg={"enabled": False},
            rules={"forceRegenerateNodeIds": ["n1"]},
            tree_doc=docs["tree_doc"], nav_doc=docs["nav_doc"],
            details_doc=docs["details_doc"], articles_doc=existing,
        )
        self.assertEqual(len(report["generated"]), 1)
        self.assertEqual(report["generated"][0]["id"], "article-n1-2")
        self.assertEqual(report["skippedExisting"], [])
        self.assertEqual(report["regeneratedIds"], [])


class ReviewSlotTests(unittest.TestCase):
    """测评避坑三类槽位：树分类完整、prompt 槽位可填充、输出契约不变。"""

    def test_tree_has_three_review_types(self):
        tree = json.loads((REPO / "data" / "tree.json").read_text(encoding="utf-8"))
        concepts = tree.get("concepts") or []
        self.assertTrue(concepts)
        by_type: dict[str, list[str]] = {}
        for c in concepts:
            rt = str(c.get("reviewType") or "")
            self.assertIn(rt, ("review-single", "review-compare", "review-pitfall"), c.get("id"))
            self.assertTrue(str(c.get("reviewTypeLabel") or ""))
            self.assertTrue(str(c.get("prefLabel") or ""))
            by_type.setdefault(rt, []).append(str(c.get("id")))
        self.assertEqual(set(by_type), {"review-single", "review-compare", "review-pitfall"})
        for ids in by_type.values():
            self.assertTrue(ids)

    def test_review_slots_preserve_article_contract(self):
        from articles.writer import build_article_prompt, build_article_schema
        cfg = articles.writer.load_article_config(REPO)
        self.assertIn("{reviewType}", cfg["user"])
        self.assertIn("{reviewStructure}", cfg["system"])
        self.assertIn("{reviewStructure}", cfg["user"])
        ctx = {"reviewType": "review-pitfall", "reviewStructure": "避坑清单结构"}
        messages = build_article_prompt(ctx, cfg)
        joined = " ".join(m["content"] for m in messages)
        self.assertIn("review-pitfall", joined)
        self.assertIn("避坑清单结构", joined)
        self.assertNotIn("{reviewType}", joined)
        self.assertNotIn("{reviewStructure}", joined)
        schema = build_article_schema(ctx, cfg)
        self.assertEqual(set(schema["properties"]), {"title", "body", "cardDesc"})
        self.assertTrue(schema["additionalProperties"] is False)


if __name__ == "__main__":
    unittest.main()
