"""Hugo 构建入口单测（N2）：跳过语义、data 只读、临时内容页、失败不伪装成功。"""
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

import build_site  # noqa: E402


class Proc:
    def __init__(self, code=0, stdout="ok", stderr=""):
        self.returncode = code
        self.stdout = stdout
        self.stderr = stderr


def make_root(with_articles=True, with_status=True, with_nav=False):
    root = Path(tempfile.mkdtemp())
    (root / "data").mkdir()
    (root / "content").mkdir()
    (root / "hugo.toml").write_text('baseURL = "/"\n', encoding="utf-8")
    (root / "data" / "tree.json").write_text(
        json.dumps({"schema": "tree/v1", "version": 1,
                    "root": {"id": "n0", "label": "根", "topic": "根", "children": ["n1"]},
                    "nodes": [{"id": "n1", "label": "分类一", "topic": "主题一",
                               "parent": "n0", "children": []}]}), encoding="utf-8")
    if with_articles:
        (root / "data" / "articles.json").write_text(json.dumps({
            "schema": "articles/v1",
            "articles": [{"id": "article-n1", "title": "测试文章", "nodeId": "n1",
                          "body": "正文 29元。", "cardDesc": "卡片描述",
                          "navIds": ["api-1", "api-2"],
                          "links": [{"href": "https://a.example", "rel": "sponsored nofollow noopener"}],
                          "origin": "auto"}],
        }, ensure_ascii=False), encoding="utf-8")
    if with_status:
        (root / "data" / "status.json").write_text(json.dumps({
            "schema": "status/v1", "generatedAt": "2026-11-29T00:00:00Z", "ok": True,
            "stages": [{"stage": "build-site", "ok": True, "skipped": False, "summary": "ok"}],
        }, ensure_ascii=False), encoding="utf-8")
    if with_nav:
        (root / "data" / "navlinks.json").write_text(json.dumps({
            "schema": "navlinks/v2", "items": [
                {"navId": "api-1", "title": "套餐一", "cardDesc": "29元100G",
                 "category": "广电", "hasContent": True,
                 "url": "https://a.example/p1", "promoUrl": "https://a.example/promo1",
                 "rel": "sponsored nofollow noopener"},
                {"navId": "api-2", "title": "套餐二", "cardDesc": "19元50G",
                 "category": "联通", "hasContent": False,
                 "url": "https://a.example/p2", "promoUrl": "", "rel": "sponsored nofollow noopener"},
            ]}, ensure_ascii=False), encoding="utf-8")
        (root / "data" / "nav-details.json").write_text(json.dumps({
            "schema": "nav-details/v1", "pages": [
                {"navId": "api-1", "productId": 1, "title": "套餐一",
                 "body": "套餐资费：29元/月，100G通用流量。", "source": "official-api-transcript",
                 "intro": [{"title": "套餐包含什么", "text": "29元100G"}]},
            ]}, ensure_ascii=False), encoding="utf-8")
    return root


class SkipTests(unittest.TestCase):
    def test_missing_hugo_config_skips(self):
        root = Path(tempfile.mkdtemp())
        report = build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        self.assertTrue(report["skipped"])
        self.assertIn("hugo.toml", report["reason"])

    def test_missing_tree_skips(self):
        root = Path(tempfile.mkdtemp())
        (root / "hugo.toml").write_text('baseURL = "/"\n', encoding="utf-8")
        (root / "data").mkdir()
        report = build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        self.assertTrue(report["skipped"])
        self.assertIn("tree.json", report["reason"])

    def test_missing_hugo_binary_skips(self):
        root = make_root()
        report = build_site.run_build(root, hugo_bin="/nonexistent/hugo", runner=None)
        # runner=None + 显式不存在的 hugo：交给 subprocess 后失败，而不是伪造成功。
        self.assertFalse(report["ok"])
        self.assertFalse(report["skipped"])

    def test_dry_run_no_runner_and_zero_write(self):
        root = make_root()
        calls = []

        def runner(cmd, cwd):
            calls.append((cmd, cwd))
            return Proc()

        before = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
        report = build_site.run_build(root, runner=runner, dry_run=True)
        after = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
        self.assertTrue(report["ok"])
        self.assertTrue(report["dryRun"])
        self.assertEqual(calls, [])
        self.assertEqual(before, after)


class BuildTests(unittest.TestCase):
    def test_success_generates_pages_without_touching_data(self):
        root = make_root()
        calls = []

        def runner(cmd, cwd):
            calls.append((cmd, cwd))
            (Path(cwd) / "public").mkdir(exist_ok=True)
            return Proc(0, "hugo ok", "")

        data_before = {p.name: p.read_bytes() for p in (root / "data").iterdir()}
        report = build_site.run_build(root, runner=runner)
        data_after = {p.name: p.read_bytes() for p in (root / "data").iterdir()}
        self.assertTrue(report["ok"])
        self.assertEqual(report["generatedArticles"], 1)
        self.assertTrue(report["generatedStatus"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(data_before, data_after)
        generated = (root / "content" / "generated" / "articles" / "article-n1.md").read_text(encoding="utf-8")
        self.assertIn('title: "测试文章"', generated)
        self.assertIn("正文 29元。", generated)
        self.assertIn('navLinks: []', generated)  # 无 nav 数据时零链接，不伪造
        self.assertNotIn("https://a.example", generated)
        layout = (REPO / "layouts" / "single.html").read_text(encoding="utf-8")
        self.assertIn("本文核对过的入口", layout)
        self.assertIn(".Params.navLinks", layout)
        self.assertNotIn("sponsored nofollow noopener", layout)
        self.assertTrue((root / "content" / "generated" / "status" / "_index.md").is_file())
        self.assertTrue(report["generatedCategories"])
        cat_page = (root / "content" / "generated" / "categories" / "_index.md").read_text(encoding="utf-8")
        self.assertIn('layout: "list"', cat_page)
        self.assertIn('url: "/categories/"', cat_page)
        list_tpl = (REPO / "layouts" / "list.html").read_text(encoding="utf-8")
        self.assertIn(".Site.Data.tree.nodes", list_tpl)
        self.assertIn('id="{{ .id }}"', list_tpl)  # 顶部导航 #nodeId 锚点落地

    def test_no_status_data_skips_status_page(self):
        root = make_root(with_status=False)
        report = build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        self.assertTrue(report["ok"])
        self.assertFalse(report["generatedStatus"])
        self.assertFalse((root / "content" / "generated" / "status" / "_index.md").exists())

    def test_hugo_failure_is_not_reported_as_success(self):
        root = make_root()
        report = build_site.run_build(root, runner=lambda cmd, cwd: Proc(1, "partial", "build failed"))
        self.assertFalse(report["ok"])
        self.assertEqual(report["reason"], "Hugo 构建失败")
        self.assertIn("build failed", report["stderrTail"])

    def test_generated_dir_is_rebuilt_not_accumulating(self):
        root = make_root()
        stale = root / "content" / "generated" / "articles" / "old.md"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text("stale", encoding="utf-8")
        build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        self.assertFalse(stale.exists())
        self.assertTrue((root / "content" / "generated" / "articles" / "article-n1.md").exists())


class NavPageTests(unittest.TestCase):
    def test_nav_page_generated_only_when_body_exists(self):
        root = make_root(with_nav=True)
        report = build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        self.assertTrue(report["ok"])
        self.assertEqual(report["generatedNavPages"], 1)
        self.assertEqual(report["navPagesSkipped"], ["api-2"])
        page = (root / "content" / "generated" / "nav" / "api-1.md").read_text(encoding="utf-8")
        self.assertIn('layout: "nav"', page)
        self.assertIn('url: "/nav/api-1/"', page)
        self.assertIn('outbound: "https://a.example/promo1"', page)
        self.assertIn('rel: "sponsored nofollow noopener"', page)
        self.assertIn("套餐资费：29元/月，100G通用流量。", page)
        self.assertIn("### 套餐包含什么", page)  # intro 结构化段落在 Python 侧渲染
        self.assertFalse((root / "content" / "generated" / "nav" / "api-2.md").exists())

    def test_nav_generation_does_not_touch_data(self):
        root = make_root(with_nav=True)
        data_before = {p.name: p.read_bytes() for p in (root / "data").iterdir()}
        build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        data_after = {p.name: p.read_bytes() for p in (root / "data").iterdir()}
        self.assertEqual(data_before, data_after)

    def test_article_links_only_to_nav_detail_pages(self):
        root = make_root(with_nav=True)
        build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        generated = (root / "content" / "generated" / "articles" / "article-n1.md").read_text(encoding="utf-8")
        self.assertIn('"id": "api-1"', generated)
        self.assertIn('"/nav/api-1/"', generated)
        self.assertIn('"title": "29元100G"', generated)
        self.assertNotIn("api-2", generated)  # 无详情页 → 不建空壳链接
        self.assertNotIn("https://a.example", generated)  # 外部出站只在 nav 详情页

    def test_index_template_has_two_routes(self):
        tpl = (REPO / "layouts" / "index.html").read_text(encoding="utf-8")
        self.assertIn('/nav/%s/', tpl)  # 有正文 → 详情页
        self.assertIn('rel="sponsored nofollow noopener"', tpl)  # 无正文 → 直跳
        self.assertIn("where .pages", tpl)  # 交叉查询正文


if __name__ == "__main__":
    unittest.main()
