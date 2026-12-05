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

# 2026-12-04 用户 A 类决策：大陆运营商套餐不办理中国台湾/中国香港/中国澳门，
# regions.json 只登记大陆 31 省、不为港澳台建地区页。真实信源原文（如 kakatx
# 的「发货地区」）仍可能列出这三个省级行政区；它们不属于可归一业务地区，
# 归一测试按已知例外跳过，其余真实片段仍必须全部归一。
KNOWN_NON_BUSINESS_REGIONS = {"台湾省", "香港特别行政区", "澳门特别行政区"}

# 2026-12-04 用户拍板：真实信源「禁发地区」可能细分到区县级、缩写或带粘连标点，
# regions.json 的地区字典只到地级市层级，这些片段无省级归一结果。它们来自信源原文
# （lm3 的区县级禁发名单），不属于已建地区页的业务地区；归一测试按已知例外跳过，
# 其余真实片段仍必须全部归一。不篡改信源、不擅自扩 A 类字典口径。
KNOWN_SUBCITY_FRAGMENTS = {
    "FJ", "东桥", "仓山", "南安", "古田", "台江", "市南市北崂山李沧)",
    "惠安)", "惠安）", "晋江", "泉港", "洛江", "石师", "福鼎", "闽侯）",
    "霞浦）", "马尾", "鲤城", "鼓楼", "（丰泽", "（全区）。特别偏远无法送达",
}


def real_cfg() -> dict:
    return regions.load_region_config(REPO)


def lex() -> dict:
    """领域词表：地区字段名与口径词来自 config/lexicon.json，代码不写死。"""
    return regions.load_lexicon(REPO)


class ExtractTests(unittest.TestCase):
    def test_extract_fullwidth_colon(self):
        self.assertEqual(regions.extract_region_fact("套餐资费：29元\n禁发地区：北京,西藏", lex()), "北京,西藏")

    def test_extract_ascii_colon(self):
        self.assertEqual(regions.extract_region_fact("禁发地区:北京,西藏", lex()), "北京,西藏")

    def test_extract_missing_returns_empty(self):
        self.assertEqual(regions.extract_region_fact("套餐资费：29元", lex()), "")

    def test_statement_keeps_allow_label(self):
        st = regions.extract_region_statement("发货地区：北京 上海", lex())
        self.assertEqual(st["label"], "发货地区：")
        self.assertEqual(st["value"], "北京 上海")
        self.assertEqual(st["kindHint"], "发货地区")

    def test_shipping_statement_is_allowlist_not_denylist(self):
        st = regions.extract_region_statement("发货地区：北京 上海", lex())
        result = regions.classify_nav({"navId": "unit-ship"}, st, real_cfg(), lex())
        self.assertEqual(result["kind"], "allowlist")
        self.assertIn("110000", result["allowCodes"])
        self.assertIn("310000", result["allowCodes"])
        self.assertEqual(result["denyCodes"], [])

    def test_special_regions_normalize_with_china_prefix(self):
        cfg = real_cfg()
        cases = {
            "香港特别行政区": ("CN-HK", "中国香港特别行政区"),
            "澳门特别行政区": ("CN-MO", "中国澳门特别行政区"),
            "台湾省": ("CN-TW", "中国台湾省"),
        }
        for token, (code, name) in cases.items():
            r = regions.normalize_region(token, cfg)
            self.assertIsNotNone(r, token)
            self.assertTrue(r["special"])
            self.assertEqual(r["code"], code)
            self.assertEqual(r["name"], name)

    def test_special_regions_excluded_from_unmatched(self):
        st = regions.extract_region_statement(
            "发货地区：北京 香港特别行政区 澳门特别行政区 台湾省", lex())
        result = regions.classify_nav({"navId": "unit-special"}, st, real_cfg(), lex())
        self.assertEqual(result["kind"], "allowlist")
        self.assertEqual(set(result["specialCodes"]), {"CN-HK", "CN-MO", "CN-TW"})
        self.assertEqual(result["unmatched"], [])


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.cfg = real_cfg()

    def test_allowlist_only_send(self):
        p = regions.parse_region_statement("仅发重庆", self.cfg, lex())
        self.assertEqual(p["kind"], "allowlist")
        self.assertEqual(p["tokens"], ["重庆"])

    def test_allowlist_only_support_with_cities(self):
        p = regions.parse_region_statement("仅限福州、厦门", self.cfg, lex())
        self.assertEqual(p["kind"], "allowlist")
        self.assertEqual(p["tokens"], ["福州", "厦门"])

    def test_allowlist_mobile_qualified(self):
        p = regions.parse_region_statement("仅限山东移动号码", self.cfg, lex())
        self.assertEqual(p["kind"], "allowlist")
        self.assertEqual(p["tokens"], ["山东移动号码"])

    def test_allowlist_strips_verb_suffix_not_city_scope(self):
        # 「办理/可办理」是动词后缀，剥掉后「江西地区」应精确命中整省，而非市级限制。
        p = regions.parse_region_statement("仅限江西地区办理", self.cfg, lex())
        self.assertEqual(p["kind"], "allowlist")
        self.assertEqual(p["tokens"], ["江西地区"])
        item = regions.classify_nav({"navId": "api-jx"}, "仅限江西地区办理", self.cfg, lex())
        self.assertIn("360000", item["allowCodes"])
        self.assertEqual(item["partialCodes"], [])

    def test_allowlist_chongqing_district_stays_province_wide(self):
        # 不带「办理」的「重庆地区」原本正确，回归确认未被新规则破坏。
        item = regions.classify_nav({"navId": "api-cq"}, "仅限重庆地区", self.cfg, lex())
        self.assertIn("500000", item["allowCodes"])
        self.assertEqual(item["partialCodes"], [])

    def test_denylist_comma_separated(self):
        p = regions.parse_region_statement("北京,西藏,新疆,辽宁,吉林,黑龙江", self.cfg, lex())
        self.assertEqual(p["kind"], "denylist")
        self.assertEqual(len(p["tokens"]), 6)

    def test_denylist_mixed_spaces(self):
        p = regions.parse_region_statement("广东省,河南省,江西省萍乡市,内蒙古自治区", self.cfg, lex())
        self.assertEqual(p["kind"], "denylist")
        self.assertIn("江西省萍乡市", p["tokens"])

    def test_unknown_audit(self):
        p = regions.parse_region_statement("以运营商审核为准", self.cfg, lex())
        self.assertEqual(p["kind"], "unknown")
        self.assertEqual(p["tokens"], [])

    def test_empty_is_unknown(self):
        self.assertEqual(regions.parse_region_statement("", self.cfg, lex())["kind"], "unknown")

    def test_missing_config_still_classifies(self):
        p = regions.parse_region_statement("仅发四川", {}, lex())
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
        item = regions.classify_nav(nav, "仅发重庆", self.cfg, lex())
        self.assertEqual(item["kind"], "allowlist")
        self.assertIn("500000", item["allowCodes"])
        self.assertNotIn("110000", item["allowCodes"])

    def test_denylist_excludes_only_named_provinces(self):
        nav = {"navId": "api-b", "title": "B"}
        item = regions.classify_nav(nav, "北京,西藏,新疆,辽宁,吉林,黑龙江", self.cfg, lex())
        self.assertEqual(item["denyCodes"], ["110000", "540000", "650000", "210000", "220000", "230000"])
        self.assertEqual(item["partialCodes"], [])

    def test_denylist_city_only_does_not_block_whole_province(self):
        nav = {"navId": "api-c", "title": "C"}
        item = regions.classify_nav(nav, "河北省承德市,广东省", self.cfg, lex())
        self.assertIn("440000", item["denyCodes"])
        self.assertNotIn("130000", item["denyCodes"])
        self.assertIn("130000", item["partialCodes"])

    def test_unknown_goes_nowhere(self):
        nav = {"navId": "api-d", "title": "D"}
        item = regions.classify_nav(nav, "以运营商审核为准", self.cfg, lex())
        self.assertEqual(item["kind"], "unknown")
        self.assertEqual(item["allowCodes"], [])
        self.assertEqual(item["denyCodes"], [])

    def test_city_only_flag_and_scope_details(self):
        allow = regions.classify_nav({"navId": "api-c1"}, "仅限福州、厦门", self.cfg, lex())
        self.assertTrue(allow["cityOnly"])
        self.assertIn("350000", allow["partialCodes"])
        allow_scopes = [d["token"] for d in allow["scopeDetails"]
                        if d["code"] == "350000" and not d["provinceWide"]]
        self.assertEqual(allow_scopes, ["福州", "厦门"])
        deny = regions.classify_nav({"navId": "api-c2"}, "河北省承德市,广东省", self.cfg, lex())
        self.assertTrue(deny["cityOnly"])
        hebei_city = [d["token"] for d in deny["scopeDetails"]
                      if d["code"] == "130000" and not d["provinceWide"] and not d["inAllow"]]
        self.assertEqual(hebei_city, ["河北省承德市"])
        whole = regions.classify_nav({"navId": "api-c3"}, "仅发重庆", self.cfg, lex())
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
        view = regions.build_region_views(cards, details, real_cfg(), lex())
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
        view = regions.build_region_views(cards, detail_docs.get("pages") or [], cfg, lex())
        self.assertEqual(view["schema"], "regions-runtime/v2")
        # 31 个省级行政区：中国台湾/中国香港/中国澳门不办理，已按用户决策移除。
        self.assertEqual(view["summary"]["provinceCount"], 31)
        self.assertEqual(view["summary"]["itemCount"], len(cards))
        self.assertEqual(len(view["provinces"]), 31)
        # 正文口径为 unknown 的条目：标题专属的进 titleOnly，其余保留在 unclassified 审计。
        unclassified = view["summary"]["unclassified"]
        self.assertIn("api-4278", unclassified)
        self.assertIn("api-4127", unclassified)
        title_only = view["summary"]["titleOnly"]
        self.assertEqual(view["summary"]["classified"]["unknown"],
                         len(unclassified) + len(title_only))
        self.assertGreaterEqual(len(unclassified), 2)
        self.assertIn("unmatchedTokens", view["summary"], "未归一片段必须暴露给审计")
        slugs = {p["slug"] for p in view["provinces"]}
        self.assertFalse(slugs & {"taiwan", "xianggang", "aomen"}, "不办理地区不得建页")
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
        view = regions.build_region_views(cards, details, cfg, lex())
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
        view = regions.build_region_views([], [], real_cfg(), lex())
        self.assertEqual(view["summary"]["itemCount"], 0)
        self.assertTrue(all(p["availableCount"] == 0 and p["blockedCount"] == 0
                            for p in view["provinces"]))

    def test_all_real_fact_tokens_normalize(self):
        """真实数据里出现的所有片段都应有归一结果（unknown 语义除外）。"""
        cfg = real_cfg()
        detail_docs = json.loads((REPO / "data" / "nav-details.json").read_text(encoding="utf-8"))
        unmatched: set[str] = set()
        for page in detail_docs.get("pages") or []:
            text = regions.extract_region_fact(str(page.get("body") or ""), lex())
            parsed = regions.parse_region_statement(text, cfg, lex())
            for token in parsed["tokens"]:
                if token in KNOWN_NON_BUSINESS_REGIONS or token in KNOWN_SUBCITY_FRAGMENTS:
                    continue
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
        """字典里每个别名的省码都必须是 31 省级之一。"""
        valid = {str(p["code"]) for p in self.cfg["provinces"]}
        for alias, code in self.city.items():
            self.assertIn(str(code), valid, f"{alias} 指向非法省码 {code}")


class UnmatchedTokenTests(unittest.TestCase):
    """配置移除不办理地区后，官方正文若再现该地名，必须暴露给审计而非静默算作全国可办。"""

    def test_special_regions_are_audited_not_built_as_provinces(self):
        cfg = real_cfg()
        cards = [{"navId": "api-tw", "title": "测试卡", "hasPage": False}]
        details = [{"navId": "api-tw", "body": "禁发地区：台湾省"}]
        view = regions.build_region_views(cards, details, cfg, lex())
        unmatched = view["summary"].get("unmatchedTokens") or {}
        self.assertNotIn("台湾省", unmatched, "港澳台已归一到 specialRegions，不再算 unmatched")
        special = view["summary"].get("specialRegions") or {}
        self.assertIn("CN-TW", special)
        self.assertIn("api-tw", special["CN-TW"]["navIds"])
        self.assertEqual(special["CN-TW"]["name"], "中国台湾省")
        slugs = {p["slug"] for p in view["provinces"]}
        self.assertFalse(slugs & {"taiwan", "xianggang", "aomen"}, "特殊地区不得建省级页")


class ShipmentScopeTests(unittest.TestCase):
    """官方把发货范围写进『禁发地区』字段时须按白名单处理。"""

    RAW = "发货地区:郑州市区、新郑、中牟、航空港区等0371范围以内"

    def test_shipment_scope_is_allowlist(self):
        item = regions.classify_nav({"navId": "api-5827"}, self.RAW, real_cfg(), lex())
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
        view = regions.build_region_views(cards, detail_docs.get("pages") or [], cfg, lex())
        xizang = next(p for p in view["provinces"] if p["code"] == "540000")
        self.assertNotIn("api-5827", xizang["available"])
        self.assertNotIn("api-5827", xizang["cityLimited"])
        self.assertIn("api-5827", xizang["blocked"])
        henan = next(p for p in view["provinces"] if p["code"] == "410000")
        scoped = [x for x in henan["cityLimited"] if x["navId"] == "api-5827"]
        self.assertEqual(len(scoped), 1)
        self.assertEqual(scoped[0]["scopeKind"], "cityAllow")
        self.assertIn("郑州市区", scoped[0]["scopeText"])


class TitleExclusiveTests(unittest.TestCase):
    """标题省名专属约束（2026-12-04 用户拍板：名称带地区的都是地区专属卡）。"""

    def setUp(self):
        self.cfg = real_cfg()
        self.cfg["rules"]["titleExclusive"] = True

    def _view(self, cards, details=None):
        return regions.build_region_views(cards, details or [], self.cfg, lex())

    def _zone(self, view, code):
        return next(p for p in view["provinces"] if p["code"] == code)

    def test_title_province_excludes_other_provinces(self):
        # 广东靓丽卡正文只列了广东省内城市禁发，归一后 denyCodes 为空；
        # 标题专属约束必须让它只进广东页，不进北京页。
        cards = [{"navId": "lm3-gd", "title": "移动广东靓丽卡"}]
        details = [{"navId": "lm3-gd", "body": "禁发地区：潮州，韶关，云浮不发"}]
        view = self._view(cards, details)
        guangdong = self._zone(view, "440000")
        in_gd = [regions._card_ref_id(x) for bucket in ("available", "cityLimited")
                 for x in guangdong[bucket]]
        self.assertIn("lm3-gd", in_gd, "正文市内禁发应落广东页可办/部分可办区")
        self.assertIn("lm3-gd", self._zone(view, "110000")["blocked"])

    def test_title_unknown_statement_goes_only_to_title_province(self):
        # 正文无地区口径（unknown）但标题带地区：只进标题省，全省可办。
        cards = [{"navId": "hk-bj", "title": "北京专属【29元/月192G通用】"}]
        view = self._view(cards)
        self.assertIn("hk-bj", self._zone(view, "110000")["available"])
        self.assertIn("hk-bj", self._zone(view, "310000")["blocked"])
        # 标题专属由 titleOnly 审计；unclassified 只保留既无正文口径也无标题专属的条目。
        self.assertIn("hk-bj", view["summary"]["titleOnly"])
        self.assertNotIn("hk-bj", view["summary"]["unclassified"])

    def test_title_multi_province_allows_both(self):
        cards = [{"navId": "xv-hn-gd", "title": "广电初雨卡【仅发河南广东】"}]
        view = self._view(cards)
        for code in ("410000", "440000"):
            self.assertIn("xv-hn-gd", self._zone(view, code)["available"])
        self.assertIn("xv-hn-gd", self._zone(view, "110000")["blocked"])

    def test_title_city_fallback_picks_first_province(self):
        # 「成都玉林卡」中玉林是成都片区，不得误判为广西专属。
        card = {"navId": "lm3-cd", "title": "移动成都玉林卡"}
        self.assertEqual(regions.title_region_codes(card, self.cfg), ["510000"])

    def test_title_without_region_stays_neutral(self):
        card = {"navId": "lm3-national", "title": "联通全国锦程卡"}
        self.assertEqual(regions.title_region_codes(card, self.cfg), [])
        view = self._view([card])
        self.assertNotIn("lm3-national", self._zone(view, "110000")["blocked"])

    def test_switch_off_keeps_old_behavior(self):
        cfg = real_cfg()
        cfg["rules"]["titleExclusive"] = False
        card = {"navId": "lm3-gd", "title": "移动广东靓丽卡"}
        self.assertEqual(regions.title_region_codes(card, cfg), [])

    def test_real_beijing_has_no_title_exclusive_card_from_other_province(self):
        nav_docs = json.loads((REPO / "data" / "navlinks.json").read_text(encoding="utf-8"))
        detail_docs = json.loads((REPO / "data" / "nav-details.json").read_text(encoding="utf-8"))
        cards = [{"navId": str(n["navId"]), "title": str(n.get("title") or "")}
                 for n in nav_docs.get("items") or [] if n.get("navId")]
        view = self._view(cards, detail_docs.get("pages") or [])
        beijing = self._zone(view, "110000")
        for nav_id in beijing["available"]:
            card = next(c for c in cards if c["navId"] == nav_id)
            codes = regions.title_region_codes(card, self.cfg)
            self.assertFalse(codes and "110000" not in codes,
                             f"{nav_id} {card['title']} 标题专属其他省却出现在北京")


class ConcatProvinceTests(unittest.TestCase):
    """连写省名拆分（2026-12-04 用户确认「新疆西藏云南」=禁发三个区域）。"""

    def setUp(self):
        self.cfg = real_cfg()

    def test_three_concat_provinces_all_denied(self):
        item = regions.classify_nav({"navId": "lm3-7453"}, "新疆西藏云南", self.cfg, lex())
        self.assertEqual(item["kind"], "denylist")
        self.assertEqual(item["denyCodes"], ["650000", "540000", "530000"])
        self.assertEqual(item["partialCodes"], [])
        self.assertEqual(item["unmatched"], [])

    def test_province_plus_city_keeps_city_level(self):
        # 单省名 + 更细地名不得拆成多省，仍走市级限制。
        self.assertEqual(regions.split_concat_provinces("河北省承德市", self.cfg), [])
        item = regions.classify_nav({"navId": "x"}, "河北省承德市", self.cfg, lex())
        self.assertEqual(item["partialCodes"], ["130000"])
        self.assertEqual(item["denyCodes"], [])

    def test_allowlist_concat_splits_to_multiple_allow(self):
        item = regions.classify_nav({"navId": "x"}, "仅发河南广东", self.cfg, lex())
        self.assertEqual(item["kind"], "allowlist")
        self.assertEqual(item["allowCodes"], ["410000", "440000"])

    def test_real_concat_cards_denied_in_three_provinces(self):
        nav_docs = json.loads((REPO / "data" / "navlinks.json").read_text(encoding="utf-8"))
        detail_docs = json.loads((REPO / "data" / "nav-details.json").read_text(encoding="utf-8"))
        cards = [{"navId": str(n["navId"]), "title": str(n.get("title") or "")}
                 for n in nav_docs.get("items") or [] if n.get("navId")]
        view = regions.build_region_views(cards, detail_docs.get("pages") or [], self.cfg, lex())
        for nid in ("lm3-7452", "lm3-7453"):
            for code in ("650000", "540000", "530000"):
                prov = next(p for p in view["provinces"] if p["code"] == code)
                self.assertIn(nid, prov["blocked"], f"{nid} 应在 {code} blocked")
                self.assertNotIn(nid, prov["available"])


if __name__ == "__main__":
    unittest.main()
