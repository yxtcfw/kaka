"""多平台联想词采集单测：全部通过注入 fetch_fn 完成，不发真实网络请求。"""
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

import collect  # noqa: E402
from collectors import UnknownPlatformError, get_collector  # noqa: E402

BAIDU_RAW = 'autoskillcb({q:"示例商品",p:false,s:["示例商品申领","示例商品价格"]});'
BAIDU_BRACKET_RAW = 'cb({s:["示例商品]测评","正常词"]});'
BING_HTML = (
    '<ul><li class="b_suggest"><a><span>示例商品怎么选</span></a></li>'
    '<li class="b_suggest"><a><span>示例商品对比</span></a></li></ul>'
)
BING_JSON = '{"suggestions":[{"txt":"示例商品价格"},{"txt":"大示例商品"}]}'
BING_AS_JSONP = (
    'autoskillcb({"AS":{"Results":[{"Suggests":['
    '{"Txt":"示例商品推荐"},{"Txt":"示例商品方案"}]}]}});'
)
SO360_RAW = '{"result":["示例商品攻略","示例商品避坑"]}'
SO360_JSONP = 'autoskillcb({"result":[{"word":"示例商品9.9元100g"},{"word":"申领入口"}]});'
TAOBAO_JSONP = (
    'autoskillcb({"result":['
    '["示例商品无限量全国通用","1000"],["示例商品19元基础费长期不变","800"]]});'
)
TAOBAO_EMPTY = 'autoskillcb({"result":[]});'
SOGOU_RAW = 'cb({"result":["示例商品测评"]});'
GOOGLE_RAW = '["示例商品",["示例商品申领","示例商品测评"],["",""]]'

SAMPLES = {
    "suggestion.baidu.com": BAIDU_RAW,
    "www.bing.com": BING_HTML,
    "api.bing.com": BING_AS_JSONP,
    "suggestion.so.com": SO360_RAW,
    "sug.so.360.cn": SO360_JSONP,
    "suggest.taobao.com": TAOBAO_JSONP,
    "suggest.sogou.com": SOGOU_RAW,
    "suggestqueries.google.com": GOOGLE_RAW,
}


def sample_fetch(url, *, headers=None, timeout=None):
    for host, body in SAMPLES.items():
        if host in url:
            return body
    raise AssertionError(f"未预期的 URL：{url}")


ALL_CONFIG = {
    "schema": "collect-config/v1",
    "maxQueries": 1,
    "minQueryLength": 3,
    "maxQueryLength": 20,
    "prefixes": [""],
    "suffixes": ["申领"],
    "platforms": {
        "baidu": {"enabled": True},
        "bing": {"enabled": True},
        "so360": {"enabled": True},
        "sogou": {"enabled": True},
        "google": {"enabled": True},
        "taobao": {"enabled": True},
    },
}


class CollectorParseTests(unittest.TestCase):
    def test_baidu_parse_jsonp(self):
        terms = get_collector("baidu").parse(BAIDU_RAW)
        self.assertEqual(terms, ["示例商品申领", "示例商品价格"])

    def test_baidu_quote_aware_bracket_in_term(self):
        terms = get_collector("baidu").parse(BAIDU_BRACKET_RAW)
        self.assertEqual(terms, ["示例商品]测评", "正常词"])

    def test_bing_parse_html(self):
        self.assertEqual(
            get_collector("bing").parse(BING_HTML), ["示例商品怎么选", "示例商品对比"]
        )

    def test_bing_parse_json(self):
        self.assertEqual(
            get_collector("bing").parse(BING_JSON), ["示例商品价格", "大示例商品"]
        )

    def test_bing_parse_new_as_jsonp(self):
        self.assertEqual(
            get_collector("bing").parse(BING_AS_JSONP), ["示例商品推荐", "示例商品方案"]
        )

    def test_bing_build_url_uses_new_endpoint(self):
        url = get_collector("bing").build_url("示例商品")
        self.assertIn("api.bing.com/qsonhs.aspx", url)
        self.assertIn("type=cb", url)
        self.assertIn("cb=", url)

    def test_so360_parse(self):
        self.assertEqual(
            get_collector("so360").parse(SO360_RAW), ["示例商品攻略", "示例商品避坑"]
        )

    def test_so360_parse_new_jsonp(self):
        self.assertEqual(
            get_collector("so360").parse(SO360_JSONP), ["示例商品9.9元100g", "申领入口"]
        )

    def test_so360_build_url_uses_new_endpoint(self):
        url = get_collector("so360").build_url("示例商品")
        self.assertIn("sug.so.360.cn/suggest", url)
        self.assertIn("word=", url)
        self.assertIn("format=json", url)

    def test_taobao_parse_jsonp(self):
        self.assertEqual(
            get_collector("taobao").parse(TAOBAO_JSONP),
            ["示例商品无限量全国通用", "示例商品19元基础费长期不变"],
        )

    def test_taobao_parse_empty_raises(self):
        from collectors.base import CollectError
        with self.assertRaises(CollectError):
            get_collector("taobao").parse(TAOBAO_EMPTY)

    def test_taobao_build_url(self):
        url = get_collector("taobao").build_url("示例商品")
        self.assertIn("suggest.taobao.com/sug", url)
        self.assertIn("code=utf-8", url)
        self.assertIn("callback=", url)

    def test_sogou_parse_jsonp(self):
        self.assertEqual(get_collector("sogou").parse(SOGOU_RAW), ["示例商品测评"])

    def test_google_parse(self):
        self.assertEqual(
            get_collector("google").parse(GOOGLE_RAW), ["示例商品申领", "示例商品测评"]
        )

    def test_unknown_platform_raises(self):
        with self.assertRaises(UnknownPlatformError):
            get_collector("not-a-platform")

    def test_google_disabled_by_default(self):
        self.assertFalse(get_collector("google").enabled)
        self.assertTrue(get_collector("google", {"enabled": True}).enabled)


class QueryBuildTests(unittest.TestCase):
    def test_build_queries_limits(self):
        cfg = {
            "maxQueries": 5,
            "minQueryLength": 3,
            "maxQueryLength": 20,
            "prefixes": ["", "移动"],
            "suffixes": ["申领", "价格"],
        }
        queries = collect.build_queries(["示例商品", "大示例商品"], cfg)
        self.assertEqual(len(queries), 5)
        self.assertEqual(len(set(queries)), 5)
        self.assertTrue(all(3 <= len(q) <= 20 for q in queries))

    def test_extract_seeds(self):
        self.assertEqual(
            collect.extract_seeds({"seeds": ["示例商品", "", "示例商品"]}), ["示例商品"]
        )

    def test_no_duplicated_suffix(self):
        cfg = {
            "maxQueries": 36, "minQueryLength": 3, "maxQueryLength": 20,
            "prefixes": [""], "suffixes": ["申领", "价格", "攻略"],
        }
        queries = collect.build_queries(["示例商品申领", "示例商品价格"], cfg)
        self.assertNotIn("示例商品申领申领", queries)
        self.assertNotIn("示例商品价格价格", queries)
        self.assertIn("示例商品申领", queries)

    def test_no_duplicated_prefix(self):
        self.assertEqual(
            collect.join_query_parts("大流量", "大流量示例", ""), "大流量示例"
        )
        self.assertEqual(
            collect.join_query_parts("", "示例商品申领", "申领"), "示例商品申领"
        )
        self.assertEqual(
            collect.join_query_parts("移动", "示例商品", "申领"), "移动示例商品申领"
        )


class CollectFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "data").mkdir(exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_all_platforms_unified_items(self):
        doc, report = collect.collect(
            self.root,
            seeds_doc={"schema": "seeds/v1", "seeds": ["示例商品"]},
            config=ALL_CONFIG,
            fetch_fn=sample_fetch,
            dry_run=True,
        )
        self.assertEqual(doc["schema"], "signals/v1")
        self.assertTrue(doc["items"])
        self.assertEqual(report["count"], len(doc["items"]))
        self.assertTrue({"baidu", "bing", "so360", "sogou", "google", "taobao"}
                        <= set(report["counts"]))
        # 口径统一：meta 按 item.source 全名，report 按平台短名，语义分离
        self.assertEqual(doc["meta"]["providers"], sorted(doc["meta"]["counts"].keys()))
        self.assertEqual(
            set(doc["meta"]["counts"].keys()),
            {i["source"] for i in doc["items"] if i.get("source")},
        )
        self.assertTrue(all(str(k).endswith("-suggest") for k in doc["meta"]["counts"]))
        for item in doc["items"]:
            self.assertTrue({"term", "source", "query", "collectedAt"} <= set(item))
            self.assertEqual(item["query"], "示例商品申领")
            self.assertTrue(item["term"])

    def test_single_platform_failure_degrades_but_continues(self):
        def flaky_bing(url, *, headers=None, timeout=None):
            if "api.bing.com" in url:
                raise RuntimeError("bing 超时")
            return sample_fetch(url, headers=headers, timeout=timeout)

        doc, report = collect.collect(
            self.root,
            seeds_doc={"seeds": ["示例商品"]},
            config=ALL_CONFIG,
            fetch_fn=flaky_bing,
            dry_run=True,
        )
        self.assertTrue(doc["items"])
        self.assertIn("bing", {d["platform"] for d in report["degraded"]})
        self.assertEqual(report["counts"].get("bing"), 0)

    def test_all_fail_no_fabrication(self):
        def always_fail(url, *, headers=None, timeout=None):
            raise RuntimeError("网络不可达")

        doc, report = collect.collect(
            self.root,
            seeds_doc={"seeds": ["示例商品"]},
            config=ALL_CONFIG,
            fetch_fn=always_fail,
            dry_run=True,
        )
        self.assertEqual(doc["items"], [])
        self.assertTrue(report["degraded"])
        self.assertEqual(report["count"], 0)
        # 不伪造 mock 词：meta 中不得出现任何词条来源伪装
        self.assertNotIn("mock", str(doc).lower())

    def test_dedup_across_platforms(self):
        doc, _ = collect.collect(
            self.root,
            seeds_doc={"seeds": ["示例商品"]},
            config=ALL_CONFIG,
            fetch_fn=sample_fetch,
            dry_run=True,
        )
        terms = [i["term"] for i in doc["items"]]
        self.assertEqual(len(terms), len(set(terms)))
        # baidu 与 google 都返回「示例商品申领」，只保留首次来源
        matches = [i for i in doc["items"] if i["term"] == "示例商品申领"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["source"], "baidu-suggest")

    def test_no_seeds_skips(self):
        doc, report = collect.collect(
            self.root, seeds_doc={"seeds": []}, fetch_fn=sample_fetch, dry_run=True
        )
        self.assertEqual(doc["items"], [])
        self.assertEqual(report["skipped"][0]["reason"], "无种子词（data/seeds.json 为空或缺失）")

    def test_no_fetch_fn_skips(self):
        doc, report = collect.collect(
            self.root,
            seeds_doc={"seeds": ["示例商品"]},
            config=ALL_CONFIG,
            fetch_fn=None,
            dry_run=True,
        )
        self.assertEqual(doc["items"], [])
        self.assertEqual(report["skipped"][0]["reason"], "未注入 fetch_fn，网络采集未启用")

    def test_disabled_platform_skipped(self):
        config = json.loads(json.dumps(ALL_CONFIG))
        config["platforms"] = {"google": {"enabled": False}}
        _, report = collect.collect(
            self.root,
            seeds_doc={"seeds": ["示例商品"]},
            config=config,
            fetch_fn=sample_fetch,
            dry_run=True,
        )
        self.assertIn("google", {s["platform"] for s in report["skipped"]})

    def test_dry_run_zero_write(self):
        (self.root / "config").mkdir(exist_ok=True)
        collect.collect(
            self.root,
            seeds_doc={"seeds": ["示例商品"]},
            config=ALL_CONFIG,
            fetch_fn=sample_fetch,
            dry_run=True,
        )
        self.assertFalse((self.root / "data" / "signals.json").exists())

    def test_write_signals_schema(self):
        (self.root / "config").mkdir(exist_ok=True)
        doc, report = collect.collect(
            self.root,
            seeds_doc={"seeds": ["示例商品"]},
            config=ALL_CONFIG,
            fetch_fn=sample_fetch,
            dry_run=False,
            collected_at="2026-11-28",
        )
        self.assertTrue(report["wrote"])
        written = json.loads((self.root / "data" / "signals.json").read_text(encoding="utf-8"))
        self.assertEqual(written, doc)
        self.assertEqual(written["schema"], "signals/v1")
        for item in written["items"]:
            self.assertTrue({"term", "source", "collectedAt"} <= set(item))
            self.assertEqual(item["collectedAt"], "2026-11-28")

    def test_no_new_terms_keeps_existing(self):
        (self.root / "config").mkdir(exist_ok=True)
        existing = {
            "schema": "signals/v1",
            "items": [{"term": "保留词", "source": "baidu-suggest"}],
        }
        (self.root / "data" / "signals.json").write_text(
            json.dumps(existing, ensure_ascii=False), encoding="utf-8"
        )
        _, report = collect.collect(
            self.root,
            seeds_doc={"seeds": []},
            config=ALL_CONFIG,
            fetch_fn=sample_fetch,
            dry_run=False,
        )
        self.assertFalse(report["wrote"])
        self.assertTrue(report["skippedWrite"])
        self.assertIn("no-new-terms", report["reason"])
        self.assertEqual(
            json.loads((self.root / "data" / "signals.json").read_text(encoding="utf-8")),
            existing,
        )

    def test_append_dedupe_preserves_history_and_full_meta(self):
        (self.root / "config").mkdir(exist_ok=True)
        legacy = {
            "schema": "signals/v1",
            "items": [{"term": "历史词", "source": "legacy-suggest",
                       "collectedAt": "2026-01-01"}],
        }
        (self.root / "data" / "signals.json").write_text(
            json.dumps(legacy, ensure_ascii=False), encoding="utf-8"
        )
        doc, report = collect.collect(
            self.root,
            seeds_doc={"seeds": ["示例商品"]},
            config=ALL_CONFIG,
            fetch_fn=sample_fetch,
            dry_run=False,
            collected_at="2026-12-02",
        )
        self.assertTrue(report["wrote"])
        self.assertGreater(report["added"], 0)
        written = json.loads((self.root / "data" / "signals.json").read_text(encoding="utf-8"))
        self.assertEqual(written, doc)
        rows = {i["term"]: i for i in written["items"]}
        self.assertEqual(rows["历史词"]["source"], "legacy-suggest")
        self.assertEqual(rows["历史词"]["collectedAt"], "2026-01-01")
        self.assertIn("legacy-suggest", written["meta"]["providers"])
        self.assertNotIn("legacy-suggest", written["meta"]["lastRunProviders"])
        self.assertEqual(len(written["items"]), 1 + report["added"])
        self.assertEqual(len(rows), len(written["items"]))

    def test_append_is_idempotent_on_second_run(self):
        (self.root / "config").mkdir(exist_ok=True)
        collect.collect(
            self.root,
            seeds_doc={"seeds": ["示例商品"]},
            config=ALL_CONFIG,
            fetch_fn=sample_fetch,
            dry_run=False,
            collected_at="2026-12-02",
        )
        first = (self.root / "data" / "signals.json").read_bytes()
        _, report = collect.collect(
            self.root,
            seeds_doc={"seeds": ["示例商品"]},
            config=ALL_CONFIG,
            fetch_fn=sample_fetch,
            dry_run=False,
            collected_at="2026-12-02",
        )
        self.assertEqual(report["added"], 0)
        self.assertFalse(report["wrote"])
        self.assertTrue(report["skippedWrite"])
        self.assertEqual((self.root / "data" / "signals.json").read_bytes(), first)

    def test_single_source_round_keeps_prior_multi_source(self):
        (self.root / "config").mkdir(exist_ok=True)
        prior = {
            "schema": "signals/v1",
            "items": [
                {"term": "360历史词", "source": "so360-suggest"},
                {"term": "必应历史词", "source": "bing-suggest"},
            ],
        }
        (self.root / "data" / "signals.json").write_text(
            json.dumps(prior, ensure_ascii=False), encoding="utf-8"
        )
        _, report = collect.collect(
            self.root,
            seeds_doc={"seeds": ["示例商品"]},
            config=ALL_CONFIG,
            fetch_fn=sample_fetch,
            dry_run=False,
            platforms=["baidu"],
        )
        self.assertTrue(report["wrote"])
        written = json.loads((self.root / "data" / "signals.json").read_text(encoding="utf-8"))
        terms = {i["term"] for i in written["items"]}
        self.assertIn("360历史词", terms)
        self.assertIn("必应历史词", terms)
        self.assertIn("so360-suggest", written["meta"]["providers"])
        self.assertIn("bing-suggest", written["meta"]["providers"])
        self.assertEqual(written["meta"]["lastRunProviders"], ["baidu-suggest"])

    def test_replace_keeps_empty_overwrite_guard(self):
        (self.root / "config").mkdir(exist_ok=True)
        existing = {
            "schema": "signals/v1",
            "items": [{"term": "保留词", "source": "baidu-suggest"}],
        }
        (self.root / "data" / "signals.json").write_text(
            json.dumps(existing, ensure_ascii=False), encoding="utf-8"
        )
        _, report = collect.collect(
            self.root,
            seeds_doc={"seeds": []},
            config=ALL_CONFIG,
            fetch_fn=sample_fetch,
            dry_run=False,
            replace=True,
        )
        self.assertFalse(report["wrote"])
        self.assertIn("refuse-empty-overwrite", report["reason"])
        self.assertEqual(
            json.loads((self.root / "data" / "signals.json").read_text(encoding="utf-8")),
            existing,
        )


if __name__ == "__main__":
    unittest.main()
