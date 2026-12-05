"""5 个分销店铺源的注入式单测：零真实网络、零写真实仓库。

验证重点：接口响应解析 → nav 卡片映射 → 判重合并 → 多源编排不互相阻断。
"""
from __future__ import annotations

import json
import sys
import tempfile
import urllib.parse
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import catalog  # noqa: E402
import sync_catalog  # noqa: E402
from catalog import _common as C  # noqa: E402
from catalog import haoka87, haomifi, kakatx, lm3, xv1  # noqa: E402


def make_root(sources: list[str]) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="catalog-stores-"))
    (tmp / "config").mkdir()
    (tmp / "data").mkdir()
    reg = {"schema": "catalog-sources/v1", "default": sources[0],
           "sources": {s: {"adapter": s} for s in sources}}
    (tmp / "config" / "catalog-sources.json").write_text(
        json.dumps(reg, ensure_ascii=False), encoding="utf-8")
    (tmp / "data" / "navlinks.json").write_text(
        json.dumps({"schema": "navlinks/v3", "items": []}, ensure_ascii=False), encoding="utf-8")
    return tmp


class UrlKeyTests(unittest.TestCase):
    def test_identity_and_tracking_params_not_in_key(self):
        a = "https://x.test/p?tk=u1&pro=9&utm_source=s"
        b = "https://x.test/p?tk=u2&pro=9&promoCode=abc"
        self.assertEqual(C.url_key(a), C.url_key(b))

    def test_hash_route_keeps_goods_id_drops_identity(self):
        """hash 路由 SPA 的商品 ID 在 fragment 里，必须进判重键；身份参数仍剔除。"""
        base = "https://x.test/shop/#/pages/detail/index"
        a = f"{base}?goods_id=6409&promoCode=zkBwYZ9d"
        b = f"{base}?goods_id=6400&promoCode=zkBwYZ9d"
        c = f"{base}?goods_id=6409&promoCode=OTHER&tk=u2"
        # 不同商品必须不相等（旧实现会把两者都归一成 https://x.test/shop）
        self.assertNotEqual(C.url_key(a), C.url_key(b))
        # 同商品不同推广身份仍视为同一条
        self.assertEqual(C.url_key(a), C.url_key(c))
        self.assertIn("goods_id=6409", C.url_key(a))


class EncodeTests(unittest.TestCase):
    def test_lm3_roundtrip(self):
        payload = {"page": 1, "name": "测试卡"}
        enc = lm3.encode_payload(payload, "mySecretKey123")
        self.assertNotIn("测试卡", enc)
        raw = json.dumps(enc)
        dec = lm3.decode_list_text(raw, {"secret": "mySecretKey123"})
        self.assertEqual(dec, payload)


class ParseTests(unittest.TestCase):
    def test_haoka87(self):
        items, count = haoka87.parse_list({"code": 0, "data": {"list": [
            {"id": 1, "name": "联通卡", "des": "39元150G", "promoCode": "zk"}]}})
        self.assertEqual(count, None)
        self.assertEqual(len(items), 1)
        nav = haoka87.map_item(items[0], {"promoCode": "zk"})
        self.assertEqual(nav["navId"], "haoka87-1")
        self.assertIn("promoCode=zk", nav["url"])
        self.assertEqual(nav["source"], "haoka87")

    def test_haoka87_detail_route_is_real_page(self):
        """haoka87 前端真实商品路由是 /pages/goods/index + goodsId（驼峰）；
        /pages/detail/index + goods_id 在路由表里不存在，会兜底到错误页，禁止再拼。"""
        nav = haoka87.map_item({"id": 6409, "name": "测试卡"},
                              {"detailBase": "https://lingqu.87haoka.cn/shop/#/pages/goods/index",
                               "promoCode": "zkBwYZ9d"})
        self.assertEqual(nav["url"],
                         "https://lingqu.87haoka.cn/shop/#/pages/goods/index?goodsId=6409&promoCode=zkBwYZ9d")
        self.assertIn("/pages/goods/index?goodsId=", nav["url"])
        self.assertNotIn("/pages/detail/index?", nav["url"])
        self.assertNotIn("goods_id=", nav["url"])

    def test_lm3_detail_route_is_real_page(self):
        """lm3 /about 强制 from + codeNumber 双参数，缺 from 前端 window.location=后台。
        from 是推广店铺标识（解码为 UUID），codeNumber 才是商品，两者独立。
        #/pages/detail/index?goods_id= 是不存在的 hash 路由，禁止再拼。"""
        nav = lm3.map_item({"id": 7453, "codeNumber": "56756", "name": "联通全国锦程卡"}, {})
        self.assertEqual(nav["navId"], "lm3-7453")
        self.assertEqual(
            nav["url"],
            "https://lm3.cn/about?from=3%40C%40%40roqropCr%3BrtCA%3BBBDC%3BoDD%3E%3BtAFGqort%3FBs%3F3%40C%40%40&codeNumber=56756")
        self.assertIn("from=", nav["url"])
        self.assertIn("codeNumber=56756", nav["url"])
        self.assertNotIn("/pages/detail/index?", nav["url"])
        self.assertNotIn("goods_id=", nav["url"])
        # from 串保留官方编码形态（裸 ?/; 会破坏 query 解析）
        self.assertIn("from=3%40C%40%40", nav["url"])
        self.assertIn("%3F3%40C%40%40&codeNumber=", nav["url"])
        # from 反解必须是 UUID（前端就是这么用的），否则仍会跳后台
        from_val = urllib.parse.parse_qs(urllib.parse.urlsplit(nav["url"]).query)["from"][0]
        shifted = "".join(chr((ord(c) - len("mySecretKey123") + 256) % 256) for c in from_val)
        self.assertEqual(json.loads(urllib.parse.unquote(urllib.parse.unquote(shifted))),
                         "dacdab5d-df53-4465-a660-f389cadf14e1")
        # codeNumber 缺失回退 id，双参数形态不变
        nav2 = lm3.map_item({"id": 7453, "name": "无码卡"}, {})
        self.assertTrue(nav2["url"].endswith("&codeNumber=7453"))
        # 同 from 不同 codeNumber → 不同 URL（from 只决定店铺身份）
        nav3 = lm3.map_item({"id": 7007, "codeNumber": "56418", "name": "黑桃卡"}, {})
        self.assertNotEqual(nav["url"], nav3["url"])
        self.assertEqual(nav["url"].split("&codeNumber=")[0], nav3["url"].split("&codeNumber=")[0])

    def test_lm3_monthly_fee_from_subname(self):
        """lm3 接口无结构化月租字段，从 subName 宣传语提取纯数字，与其他平台口径一致。"""
        # 标准形态：X元包...
        nav = lm3.map_item({"id": 7453, "codeNumber": "56756",
                            "subName": "全国锦程卡39元包150G+200分钟"}, {})
        self.assertEqual(nav["spec"]["monthlyFee"], "39")
        # 小数月租
        nav2 = lm3.map_item({"id": 1, "subName": "某卡29.9元包100G"}, {})
        self.assertEqual(nav2["spec"]["monthlyFee"], "29.9")
        # 无元字/空 → 不编造，spec 无 monthlyFee 键
        nav3 = lm3.map_item({"id": 2, "subName": "不限量套餐"}, {})
        self.assertNotIn("monthlyFee", nav3["spec"])
        nav4 = lm3.map_item({"id": 3}, {})
        self.assertNotIn("monthlyFee", nav4["spec"])
        # 提取函数本身
        self.assertEqual(lm3.extract_monthly_fee({"subName": "卡58元/月"}), "58")
        self.assertIsNone(lm3.extract_monthly_fee({"name": "无价格卡"}))

    def test_lm3_flow_and_minutes_from_subname(self):
        """lm3 宣传语 → generalFlow / voiceMinutes；元/分钟单价不得当分钟数。"""
        nav = lm3.map_item({"id": 7453, "subName": "全国锦程卡39元包150G+200分钟+会员"}, {})
        self.assertEqual(nav["spec"]["generalFlow"], "150")
        self.assertEqual(nav["spec"]["voiceMinutes"], "200")
        # 小数流量/分钟
        nav2 = lm3.map_item({"id": 1, "subName": "某卡29.9元包100.5G+300分钟"}, {})
        self.assertEqual(nav2["spec"]["generalFlow"], "100.5")
        self.assertEqual(nav2["spec"]["voiceMinutes"], "300")
        # 单价型：generalFlow 仍提取，voiceMinutes 不写
        nav3 = lm3.map_item({"id": 2, "subName": "广东靓丽卡39元包135G+0.19元/分钟"}, {})
        self.assertEqual(nav3["spec"]["generalFlow"], "135")
        self.assertNotIn("voiceMinutes", nav3["spec"])
        self.assertIsNone(lm3.extract_voice_minutes({"subName": "卡39元包135G+0.1元/分钟"}))
        # 无文本 → 都不编造
        nav4 = lm3.map_item({"id": 3}, {})
        self.assertNotIn("generalFlow", nav4["spec"])
        self.assertNotIn("voiceMinutes", nav4["spec"])
        self.assertIsNone(lm3.extract_general_flow({"name": "不限量卡"}))
        self.assertIsNone(lm3.extract_voice_minutes({"name": "不限量卡"}))

    def test_lm3_area_scope_exclusive_not_restricted(self):
        """「仅发X」属于地区专属可发范围，不得进 restrictedAreas 禁发字段。"""
        nav = lm3.map_item({"id": 1, "name": "联通湖北盛开卡",
                            "forbiddenArea": "仅发湖北"}, {})
        self.assertNotIn("restrictedAreas", nav["spec"])
        self.assertIn("可发:仅发湖北", nav["tags"])
        self.assertNotIn("禁发:仅发湖北", nav["tags"])
        body = lm3.build_detail_body({"otherRemarks": "激活方式：自行激活。",
                                      "forbiddenArea": "仅发湖北"})
        self.assertIn("可发地区：仅发湖北", body)
        self.assertNotIn("禁发地区：仅发湖北", body)
        # 真禁发清单仍保留
        nav2 = lm3.map_item({"id": 2, "name": "全国卡",
                             "forbiddenArea": "北京,西藏,新疆"}, {})
        self.assertEqual(nav2["spec"]["restrictedAreas"], ["北京,西藏,新疆"])
        self.assertIn("禁发:北京,西藏,新疆", nav2["tags"])
        # 带前缀的发货区域去前缀后归为可发
        scope, text = lm3.area_scope({"forbiddenArea": "发货区域：广州市,深圳市"})
        self.assertEqual(scope, "exclusive")
        self.assertEqual(text, "发货区域：广州市,深圳市")

    def test_xv1(self):
        items, _ = xv1.parse_list({"success": True, "data": {"items": [
            {"id": 2, "name": "广电卡", "jieshao": "29元192G", "yys": "中国广电",
             "link": "https://xv1.test/#/pages/detail?goods_id=2"}]}})
        nav = xv1.map_item(items[0], {})
        self.assertEqual(nav["navId"], "xv1-2")
        self.assertIn("中国广电", nav["tags"])

    def test_detail_from_list_all_platforms(self):
        """5 平台列表字段都能转录出非空正文（只有理解字段语义才写得对）。"""
        cases = [
            (haoka87, {"id": 1, "name": "X", "des": "29元100G通用流量长期套餐，快递激活。",
                       "tips": "首充100元享优惠", "monthFee": 29, "contractTerm": "12个月"}),
            (xv1, {"id": 2, "name": "X", "jieshao": "广电卡29元192G全国可发",
                   "charge_description": "激活首充100元", "yys": "中国广电"}),
            (haomifi, {"goods_id": 3, "p_goods_name": "X", "edit": "/pages/x?goods_id=3",
                       "config": {"charge_description": "快递处首充100元享优惠",
                                  "original_monthly": "39", "current": "230"}}),
            (lm3, {"id": 4, "name": "X", "otherRemarks": "会员领取方式：激活后第三天自行订购。\n不同归属地不同链接。",
                   "packageContract": "12个月", "forbiddenArea": "新疆西藏"}),
            (kakatx, {"id": 5, "goodsName": "X", "summary": "冬沪卡仅发上海，激活首充100元享优惠。",
                      "content": "<p>电信冬沪卡29元长期套餐</p>", "regionText": "上海"}),
        ]
        for mod, raw in cases:
            with self.subTest(source=mod.SOURCE_NAME):
                nav = {"navId": f"{mod.SOURCE_NAME}-1", "title": "测试卡"}
                rec = mod.detail_from_list(raw, nav, {})
                self.assertIsNotNone(rec, f"{mod.SOURCE_NAME} 应产出正文记录")
                self.assertGreaterEqual(len(rec["body"]), 20)
                self.assertTrue(rec["navId"])

    def test_spec_extracted_from_all_platforms(self):
        """v5 spec 只取接口已有字段，六源各自的关键字段都能落到前端层。"""
        cases = [
            (haoka87, {"id": 1, "name": "X", "des": "d", "monthFee": "39",
                       "commonFlow": "150", "callDuration": "200", "contractTerm": "12个月",
                       "tagsSelect": [{"key": 1, "label": "18-28岁"}]},
             {"monthlyFee": "39", "generalFlow": "150", "voiceMinutes": "200",
              "ageRange": "18-28岁", "contractTerm": "12个月"}),
            (xv1, {"id": 2, "name": "X", "link": "https://xv1.test/d?goods_id=2",
                   "current_monthly": "29", "current": 192, "telephone": 100,
                   "age": "18-65", "baoyou": "京东", "not_deliver_goods": "不发货地区"},
             {"monthlyFee": "29", "generalFlow": "192", "voiceMinutes": "100",
              "ageRange": "18-65", "delivery": "京东",
              "restrictedAreas": ["不发货地区"]}),
            (haomifi, {"goods_id": 3, "p_goods_name": "X", "edit": "/pages/x?goods_id=3",
                       "age_min": 18, "age_max": 65,
                       "config": {"current_monthly": "29", "current": "230",
                                  "directional": "0", "telephone": "0"}},
             {"monthlyFee": "29", "generalFlow": "230", "ageRange": "18-65"}),
            (lm3, {"id": 4, "name": "X", "subName": "某卡39元包150G+200分钟",
                   "ageLimit": "18-28周岁", "packageContract": "8个月",
                   "forbiddenArea": "新疆西藏", "deliveryMethod": "随机快递",
                   "firstChargeChannel": "首充200"},
             {"generalFlow": "150", "voiceMinutes": "200",
              "ageRange": "18-28周岁", "contractTerm": "8个月",
              "delivery": "随机快递", "prepay": "首充200",
              "restrictedAreas": ["新疆西藏"]}),
            (kakatx, {"id": 5, "goodsName": "X", "price": 61.0, "flowsA": "190",
                      "flowsB": "30", "callDuration": "200", "age": "18-60",
                      "more": "{\"express\":\"随机快递\",\"pay_url\":\"首充100元\"}"},
             {"monthlyFee": "61.0", "generalFlow": "190", "directionalFlow": "30",
              "voiceMinutes": "200", "ageRange": "18-60", "delivery": "随机快递",
              "prepay": "首充100元"}),
        ]
        for mod, raw, expected in cases:
            with self.subTest(source=mod.SOURCE_NAME):
                nav = mod.map_item(raw, {})
                self.assertIsNotNone(nav)
                for key, value in expected.items():
                    self.assertEqual(nav["spec"].get(key), value, f"{mod.SOURCE_NAME}.{key}")

    def test_image_from_list_all_platforms(self):
        """5 平台图片字段都能提取 http(s) URL，无图返回空串不编造。"""
        cases = [
            (haoka87, {"details": ["https://img.test/a.jpg"]}),
            (xv1, {"zhutu": "https://img.test/b.png"}),
            (haomifi, {"p_goods_image": "https://img.test/c.jpg?imageMogr2/thumbnail/!50p"}),
            (lm3, {"img": "https://img.test/d.webp"}),
            (kakatx, {"imageUrl": "https://img.test/e.jpeg"}),
        ]
        for mod, raw in cases:
            with self.subTest(source=mod.SOURCE_NAME):
                url = mod.image_from_list(raw, {"navId": "x"}, {})
                self.assertTrue(url.startswith("https://img.test/"))
        self.assertEqual(haoka87.image_from_list({"details": []}, {}, {}), "")

    def test_upsert_images_idempotent(self):
        root = make_root(["haoka87"])
        (root / "data" / "nav-images.json").write_text(json.dumps({
            "schema": "nav-images/v1", "items": [{"navId": "api-1", "image": "https://img.test/old.jpg"}],
        }))
        rec = C.upsert_images(root, [
            {"navId": "api-1", "image": "https://img.test/new.jpg"},  # 已存在不覆盖
            {"navId": "haoka87-1", "image": "https://img.test/a.jpg"},
            {"navId": "bad", "image": "not-a-url"},
        ], sources=["haoka87"], dry_run=False)
        self.assertEqual(rec["added"], 1)
        self.assertTrue(rec["wrote"])
        doc = json.load(open(root / "data" / "nav-images.json"))
        imgs = {i["navId"]: i["image"] for i in doc["items"]}
        self.assertEqual(imgs["api-1"], "https://img.test/old.jpg")
        self.assertEqual(imgs["haoka87-1"], "https://img.test/a.jpg")
        self.assertNotIn("bad", imgs)
        # 二次合并幂等
        rec2 = C.upsert_images(root, [{"navId": "haoka87-1", "image": "https://img.test/x.jpg"}],
                               sources=["haoka87"], dry_run=False)
        self.assertEqual(rec2["added"], 0)

    def test_haomifi_post_request(self):
        req = haomifi.build_list_request({"agentId": "a1"}, 3)
        self.assertEqual(req["method"], "POST")
        self.assertTrue(req["form"])
        self.assertEqual(req["body"]["agent_id"], "a1")
        self.assertEqual(req["body"]["page"], 3)

    def test_haomifi_map_item_real_fields(self):
        # 实测接口字段：p_goods_name / config.charge_description / goods_id
        raw = {
            "copy": "https://ec.haomifi.com/#/pages/goods/details?goods_id=73628174&share_id=1",
            "template": "/pages/goods/details?goods_id=73628174",
            "edit": "/pages/micro_store_children/custom?goods_id=abc123",
            "goods_id": 73628174,
            "p_goods_name": "G1奔赴卡29元230G【发全国】",
            "config": {"current": "230", "charge_description": "快递员处专属渠道充值2个100元",
                       "goods_subtitle": "发全国"},
        }
        nav = haomifi.map_item(raw, {})
        self.assertEqual(nav["navId"], "haomifi-73628174")
        self.assertEqual(nav["title"], "G1奔赴卡29元230G【发全国】")
        self.assertEqual(nav["summary"], "快递员处专属渠道充值2个100元")
        self.assertIn("current:230", nav["tags"])
        # 办理链接优先取用户侧 copy，不使用后台 edit 的加密 goods_id
        self.assertIn("/pages/goods/details", nav["url"])
        self.assertIn("goods_id=73628174", nav["url"])
        self.assertNotIn("micro_store_children/custom", nav["url"])

    def test_haomifi_array_field_no_python_repr(self):
        raw = {"goods_id": 3, "p_goods_name": "X", "edit": "/pages/x?goods_id=3",
               "settle_accounts_msg": ["收货地为归属地", "可参与首复充活动"],
               "config": {"charge_description": "首充100元"}}
        body = haomifi.build_detail_body(raw, {})
        self.assertNotIn("['", body)
        self.assertIn("收货地为归属地、可参与首复充活动", body)
        self.assertEqual(C.text_value("['甲', '乙']"), "甲、乙")

    def test_lm3_post_request(self):
        req = lm3.build_list_request({"secret": "mySecretKey123"}, 2)
        self.assertEqual(req["method"], "POST")
        self.assertNotEqual(req["body"]["jiamei"], "")

    def test_kakatx_request(self):
        req = kakatx.build_list_request({"token": "t1"}, 1)
        self.assertEqual(req["method"], "GET")
        self.assertEqual(req["headers"]["token"], "t1")
        self.assertIn("token=t1", kakatx.build_url({"token": "t1", "endpoint": "https://x/goods"}, 1))

    def test_kakatx_detail_route_is_real_page(self):
        """kakatx 前端真实商品路由是 /pages/detail/index1（读 goods_id）；
        /pages/detail/index 在路由表里不存在，会被兜底到后台/登录页，禁止再拼。"""
        nav = kakatx.map_item({"id": 15609, "goodsName": "测试卡", "summary": "摘要"},
                              {"detailBase": "https://haoka.kakatx.com/web/#/pages/detail/index1"})
        self.assertEqual(nav["url"],
                         "https://haoka.kakatx.com/web/#/pages/detail/index1?goods_id=15609")
        self.assertIn("/pages/detail/index1?", nav["url"])
        self.assertNotIn("/pages/detail/index?", nav["url"])


class MergeTests(unittest.TestCase):
    def test_dedupe_and_merge_idempotent(self):
        items = [C.make_nav("s-1", "A", "", "https://x.test/a?token=1", [], "s"),
                 C.make_nav("s-2", "B", "", "https://x.test/a?token=2", [], "s")]
        d = C.dedupe(items)
        self.assertEqual(len(d["items"]), 1)
        m = C.merge_nav(d["items"], d["items"])
        self.assertEqual(len(m["added"]), 0)
        self.assertEqual(len(m["refreshed"]), 0)

    def test_merge_refreshes_existing_url_by_nav_id(self):
        old = C.make_nav("s-1", "A", "", "https://x.test/a?goods_id=1", [], "s")
        fresh = C.make_nav("s-1", "A", "", "https://x.test/b?goods_id=1", [], "s")
        m = C.merge_nav([old], [fresh])
        self.assertEqual(m["added"], [])
        self.assertEqual(m["refreshed_ids"], ["s-1"])
        self.assertEqual(m["items"][0]["url"], fresh["url"])
        self.assertEqual(len(m["items"]), 1)


class MultiSourceTests(unittest.TestCase):
    def test_two_sources_isolated(self):
        root = make_root(["haoka87", "xv1"])
        # 注入的 http_fn 需支持 POST（hm/lm3 用），这里两源都是 GET
        def http_fn(url, timeout_ms=15000, *, method="GET", body=None, headers=None, form=False):
            if "87haoka" in url:
                return {"status": 200, "text": json.dumps({"code": 0, "data": {"list": [
                    {"id": 11, "name": "A", "des": "d"}]}})}
            return {"status": 200, "text": json.dumps({"success": True, "data": {"items": [
                {"id": 22, "name": "B", "jieshao": "d", "link": "https://xv1.test/d?goods_id=22"}]}})}

        rep = sync_catalog.run_catalog_sync(root, http_fn=http_fn, network=False, dry_run=True,
            sources=["haoka87", "xv1"])
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["sources"], ["haoka87", "xv1"])
        self.assertEqual(len(rep["perSource"]), 2)
        self.assertFalse(rep["wrote"])

    def test_one_source_failure_does_not_block(self):
        root = make_root(["haoka87", "xv1"])
        def http_fn(url, timeout_ms=15000, *, method="GET", body=None, headers=None, form=False):
            if "87haoka" in url:
                raise OSError("boom")
            return {"status": 200, "text": json.dumps({"success": True, "data": {"items": []}})}

        rep = sync_catalog.run_catalog_sync(root, http_fn=http_fn, network=False, dry_run=True,
            sources=["haoka87", "xv1"])
        self.assertEqual(len(rep["perSource"]), 2)
        self.assertFalse(rep["ok"])  # 单源失败 → 整体非 ok，但另一源仍执行


class DisplayGuardTests(unittest.TestCase):
    """P0 数据语义纠偏：白名单/单价/脏标题的归一契约。"""

    def test_allow_regions_are_not_written_as_forbidden(self):
        intro = [{"title": "禁发地区", "text": "以下地区不办理：仅限重庆地区。"}]
        out = C.normalize_region_intro(intro)
        self.assertEqual(out[0]["title"], "可发地区")
        self.assertIn("可发地区：", out[0]["text"])
        self.assertNotIn("不办理", out[0]["text"])

        intro2 = [{"title": "禁发地区", "text": "以下地区不办理：仅发河南 广东。"}]
        out2 = C.normalize_region_intro(intro2)
        self.assertEqual(out2[0]["title"], "可发地区")

    def test_real_forbidden_list_untouched(self):
        intro = [{"title": "禁发地区",
                  "text": "以下地区不办理：广东省,河南省,江苏省。"}]
        out = C.normalize_region_intro(intro)
        self.assertEqual(out, intro)

    def test_is_allow_region(self):
        self.assertTrue(C.is_allow_region("仅限重庆"))
        self.assertTrue(C.is_allow_region("发货区域：北京市"))
        self.assertFalse(C.is_allow_region("广东,河南,江苏"))

    def test_voice_rate_not_treated_as_minutes(self):
        self.assertIsNone(lm3.extract_voice_minutes({"subName": "广州卡39元包85G+0.19分钟"}))
        self.assertEqual(lm3.extract_voice_minutes({"subName": "卡39元包150G+200分钟"}), "200")
        cleaned, changed = C.normalize_voice_text("广州卡39元包85G+0.19分钟")
        self.assertIn("0.19元/分钟", cleaned)
        self.assertTrue(changed)

    def test_title_trailing_separator_cleaned(self):
        self.assertEqual(C.normalize_title("（秒返）联通化龙卡【激活后发货】·"),
                         "（秒返）联通化龙卡【激活后发货】")
        self.assertEqual(C.normalize_title("正常标题"), "正常标题")


if __name__ == "__main__":
    unittest.main()
