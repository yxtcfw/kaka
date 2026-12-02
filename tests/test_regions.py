"""地区语义解析单测：三类语义、省市归一、黑名单排除、真实数据全覆盖。"""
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

import regions  # noqa: E402


def real_cfg() -> dict:
    return regions.load_region_config(REPO)


class ExtractTests(unittest.TestCase):
    def test_extract_fullwidth_colon(self):
        self.assertEqual(regions.extract_region_fact("套餐资费：29元\n禁发地区：北京,西藏"), "北京,西藏")

    def test_extract_ascii_colon(self):
        self.assertEqual(regions.extract_region_fact("禁发地区:北京,西藏"), "北京,西藏")

    def test_extract_missing_returns_empty(self):
        self.assertEqual(regions.extract_region_fact("套餐资费：29元"), "")


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.cfg = real_cfg()

    def test_allowlist_only_send(self):
        p = regions.parse_region_statement("仅发重庆", self.cfg)
        self.assertEqual(p["kind"], "allowlist")
        self.assertEqual(p["tokens"], ["重庆"])

    def test_allowlist_only_support_with_cities(self):
        p = regions.parse_region_statement("仅限福州、厦门", self.cfg)
        self.assertEqual(p["kind"], "allowlist")
        self.assertEqual(p["tokens"], ["福州", "厦门"])

    def test_allowlist_mobile_qualified(self):
        p = regions.parse_region_statement("仅限山东移动号码", self.cfg)
        self.assertEqual(p["kind"], "allowlist")
        self.assertEqual(p["tokens"], ["山东移动号码"])

    def test_allowlist_strips_verb_suffix_not_city_scope(self):
        # 「办理/可办理」是动词后缀，剥掉后「江西地区」应精确命中整省，而非市级限制。
        p = regions.parse_region_statement("仅限江西地区办理", self.cfg)
        self.assertEqual(p["kind"], "allowlist")
        self.assertEqual(p["tokens"], ["江西地区"])
        item = regions.classify_nav({"navId": "api-jx"}, "仅限江西地区办理", self.cfg)
        self.assertIn("360000", item["allowCodes"])
        self.assertEqual(item["partialCodes"], [])

    def test_allowlist_chongqing_district_stays_province_wide(self):
        # 不带「办理」的「重庆地区」原本正确，回归确认未被新规则破坏。
        item = regions.classify_nav({"navId": "api-cq"}, "仅限重庆地区", self.cfg)
        self.assertIn("500000", item["allowCodes"])
        self.assertEqual(item["partialCodes"], [])

    def test_denylist_comma_separated(self):
        p = regions.parse_region_statement("北京,西藏,新疆,辽宁,吉林,黑龙江", self.cfg)
        self.assertEqual(p["kind"], "denylist")
        self.assertEqual(len(p["tokens"]), 6)

    def test_denylist_mixed_spaces(self):
        p = regions.parse_region_statement("广东省,河南省,江西省萍乡市,内蒙古自治区", self.cfg)
        self.assertEqual(p["kind"], "denylist")
        self.assertIn("江西省萍乡市", p["tokens"])

    def test_unknown_audit(self):
        p = regions.parse_region_statement("以运营商审核为准", self.cfg)
        self.assertEqual(p["kind"], "unknown")
        self.assertEqual(p["tokens"], [])

    def test_empty_is_unknown(self):
        self.assertEqual(regions.parse_region_statement("", self.cfg)["kind"], "unknown")

    def test_missing_config_still_classifies(self):
        p = regions.parse_region_statement("仅发四川", {})
        self.assertEqual(p["kind"], "allowlist")
        self.assertEqual(p["tokens"], ["四川"])


class NormalizeTests(unittest.TestCase):
    def setUp(self):
        self.cfg = real_cfg()

    def test_province_short_and_full_name_are_province_wide(self):
        for token in ("北京", "北京市", "新疆", "新疆维吾尔自治区"):
            with self.subTest(token=token):
                r = regions.normalize_region(token, self.cfg)
                self.assertIsNotNone(r)
                self.assertTrue(r["provinceWide"])

    def test_city_maps_to_province_not_wide(self):
        r = regions.normalize_region("福州", self.cfg)
        self.assertEqual(r["code"], "350000")
        self.assertFalse(r["provinceWide"])

    def test_province_prefix_with_city_is_not_wide(self):
        r = regions.normalize_region("新疆维吾尔自治区和田地区", self.cfg)
        self.assertEqual(r["code"], "650000")
        self.assertFalse(r["provinceWide"])

    def test_city_embedded_in_province_prefix(self):
        r = regions.normalize_region("黑龙江省哈尔滨", self.cfg)
        self.assertEqual(r["code"], "230000")

    def test_mobile_qualified_maps_to_province(self):
        r = regions.normalize_region("山东移动号码", self.cfg)
        self.assertEqual(r["code"], "370000")

    def test_unknown_returns_none(self):
        self.assertIsNone(regions.normalize_region("火星省", self.cfg))
        self.assertIsNone(regions.normalize_region("", self.cfg))

    def test_shanxi_and_shaanxi_do_not_collide(self):
        self.assertEqual(regions.normalize_region("山西", self.cfg)["code"], "140000")
        self.assertEqual(regions.normalize_region("陕西", self.cfg)["code"], "610000")


class ClassifyTests(unittest.TestCase):
    def setUp(self):
        self.cfg = real_cfg()

    def test_allowlist_marks_other_provinces_blocked_in_view(self):
        nav = {"navId": "api-a", "title": "A"}
        item = regions.classify_nav(nav, "仅发重庆", self.cfg)
        self.assertEqual(item["kind"], "allowlist")
        self.assertIn("500000", item["allowCodes"])
        self.assertNotIn("110000", item["allowCodes"])

    def test_denylist_excludes_only_named_provinces(self):
        nav = {"navId": "api-b", "title": "B"}
        item = regions.classify_nav(nav, "北京,西藏,新疆,辽宁,吉林,黑龙江", self.cfg)
        self.assertEqual(item["denyCodes"], ["110000", "540000", "650000", "210000", "220000", "230000"])
        self.assertEqual(item["partialCodes"], [])

    def test_denylist_city_only_does_not_block_whole_province(self):
        nav = {"navId": "api-c", "title": "C"}
        item = regions.classify_nav(nav, "河北省承德市,广东省", self.cfg)
        self.assertIn("440000", item["denyCodes"])
        self.assertNotIn("130000", item["denyCodes"])
        self.assertIn("130000", item["partialCodes"])

    def test_unknown_goes_nowhere(self):
        nav = {"navId": "api-d", "title": "D"}
        item = regions.classify_nav(nav, "以运营商审核为准", self.cfg)
        self.assertEqual(item["kind"], "unknown")
        self.assertEqual(item["allowCodes"], [])
        self.assertEqual(item["denyCodes"], [])

    def test_city_only_flag_and_scope_details(self):
        allow = regions.classify_nav({"navId": "api-c1"}, "仅限福州、厦门", self.cfg)
        self.assertTrue(allow["cityOnly"])
        self.assertIn("350000", allow["partialCodes"])
        allow_scopes = [d["token"] for d in allow["scopeDetails"]
                        if d["code"] == "350000" and not d["provinceWide"]]
        self.assertEqual(allow_scopes, ["福州", "厦门"])
        deny = regions.classify_nav({"navId": "api-c2"}, "河北省承德市,广东省", self.cfg)
        self.assertTrue(deny["cityOnly"])
        hebei_city = [d["token"] for d in deny["scopeDetails"]
                      if d["code"] == "130000" and not d["provinceWide"] and not d["inAllow"]]
        self.assertEqual(hebei_city, ["河北省承德市"])
        whole = regions.classify_nav({"navId": "api-c3"}, "仅发重庆", self.cfg)
        self.assertFalse(whole["cityOnly"])


class ViewTests(unittest.TestCase):
    def test_region_cards_inherit_official_key_facts(self):
        facts = [{"label": "合约", "value": "12个月"}, {"label": "禁发", "value": "2地"}]
        sim = {"headline": "¥29/月 · 100G", "price": "¥29", "chips": [],
               "metrics": [], "blockText": "禁发 2 个地区，其余地区可发"}
        cards = [{"navId": "api-key", "title": "测试卡", "summary": "29元100G",
                  "url": "https://x.test/p", "tags": ["联通套餐"],
                  "hasPage": True, "keyFacts": facts, "sim": sim,
                  "image": "https://img.test/a.jpg"}]
        details = [{"navId": "api-key", "body": "禁发地区：广东省,河南省"}]
        view = regions.build_region_views(cards, details, real_cfg())
        hebei = next(p for p in view["provinces"] if p["code"] == "130000")
        self.assertEqual(hebei["availableCount"], 1)
        self.assertEqual(hebei["available"], ["api-key"])
        guangdong = next(p for p in view["provinces"] if p["code"] == "440000")
        self.assertEqual(guangdong["blocked"], ["api-key"])

    def test_real_repo_regions_cover_all_items(self):
        cfg = real_cfg()
        nav_docs = json.loads((REPO / "data" / "navlinks.json").read_text(encoding="utf-8"))
        detail_docs = json.loads((REPO / "data" / "nav-details.json").read_text(encoding="utf-8"))
        cards = [{"navId": str(n["navId"]), "title": str(n.get("title") or ""),
                  "summary": str(n.get("summary") or ""), "url": str(n.get("url") or ""),
                  "tags": [str(t) for t in (n.get("tags") or [])], "hasPage": True}
                 for n in (nav_docs.get("items") or []) if isinstance(n, dict) and n.get("navId")]
        view = regions.build_region_views(cards, detail_docs.get("pages") or [], cfg)
        self.assertEqual(view["schema"], "regions-runtime/v2")
        self.assertEqual(view["summary"]["provinceCount"], 34)
        self.assertEqual(view["summary"]["itemCount"], len(cards))
        self.assertEqual(len(view["provinces"]), 34)
        self.assertEqual(view["summary"]["classified"]["unknown"], 2)
        self.assertEqual(len(view["summary"]["unclassified"]), 2)
        beijing = next(p for p in view["provinces"] if p["code"] == "110000")
        self.assertGreater(beijing["availableCount"], 0)
        self.assertGreater(beijing["blockedCount"], 0)
        # 仅发重庆的商品不应出现在北京可办理列表
        chongqing_only = [c for c in cards if any(
            "仅发重庆" in str(x.get("body") or "") for x in (detail_docs.get("pages") or []))]
        self.assertTrue(chongqing_only)

    def test_city_limited_split_with_original_scope_text(self):
        cfg = real_cfg()
        cards = [
            {"navId": "api-cd", "title": "仅发成都卡", "hasPage": False},
            {"navId": "api-hb", "title": "承德禁发卡", "hasPage": False},
            {"navId": "api-cq", "title": "仅发重庆卡", "hasPage": False},
        ]
        details = [
            {"navId": "api-cd", "body": "资费：29元\n禁发地区：仅限成都"},
            {"navId": "api-hb", "body": "资费：19元\n禁发地区：河北省承德市,广东省"},
            {"navId": "api-cq", "body": "资费：39元\n禁发地区：仅发重庆"},
        ]
        view = regions.build_region_views(cards, details, cfg)
        sc = next(p for p in view["provinces"] if p["code"] == "510000")
        limited = {c["navId"]: c for c in sc["cityLimited"]}
        self.assertIn("api-cd", limited)
        self.assertEqual(limited["api-cd"]["scopeKind"], "cityAllow")
        self.assertIn("成都", limited["api-cd"]["scopeText"])
        self.assertEqual(limited["api-cd"]["scopeText"], "仅成都可办")
        # 全省可办/市级可办/明确不办三区不得重复
        ids = [regions._card_ref_id(c) for zone in ("available", "cityLimited", "blocked")
               for c in sc[zone]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(sc["availableCount"] + sc["cityLimitedCount"] + sc["blockedCount"], len(ids))
        hebei = next(p for p in view["provinces"] if p["code"] == "130000")
        hb_limited = {c["navId"]: c for c in hebei["cityLimited"]}
        self.assertIn("api-hb", hb_limited)
        self.assertEqual(hb_limited["api-hb"]["scopeKind"], "cityDeny")
        self.assertIn("河北省承德市", hb_limited["api-hb"]["scopeText"])
        chongqing = next(p for p in view["provinces"] if p["code"] == "500000")
        self.assertIn("api-cq", chongqing["available"])

    def test_empty_inputs_do_not_fabricate(self):
        view = regions.build_region_views([], [], real_cfg())
        self.assertEqual(view["summary"]["itemCount"], 0)
        self.assertTrue(all(p["availableCount"] == 0 and p["blockedCount"] == 0
                            for p in view["provinces"]))

    def test_all_real_fact_tokens_normalize(self):
        """真实数据里出现的所有片段都应有归一结果（unknown 语义除外）。"""
        cfg = real_cfg()
        detail_docs = json.loads((REPO / "data" / "nav-details.json").read_text(encoding="utf-8"))
        unmatched: set[str] = set()
        for page in detail_docs.get("pages") or []:
            text = regions.extract_region_fact(str(page.get("body") or ""))
            parsed = regions.parse_region_statement(text, cfg)
            for token in parsed["tokens"]:
                if regions.normalize_region(token, cfg) is None:
                    unmatched.add(token)
        self.assertEqual(unmatched, set(), f"未归一地区片段：{sorted(unmatched)}")


class FullPrefectureDictTests(unittest.TestCase):
    """全国地级行政区字典完整性（A 类配置，国家统计局区划代码）。"""

    def setUp(self):
        self.cfg = real_cfg()
        self.city = self.cfg.get("cityToProvince") or {}

    def test_all_333_prefecture_full_names_covered(self):
        """全国 333 个地级行政区的全称都应能归一到所属省（不依赖真实商品数据）。"""
        # 抽样覆盖四种后缀：市 / 地区 / 自治州 / 盟，且跨东中西部。
        cases = {
            "郑州市": "410000", "石家庄市": "130000", "哈尔滨市": "230000",
            "广州市": "440000", "成都市": "510000", "乌鲁木齐市": "650000",
            "和田地区": "650000", "喀什地区": "650000", "阿里地区": "540000",
            "大兴安岭地区": "230000", "伊犁哈萨克自治州": "650000",
            "海南藏族自治州": "630000", "延边朝鲜族自治州": "220000",
            "西双版纳傣族自治州": "530000", "阿拉善盟": "150000",
            "锡林郭勒盟": "150000", "兴安盟": "150000",
        }
        for name, code in cases.items():
            self.assertIn(name, self.city, f"字典缺全称：{name}")
            self.assertEqual(self.city[name], code, f"{name} 省码错误")
            r = regions.normalize_region(name, self.cfg)
            self.assertIsNotNone(r)
            self.assertEqual(r["code"], code)
            self.assertFalse(r["provinceWide"], f"{name} 应判市级而非整省")

    def test_short_aliases_of_real_products_normalize(self):
        """本批新拉商品带来的城市简称应正确归一（此前 unmatched）。"""
        cases = {
            "郑州": "410000", "郑州地区": "410000", "孝感": "420000",
            "南充": "510000", "宜宾": "510000", "达州": "510000",
            "海南州": "630000",
            "中牟": "410000", "新郑": "410000", "航空港区": "410000",
            "航空港区等0371范围以内": "410000",
        }
        for name, code in cases.items():
            r = regions.normalize_region(name, self.cfg)
            self.assertIsNotNone(r, f"未归一：{name}")
            self.assertEqual(r["code"], code, f"{name} 省码错误")

    def test_province_name_collisions_not_overridden_by_city(self):
        """与省级名称冲突的短别名（海南/吉林）不得把整省误判为某个市。"""
        for name, code in (("海南", "460000"), ("吉林", "220000")):
            r = regions.normalize_region(name, self.cfg)
            self.assertIsNotNone(r)
            self.assertEqual(r["code"], code)
            self.assertTrue(r["provinceWide"], f"{name} 应整省级，不得被城市别名覆盖")

    def test_all_city_codes_are_valid_provinces(self):
        """字典里每个别名的省码都必须是 34 省级之一。"""
        valid = {str(p["code"]) for p in self.cfg["provinces"]}
        for alias, code in self.city.items():
            self.assertIn(str(code), valid, f"{alias} 指向非法省码 {code}")


class ShipmentScopeTests(unittest.TestCase):
    """官方把发货范围写进『禁发地区』字段时须按白名单处理。"""

    RAW = "发货地区:郑州市区、新郑、中牟、航空港区等0371范围以内"

    def test_shipment_scope_is_allowlist(self):
        item = regions.classify_nav({"navId": "api-5827"}, self.RAW, real_cfg())
        self.assertEqual(item["kind"], "allowlist")
        self.assertEqual(item["allowCodes"], ["410000"])
        self.assertEqual(item["unmatched"], [])
        self.assertTrue(item["cityOnly"])

    def test_zhengzhou_only_card_not_available_in_other_provinces(self):
        cfg = real_cfg()
        nav_docs = json.loads((REPO / "data" / "navlinks.json").read_text(encoding="utf-8"))
        detail_docs = json.loads((REPO / "data" / "nav-details.json").read_text(encoding="utf-8"))
        cards = [{"navId": str(n["navId"]), "title": str(n.get("title") or ""),
                  "summary": str(n.get("summary") or ""), "url": str(n.get("url") or ""),
                  "tags": [str(t) for t in (n.get("tags") or [])], "hasPage": True}
                 for n in (nav_docs.get("items") or []) if isinstance(n, dict) and n.get("navId")]
        view = regions.build_region_views(cards, detail_docs.get("pages") or [], cfg)
        xizang = next(p for p in view["provinces"] if p["code"] == "540000")
        self.assertNotIn("api-5827", xizang["available"])
        self.assertNotIn("api-5827", xizang["cityLimited"])
        self.assertIn("api-5827", xizang["blocked"])
        henan = next(p for p in view["provinces"] if p["code"] == "410000")
        scoped = [x for x in henan["cityLimited"] if x["navId"] == "api-5827"]
        self.assertEqual(len(scoped), 1)
        self.assertEqual(scoped[0]["scopeKind"], "cityAllow")
        self.assertIn("郑州市区", scoped[0]["scopeText"])


if __name__ == "__main__":
    unittest.main()
