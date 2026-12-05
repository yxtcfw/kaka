"""首页运营商精选视图与合集页测试：纯函数 + 临时 root，零网络零真实数据。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import vertical.flowcard as V  # noqa: E402

HOME_CFG = {
    "schema": "home/v1", "version": 1, "featuredPerOperator": 2,
    "operators": [
        {"name": "移动", "slug": "mobile"}, {"name": "联通", "slug": "unicom"},
        {"name": "电信", "slug": "telecom"}, {"name": "广电", "slug": "broadcast"},
    ],
    "collectionUrl": "/collections/all/",
    "unclassified": {"name": "未分类", "slug": "unclassified"},
}


def make_root(cfg=None):
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    (root / "config").mkdir()
    (root / "data").mkdir()
    (root / "config" / "home.json").write_text(
        json.dumps(cfg or HOME_CFG, ensure_ascii=False), encoding="utf-8")
    return tmp, root


def card(nav_id, operator, facts=1, fee=None, flow=None):
    c = {"navId": nav_id, "operator": operator,
         "keyFacts": [{"label": f"f{i}", "value": str(i)} for i in range(facts)]}
    if fee is not None or flow is not None:
        c["tags"] = ([f"{fee}元/月"] if fee is not None else []) + \
                    ([f"{flow}G通用"] if flow is not None else [])
    return c


class HomeViewsTests(unittest.TestCase):
    def test_groups_only_configured_operators(self):
        tmp, root = make_root()
        self.addCleanup(tmp.cleanup)
        cards = [card("m-1", "移动"), card("u-1", "联通"),
                 card("x-1", "lm3"), card("n-1", ""), card("n-2", None)]
        view = V._home_views(root, cards)
        self.assertEqual([g["operator"] for g in view["groups"]],
                         ["移动", "联通", "电信", "广电"])
        self.assertEqual(view["groups"][0]["total"], 1)
        self.assertEqual(view["groups"][2]["total"], 0)
        # 平台名与空 operator 都不进首页分组，落未分类
        self.assertEqual(view["unclassified"]["count"], 3)
        self.assertEqual({c["navId"] for c in view["unclassified"]["items"]},
                         {"x-1", "n-1", "n-2"})

    def test_featured_sorted_by_cost_performance_then_navid(self):
        tmp, root = make_root()
        self.addCleanup(tmp.cleanup)
        # 性价比 = 通用/月租：m-1=10.0, m-3=5.0, m-2/m-4 无信号按 navId 排末尾
        cards = [card("m-2", "移动", 3), card("m-1", "移动", 3, fee=19, flow=190),
                 card("m-3", "移动", 5, fee=29, flow=145), card("m-4", "移动", 1)]
        # _home_views 依赖 _build_cards 已排序，这里显式模拟构建期排序
        import cost_perf
        for c in cards:
            cost_perf.enrich_card(c)
        cards = cost_perf.rank_cards(cards)
        view = V._home_views(root, cards)
        mobile = view["groups"][0]
        self.assertEqual([c["navId"] for c in mobile["featured"]], ["m-1", "m-3"])
        self.assertEqual(mobile["total"], 4)

    def test_featured_limit_configurable(self):
        cfg = dict(HOME_CFG, featuredPerOperator=1)
        tmp, root = make_root(cfg)
        self.addCleanup(tmp.cleanup)
        import cost_perf
        cards = [card("u-2", "联通", 2, fee=29, flow=100), card("u-1", "联通", 4, fee=19, flow=190)]
        for c in cards:
            cost_perf.enrich_card(c)
        cards = cost_perf.rank_cards(cards)
        view = V._home_views(root, cards)
        self.assertEqual([c["navId"] for c in view["groups"][1]["featured"]], ["u-1"])
        self.assertEqual(view["featuredTotal"], 1)

    def test_unclassified_not_in_home(self):
        tmp, root = make_root()
        self.addCleanup(tmp.cleanup)
        cards = [card("m-1", "移动"), card("n-1", "")]
        view = V._home_views(root, cards)
        featured = {c["navId"] for g in view["groups"] for c in g["featured"]}
        self.assertNotIn("n-1", featured)
        self.assertIn("n-1", {c["navId"] for c in view["unclassified"]["items"]})

    def test_write_home_runtime(self):
        tmp, root = make_root()
        self.addCleanup(tmp.cleanup)
        report = {}
        view = V._write_home_runtime(root, report, [card("m-1", "移动"), card("n-1", "")])
        written = json.loads((root / "data" / "home-runtime.json").read_text(encoding="utf-8"))
        self.assertEqual(written, view)
        self.assertEqual(report["homeGroups"], 4)
        self.assertEqual(report["homeUnclassifiedCount"], 1)
        self.assertEqual(report["homeFeaturedCount"], 1)

    def _write_collections(self, root, cards):
        report = {}
        home = V._write_home_runtime(root, report, cards)
        jsonld = {}
        V._write_collection_pages(root, root / "content", report, cards=cards,
                                  front_matter_fn=lambda p: json.dumps(p, ensure_ascii=False),
                                  home=home, jsonld_pages=jsonld)
        return report, jsonld

    def test_write_collection_pages_includes_all_groups(self):
        tmp, root = make_root()
        self.addCleanup(tmp.cleanup)
        cards = [card("m-1", "移动"), card("u-1", "联通"), card("n-1", "")]
        report, jsonld = self._write_collections(root, cards)
        out = (root / "content" / "collections" / "all.md").read_text(encoding="utf-8")
        self.assertIn('"operator": "移动"', out)
        self.assertIn('"operator": "未分类"', out)
        self.assertEqual(report["collectionGroups"], 5)
        # 总页 + 5 个独立运营商页（含未分类）
        self.assertEqual(report["generatedCollectionPages"], 6)
        self.assertEqual(report["generatedOperatorPages"], 5)
        self.assertIn("/collections/all/", jsonld)

    def test_all_page_limits_groups_to_top_n_and_keeps_full_operator_pages(self):
        tmp, root = make_root(dict(HOME_CFG, collectionGroupTopN=1))
        self.addCleanup(tmp.cleanup)
        cards = [card("m-1", "移动"), card("m-2", "移动"),
                 card("u-1", "联通"), card("u-2", "联通")]
        self._write_collections(root, cards)
        all_doc = json.loads((root / "content" / "collections" / "all.md").read_text(encoding="utf-8"))
        mobile = next(g for g in all_doc["groups"] if g["operator"] == "移动")
        self.assertEqual(mobile["count"], 2)
        self.assertEqual([c["navId"] for c in mobile["items"]], ["m-1"])
        self.assertEqual(mobile["moreUrl"], "/collections/mobile/")
        # 未超出 Top N 的分组不给多余入口
        broadcast = next(g for g in all_doc["groups"] if g["operator"] == "广电")
        self.assertEqual(broadcast["moreUrl"], "")
        # 独立页仍是全量，可被索引
        mobile_page = json.loads((root / "content" / "collections" / "mobile.md").read_text(encoding="utf-8"))
        self.assertEqual([c["navId"] for c in mobile_page["groups"][0]["items"]],
                         ["m-1", "m-2"])

    def test_operator_pages_one_slug_one_page(self):
        tmp, root = make_root()
        self.addCleanup(tmp.cleanup)
        cards = [card("m-1", "移动"), card("u-1", "联通"), card("n-1", "")]
        report, jsonld = self._write_collections(root, cards)
        coll = root / "content" / "collections"
        for slug in ("mobile", "unicom", "telecom", "broadcast", "unclassified"):
            self.assertTrue((coll / f"{slug}.md").exists(), slug)
        mobile = json.loads((coll / "mobile.md").read_text(encoding="utf-8"))
        self.assertEqual(mobile["url"], "/collections/mobile/")
        self.assertEqual(mobile["title"], "移动套餐合集")
        self.assertEqual(mobile["currentSlug"], "mobile")
        self.assertEqual([g["operator"] for g in mobile["groups"]], ["移动"])
        self.assertEqual([g["count"] for g in mobile["groups"]], [1])
        # 顶部导航指向独立页，不落锚点
        self.assertIn({"operator": "移动", "slug": "mobile",
                       "url": "/collections/mobile/", "count": 1}, mobile["operatorNav"])
        self.assertIn("/collections/mobile/", jsonld)

    def test_operator_page_only_own_cards(self):
        tmp, root = make_root()
        self.addCleanup(tmp.cleanup)
        cards = [card("m-1", "移动"), card("m-2", "移动"),
                 card("u-1", "联通"), card("n-1", "")]
        self._write_collections(root, cards)
        coll = root / "content" / "collections"
        mobile = json.loads((coll / "mobile.md").read_text(encoding="utf-8"))
        ids = [c["navId"] for g in mobile["groups"] for c in g["items"]]
        self.assertEqual(ids, ["m-1", "m-2"])
        unclassified = json.loads((coll / "unclassified.md").read_text(encoding="utf-8"))
        ids = [c["navId"] for g in unclassified["groups"] for c in g["items"]]
        self.assertEqual(ids, ["n-1"])

    def test_collection_configurable_base_url(self):
        cfg = dict(HOME_CFG, collectionUrl="/compendium/everything/")
        tmp, root = make_root(cfg)
        self.addCleanup(tmp.cleanup)
        self._write_collections(root, [card("m-1", "移动")])
        mobile = json.loads((root / "content" / "collections" / "mobile.md").read_text(encoding="utf-8"))
        self.assertEqual(mobile["url"], "/compendium/mobile/")

    def test_build_cards_passes_operator(self):
        tmp, root = make_root()
        self.addCleanup(tmp.cleanup)
        (root / "data" / "navlinks.json").write_text(json.dumps({
            "schema": "navlinks/v4", "items": [
                {"navId": "m-1", "operator": "移动", "title": "示例", "url": "https://example.test/a"}
            ]}, ensure_ascii=False), encoding="utf-8")
        (root / "data" / "nav-details.json").write_text(
            json.dumps({"pages": []}, ensure_ascii=False), encoding="utf-8")
        cards, _ = V._build_cards(root, {})
        self.assertEqual(cards[0]["operator"], "移动")


    def test_spec_facts_from_view(self):
        facts = V._spec_facts_from_view({"monthlyFee": "29", "generalFlow": "192",
                                         "ageRange": "18-65周岁", "badKey": "x"})
        self.assertIn({"label": "月租", "value": "29元/月"}, facts)
        self.assertIn({"label": "通用", "value": "192G"}, facts)
        self.assertIn({"label": "年龄", "value": "18-65周岁"}, facts)
        self.assertEqual(len(facts), 3)

    def test_build_cards_carries_v5_spec(self):
        tmp, root = make_root()
        self.addCleanup(tmp.cleanup)
        (root / "data" / "navlinks.json").write_text(json.dumps({
            "schema": "navlinks/v5", "version": 5, "items": [
                {"navId": "m-1", "operator": "移动", "title": "示例",
                 "url": "https://example.test/a",
                 "tags": ["99元/月"],
                 "spec": {"monthlyFee": "29", "generalFlow": "192"}}
            ]}, ensure_ascii=False), encoding="utf-8")
        (root / "data" / "nav-details.json").write_text(
            json.dumps({"pages": [{"navId": "m-1", "body": "月租：99元/月"}]}, ensure_ascii=False),
            encoding="utf-8")
        cards, _ = V._build_cards(root, {})
        self.assertEqual(cards[0]["spec"]["monthlyFee"], "29")
        self.assertEqual(cards[0]["spec"]["generalFlow"], "192")
        self.assertEqual(cards[0]["spec"]["costPerformance"], 6.62)
        self.assertIn({"label": "月租", "value": "29元/月"}, cards[0]["keyFacts"])
        self.assertNotIn({"label": "月租", "value": "99元/月"}, cards[0]["keyFacts"])


if __name__ == "__main__":
    unittest.main()
