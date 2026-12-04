"""api_nav 注入式单测：零真实网络、零写真实仓库。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import api_nav  # noqa: E402


def _product(pid=5260, url="https://lingqu.haokalingqu.cn/pdetails?tk=abc&pro=xyz"):
    return {
        "productID": pid, "isp": "广电", "taocan": "29元192G高速流量",
        "nowPrice": "29", "tyLiuliang": "192", "tonghua": "0",
        "name": "广电飞花卡3.0", "shareUrl": url,
        "words": "营销话术不得落盘", "keywords": ["话术"],
    }


class TestApiNav(unittest.TestCase):
    def test_build_url_carries_id_and_paging(self):
        cfg = {"endpoint": "https://api.test/x", "id": "ID1",
               "query": {"Province": "全国"}, "page": {"perPage": 20}}
        url = api_nav.build_url(cfg, 2)
        self.assertIn("Id=ID1", url)
        self.assertIn("Province=", url)
        self.assertIn("page=2", url)
        self.assertIn("limit=20", url)

    def test_fetch_all_injected_no_network(self):
        calls = []

        def http_fn(url, timeout):
            calls.append(url)
            page = int(urllib_parse_qs(url).get("page", ["0"])[0])
            return {"status": 200, "text": json.dumps({
                "code": 0, "count": 2,
                "data": [_product(pid=page)] if page <= 2 else [],
            }, ensure_ascii=False)}

        cfg = {"endpoint": "https://api.test/x", "id": "ID",
               "page": {"start": 1, "maxPages": 3, "perPage": 20}, "maxItems": 0}
        result = api_nav.fetch_all(cfg, http_fn=http_fn, sleep_fn=lambda ms: None)
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["meta"]["count"], 2)
        self.assertEqual(result["meta"]["errors"], [])
        self.assertEqual(len(calls), 3)

    def test_fetch_all_zero_network_by_default(self):
        result = api_nav.fetch_all({"endpoint": "https://api.test/x"})
        self.assertEqual(result["items"], [])
        self.assertIn("未注入", result["meta"]["errors"][0])

    def test_fetch_all_records_errors_not_fabricate(self):
        def http_fn(url, timeout):
            return {"status": 500, "text": ""}

        cfg = {"endpoint": "https://api.test/x", "page": {"start": 1, "maxPages": 2}}
        result = api_nav.fetch_all(cfg, http_fn=http_fn, sleep_fn=lambda ms: None)
        self.assertEqual(result["items"], [])
        self.assertEqual(len(result["meta"]["errors"]), 2)

    def test_desc_excludes_marketing_words(self):
        desc = api_nav.desc_from_product(_product())
        self.assertIn("广电", desc)
        self.assertIn("192G", desc)
        self.assertNotIn("营销话术", desc)
        self.assertNotIn("话术", desc)

    def test_desc_includes_objective_age_select_and_photo(self):
        product = _product()
        product.update({"age1": 18, "age2": 65, "isSelectNum": "支持选号", "isPhotos": "需传照片"})
        desc = api_nav.desc_from_product(product)
        self.assertIn("年龄18-65岁", desc)
        self.assertIn("可选号", desc)
        self.assertIn("需照片", desc)
        self.assertNotIn("话术", desc)

    def test_desc_respects_max_chars(self):
        product = _product()
        product.update({"age1": 18, "age2": 65, "isSelectNum": "支持选号", "isPhotos": "需传照片"})
        self.assertLessEqual(len(api_nav.desc_from_product(product, 30)), 30)

    def test_facts_from_detail_body_only_parses_labels(self):
        body = "合约期限：12个月\n禁发地区：广东省,河南省\n配送方式：菜鸟\n编造：不存在"
        facts = api_nav.facts_from_detail_body(body)
        self.assertEqual(facts["contractPeriod"], "12个月")
        self.assertEqual(facts["noCitys"], "广东省,河南省")
        self.assertEqual(facts["ages"], "")
        self.assertNotIn("编造", facts)

    def test_excluded_region_count_exact(self):
        self.assertEqual(api_nav.excluded_region_count("广东省,河南省,江苏省"), 3)
        self.assertEqual(api_nav.excluded_region_count(""), 0)

    def test_excluded_region_count_rejects_allowlist_and_vague(self):
        for raw in ("仅限重庆", "仅发成都 南充 宜宾 达州", "仅支持北京", "仅可上海",
                    "可办理郑州", "发货地区:郑州市区、新郑、中牟、航空港区", "发货范围河南",
                    "发货区域郑州", "可发地区河南",
                    "以运营商审核为准", "以实际审核为准", "以审核为准",
                    "详询运营商", "以官方为准"):
            self.assertEqual(api_nav.excluded_region_count(raw), 0, raw)
        self.assertEqual(api_nav.excluded_region_count("广东省,河南省"), 2)

    def test_zhengzhou_city_limited_card_not_counted_as_blocked(self):
        """真实郑州专属卡：可办范围写在禁发字段里，不得被算成禁发地误入禁区最少榜。"""
        for raw in ("发货地区:郑州市区、新郑、中牟、航空港区等0371范围以内",
                    "仅限郑州市区、新郑、中牟、航空港区等0371范围以内"):
            self.assertEqual(api_nav.excluded_region_count(raw), 0, raw)
            body = f"套餐名称：仅限郑州\n合约期限：12个月\n禁发地区：{raw}"
            labels = [f["label"] for f in api_nav.key_facts_from_detail(body)]
            self.assertNotIn("禁发", labels, raw)
        # 真禁发仍照常计数，不放宽口径
        self.assertEqual(api_nav.excluded_region_count("广东省,河南省"), 2)

    def test_excluded_region_count_splits_fullwidth_commas(self):
        self.assertEqual(api_nav.excluded_region_count("黑龙江，辽宁，北京，新疆，西藏"), 5)
        self.assertEqual(api_nav.excluded_region_count("广东省,河南省，江苏省"), 3)
        self.assertEqual(api_nav.excluded_region_count("广东省，，河南省"), 2)

    def test_key_facts_skip_allowlist_and_vague_blocked(self):
        for raw in ("仅限重庆", "以运营商审核为准"):
            body = f"合约期限：12个月\n禁发地区：{raw}"
            labels = [f["label"] for f in api_nav.key_facts_from_detail(body)]
            self.assertIn("合约", labels)
            self.assertNotIn("禁发", labels, raw)

    def test_enrich_nav_adds_facts_and_preserves_manual(self):
        navs = [
            {"navId": "api-1", "title": "A", "summary": "广电 29元192G", "tags": ["广电套餐"]},
            {"navId": "manual-1", "title": "人工", "summary": "人工稿", "tags": ["人工"]},
        ]
        pages = [{"navId": "api-1", "body": "合约期限：12个月\n禁发地区：广东省,河南省"}]
        stat = api_nav.enrich_nav_items(navs, pages)
        self.assertEqual(stat, {"contractPeriod": 1, "noCitys": 1})
        self.assertIn("12个月合约", navs[0]["tags"])
        self.assertIn("禁发2地", navs[0]["tags"])
        self.assertEqual(navs[1]["tags"], ["人工"])
        self.assertEqual(navs[1]["summary"], "人工稿")

    def test_enrich_nav_idempotent(self):
        nav = {"navId": "api-1", "title": "A", "summary": "广电 29元192G", "tags": ["广电套餐"]}
        pages = [{"navId": "api-1", "body": "合约期限：12个月\n禁发地区：广东省"}]
        api_nav.enrich_nav_items([nav], pages)
        once = dict(nav)
        api_nav.enrich_nav_items([nav], pages)
        self.assertEqual(nav, once)

    def test_enrich_nav_does_not_tag_city_limited_as_blocked(self):
        nav = {"navId": "api-5827", "title": "郑州卡", "summary": "电信 19元240G", "tags": ["电信套餐"]}
        pages = [{"navId": "api-5827",
                  "body": "合约期限：12个月\n禁发地区:发货地区:郑州市区、新郑、中牟、航空港区等0371范围以内"}]
        stat = api_nav.enrich_nav_items([nav], pages)
        self.assertEqual(stat["noCitys"], 0)
        self.assertFalse(any("禁发" in t for t in nav["tags"]))

    def test_map_product_specs_and_rel(self):
        cfg = {"categoryByIsp": {"广电": "广电套餐"}, "rel": "sponsored nofollow noopener"}
        mapped = api_nav.map_product(_product(), cfg)
        self.assertEqual(set(mapped.keys()),
                         {"navId", "title", "summary", "url", "tags", "source", "operator",
                          "spec", "_marketing"})
        self.assertEqual(mapped["navId"], "api-5260")
        self.assertEqual(mapped["tags"][0], "广电套餐")  # tags[0] 为主分类
        self.assertIn("192G通用", mapped["tags"])  # 规格转可读标签
        self.assertNotIn("0分钟", mapped["tags"])  # 0 值不上屏
        self.assertIn("words", mapped["_marketing"])  # 内部字段，落盘前剔除

    def test_dedupe_keeps_pro_distinct_and_strips_marketing(self):
        items = [_product(pid=1, url="https://x.com/p?tk=same&pro=a"),
                 _product(pid=2, url="https://x.com/p?tk=same&pro=b"),
                 _product(pid=1, url="https://x.com/p?tk=same&pro=a")]
        result = api_nav.dedupe_products(items, {})
        self.assertEqual(len(result["items"]), 2)  # pro 不同不该被误并
        self.assertEqual(result["duplicates"], 1)
        for item in result["items"]:
            self.assertNotIn("_marketing", item)
            self.assertNotIn("words", item)

    def test_merge_nav_idempotent_and_preserves_manual(self):
        existing = [{"navId": "manual-1", "title": "人工稿", "url": "https://manual.test/x"}]
        fresh = [{"navId": "api-1", "productId": 1, "url": "https://x.com/p?tk=t&pro=a"},
                 {"navId": "api-2", "productId": 2, "url": "https://x.com/p?tk=t&pro=b"}]
        merged = api_nav.merge_nav(existing, fresh)
        self.assertEqual(len(merged["added"]), 2)
        self.assertEqual(len(merged["items"]), 3)
        again = api_nav.merge_nav(merged["items"], fresh)
        self.assertEqual(again["added"], [])

    def test_merge_nav_refreshes_url_when_host_changes(self):
        existing = [{"navId": "api-1", "url": "https://old.test/p?tk=t&pro=a"}]
        fresh = [{"navId": "api-1", "url": "https://new.test/p?tk=t&pro=a"}]
        merged = api_nav.merge_nav(existing, fresh)
        self.assertEqual(merged["added"], [])
        self.assertEqual(merged["refreshed_ids"], ["api-1"])
        self.assertEqual(merged["items"][0]["url"], fresh[0]["url"])

    def test_run_sync_dry_run_zero_write(self):
        def http_fn(url, timeout):
            return {"status": 200, "text": json.dumps({
                "code": 0, "count": 1, "data": [_product()],
            }, ensure_ascii=False)}

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "config").mkdir()
            (root / "data").mkdir()
            (root / "config" / "api-nav.json").write_text("{}", encoding="utf-8")
            (root / "data" / "navlinks.json").write_text(
                json.dumps({"schema": "navlinks/v1", "items": []}, ensure_ascii=False), encoding="utf-8")
            report = api_nav.run_sync(root, http_fn=http_fn, dry_run=True)
            self.assertTrue(report["dryRun"])
            self.assertFalse(report["wrote"])
            self.assertEqual(report["added"], 1)
            after = json.loads((root / "data" / "navlinks.json").read_text(encoding="utf-8"))
            self.assertEqual(after["items"], [])

    def test_key_facts_from_detail_official_only(self):
        body = ("套餐资费：29元/月\n配送方式：菜鸟/京东/邮政随机\n激活方式：快递激活\n"
                "年龄要求：18-65周岁\n合约期限：12个月\n禁发地区：北京市,广东省,西藏自治区\n")
        self.assertEqual(api_nav.key_facts_from_detail(body), [
            {"label": "合约", "value": "12个月"},
            {"label": "禁发", "value": "3地"},
            {"label": "年龄", "value": "18-65周岁"},
            {"label": "配送", "value": "菜鸟/京东/邮政随机"},
            {"label": "激活", "value": "快递激活"},
        ])

    def test_key_facts_missing_values_and_truncation(self):
        self.assertEqual(api_nav.key_facts_from_detail("套餐资费：29元/月"), [])
        body = "合约期限：长期有效不限期数且随套餐持续自动续约\n禁发地区：\n"
        facts = api_nav.key_facts_from_detail(body, max_chars=6)
        self.assertEqual(facts, [{"label": "合约", "value": "长期有效不限…"}])
        self.assertEqual(api_nav.key_facts_from_detail(body, max_items=0), [])

    def test_term_fact_only_exact_patterns_and_not_same_price(self):
        self.assertIsNone(api_nav.term_fact_from_detail("次月起叠加10元减免包。", "19"))
        self.assertIsNone(api_nav.term_fact_from_detail("次月起每月返10元赠金。", "19"))
        self.assertIsNone(api_nav.term_fact_from_detail("次月起41元200G通用流量。", "41"))
        self.assertEqual(
            api_nav.term_fact_from_detail("次月起41元200G通用流量。", "29"),
            {"label": "期限", "value": "次月起41元"},
        )
        self.assertEqual(
            api_nav.term_fact_from_detail("第7个月起39元200G+300分钟。", "19"),
            {"label": "期限", "value": "第7个月起39元"},
        )
        self.assertIsNone(api_nav.term_fact_from_detail("次月起全额收取，资源全量提供。"))

    def test_term_fact_takes_earliest_changed_price(self):
        body = "首月优惠19元。次月起19元继续。第7个月起39元恢复原资费。次月起49元另计。"
        self.assertEqual(
            api_nav.term_fact_from_detail(body, "19"),
            {"label": "期限", "value": "第7个月起39元"},
        )

    def test_key_facts_place_term_after_contract(self):
        body = ("合约期限：12个月\n次月起41元200G通用流量。\n禁发地区：广东省,河南省\n"
                "年龄要求：18-65周岁\n配送方式：菜鸟\n激活方式：快递激活\n")
        facts = api_nav.key_facts_from_detail(body, current_price="29")
        self.assertEqual([f["label"] for f in facts],
                         ["合约", "期限", "禁发", "年龄", "配送", "激活"])
        self.assertEqual(facts[1], {"label": "期限", "value": "次月起41元"})

    def test_current_price_from_tags_exact_only(self):
        self.assertEqual(api_nav.current_price_from_tags(["联通套餐", "29元/月", "192G通用"]), "29")
        self.assertIsNone(api_nav.current_price_from_tags(["约29元/月", "29元每月"]))


def urllib_parse_qs(url):
    from urllib.parse import parse_qs, urlsplit
    return parse_qs(urlsplit(url).query)


if __name__ == "__main__":
    unittest.main()
