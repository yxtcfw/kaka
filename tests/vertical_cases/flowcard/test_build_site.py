"""Hugo 构建入口单测（N2）：跳过语义、data 只读、临时内容页、失败不伪装成功。"""
from __future__ import annotations

import json
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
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
    (root / "config").mkdir()
    (root / "config" / "collections.json").write_text(
        (REPO / "config" / "collections.json").read_text(encoding="utf-8"), encoding="utf-8")
    (root / "hugo.toml").write_text('baseURL = "/"\n', encoding="utf-8")
    (root / "config" / "vertical.json").write_text(json.dumps({
        "schema": "vertical/v1", "default": "flowcard",
        "verticals": {"flowcard": {"adapter": "flowcard"}},
    }, ensure_ascii=False), encoding="utf-8")
    (root / "config" / "lexicon.json").write_text(
        (REPO / "config" / "lexicon.json").read_text(encoding="utf-8"), encoding="utf-8")
    (root / "data" / "tree.json").write_text(
        json.dumps({"schema": "tree/v1", "version": 1,
                    "root": {"id": "n0", "label": "根", "topic": "根", "children": ["n1"]},
                    "nodes": [{"id": "n1", "label": "分类一", "topic": "主题一",
                               "parent": "n0", "children": []}]}), encoding="utf-8")
    if with_articles:
        (root / "data" / "articles.json").write_text(json.dumps({
            "schema": "articles/v1",
            "articles": [{"id": "article-n1", "title": "测试文章", "questionId": "n1",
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
            "schema": "navlinks/v3", "items": [
                {"navId": "api-1", "title": "套餐一", "summary": "29元100G",
                 "url": "https://a.example/p1", "tags": ["广电", "topic:pricing", "29元/月", "100G通用"]},
                {"navId": "api-2", "title": "套餐二", "summary": "19元50G",
                 "url": "https://a.example/p2", "tags": ["联通", "topic:pricing", "19元/月"]},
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
        # 唯一允许的 data 写入是构建期 B 类运行时统计/结构化数据，其余 A/B 类文件零改动。
        runtime = {"ledger-runtime.json", "jsonld-runtime.json", "regions-runtime.json",
                   "nav-cards-runtime.json", "article-list-runtime.json", "home-runtime.json",
                   "list-meta-runtime.json"}
        self.assertEqual({k: v for k, v in data_after.items() if k not in runtime}, data_before)
        self.assertTrue(runtime.issubset(data_after))
        generated = (root / "content" / "generated" / "articles" / "article-n1.md").read_text(encoding="utf-8")
        self.assertIn('title: "测试文章"', generated)
        self.assertIn("正文 29元。", generated)
        self.assertIn('navLinks: []', generated)  # 无 nav 数据时零链接，不伪造
        self.assertIn('articleId: "article-n1"', generated)
        self.assertIn('updatedOn: ""', generated)  # 非保留键，避免 Hugo 当 date 解析
        self.assertIn('hasHeadings: false', generated)  # 无小标题时 TOC 不渲染
        self.assertNotIn("https://a.example", generated)
        # 列表派生数据：日期截断、标签、入口数构建期算好，A 类 articles.json 不被改写。
        list_doc = json.loads((root / "data" / "article-list-runtime.json").read_text(encoding="utf-8"))
        self.assertEqual(list_doc["schema"], "article-list-runtime/v1")
        row = list_doc["items"][0]
        self.assertEqual(row["displayDate"], "")
        self.assertEqual(row["navCount"], 0)
        self.assertEqual(row["questionLabels"], [{"id": "n1", "label": "n1"}])  # fixture 无 concepts，回退 id
        self.assertEqual(report["articleListRows"], 1)
        self.assertTrue(report["generatedArticleList"])
        self.assertIn('layout: "bloglist"',
                      (root / "content" / "generated" / "articles" / "_index.md").read_text(encoding="utf-8"))
        layout = (REPO / "layouts" / "single.html").read_text(encoding="utf-8")
        # AJ2：文章页必须渲染内部入口内链（只指向 /nav/<navId>/，不带 sponsored 外链属性）。
        self.assertIn("本文核对过的入口", layout)
        self.assertIn(".Params.navLinks", layout)
        self.assertNotIn("sponsored nofollow noopener", layout)
        self.assertIn('partial "region-links.html"', layout)
        self.assertIn('"showArticleRegionLinks"', layout)
        region_links = (REPO / "layouts" / "partials" / "region-links.html").read_text(encoding="utf-8")
        self.assertIn('index .Site.Data "regions-runtime"', region_links)
        self.assertIn('region-tile', region_links)
        self.assertNotIn('<script', region_links.lower())
        self.assertTrue((root / "content" / "generated" / "status" / "_index.md").is_file())
        # 分类页默认不生成：分类由用户创建，内容树不再自动产分类
        self.assertFalse(report["generatedCategories"])
        self.assertFalse((root / "content" / "generated" / "categories" / "_index.md").exists())
        list_tpl = (REPO / "layouts" / "list.html").read_text(encoding="utf-8")
        self.assertIn('index .Site.Data "home-runtime"', list_tpl)  # 分类页与首页一致，按运营商分组

    def test_categories_page_only_with_explicit_switch_and_user_data(self):
        root = make_root()
        # 未创建分类：即使带开关也不建页
        report = build_site.run_build(root, runner=lambda cmd, cwd: Proc(),
                                      with_categories=True)
        self.assertTrue(report["ok"])
        self.assertFalse(report["generatedCategories"])
        self.assertFalse((root / "content" / "generated" / "categories" / "_index.md").exists())
        # 用户创建分类后：带开关才建页
        (root / "data" / "categories.json").write_text(json.dumps({
            "schema": "categories/v1", "version": 1,
            "items": [{"id": "cmcc", "label": "移动套餐", "summary": "移动"}]},
            ensure_ascii=False), encoding="utf-8")
        report = build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        self.assertFalse(report["generatedCategories"])  # 无开关仍不生成
        report = build_site.run_build(root, runner=lambda cmd, cwd: Proc(),
                                      with_categories=True)
        self.assertTrue(report["generatedCategories"])
        cat_page = (root / "content" / "generated" / "categories" / "_index.md").read_text(encoding="utf-8")
        self.assertIn('layout: "list"', cat_page)
        self.assertIn('url: "/categories/"', cat_page)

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


    def test_question_labels_use_pref_label(self):
        root = make_root()
        (root / "data" / "tree.json").write_text(json.dumps({
            "schema": "question-tree/v1", "version": 1, "theme": "test",
            "concepts": [{
                "id": "q-n1", "type": "QuestionConcept", "prefLabel": "问题一是什么",
                "definition": "一类问题的定义", "intent": "cost",
                "keywords": ["x"], "slug": "topic:x",
            }],
        }, ensure_ascii=False), encoding="utf-8")
        doc = json.loads((root / "data" / "articles.json").read_text(encoding="utf-8"))
        doc["articles"][0]["questionId"] = ["q-n1"]
        (root / "data" / "articles.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

        build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        generated = (root / "content" / "generated" / "articles" / "article-n1.md").read_text(encoding="utf-8")
        self.assertIn('questionId: ["q-n1"]', generated)
        self.assertIn('"label": "问题一是什么"', generated)

    def test_article_display_date_and_toc_heading_gate(self):
        """日期按 updatedOn 截断保留、TOC 仅正文含小标题时为真（空 TOC 不渲染）。"""
        root = make_root()
        doc = json.loads((root / "data" / "articles.json").read_text(encoding="utf-8"))
        doc["articles"][0]["generatedAt"] = "2026-11-30T09:12:33.000000Z"
        doc["articles"][0]["body"] = "第一段。\n\n## 小标题\n\n第二段。"
        (root / "data" / "articles.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

        build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        generated = (root / "content" / "generated" / "articles" / "article-n1.md").read_text(encoding="utf-8")
        self.assertIn('updatedOn: "2026-11-30"', generated)
        self.assertIn("hasHeadings: true", generated)
        self.assertNotIn('date: "', generated)  # 不再用保留键 date，避免 Hugo 解析成时间戳
        row = json.loads((root / "data" / "article-list-runtime.json").read_text(encoding="utf-8"))["items"][0]
        self.assertEqual(row["displayDate"], "2026-11-30")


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
        self.assertIn('outbound: "https://a.example/p1"', page)
        self.assertIn('rel: "sponsored nofollow noopener"', page)
        self.assertIn("| 套餐资费 | 29元/月，100G通用流量。 |", page)  # 官方转录只做表格化排版
        self.assertIn("### 套餐包含什么", page)  # intro 结构化段落在 Python 侧渲染
        self.assertFalse((root / "content" / "generated" / "nav" / "api-2.md").exists())

    def test_nav_generation_does_not_touch_data(self):
        root = make_root(with_nav=True)
        data_before = {p.name: p.read_bytes() for p in (root / "data").iterdir()}
        build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        data_after = {p.name: p.read_bytes() for p in (root / "data").iterdir()}
        self.assertEqual({k: v for k, v in data_after.items()
                          if k not in {"ledger-runtime.json", "jsonld-runtime.json",
                                       "regions-runtime.json", "nav-cards-runtime.json",
                                       "article-list-runtime.json", "home-runtime.json",
                                       "list-meta-runtime.json"}}, data_before)

    def test_article_links_only_to_nav_detail_pages(self):
        root = make_root(with_nav=True)
        build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        generated = (root / "content" / "generated" / "articles" / "article-n1.md").read_text(encoding="utf-8")
        self.assertIn('"id": "api-1"', generated)
        self.assertIn('"/nav/api-1/"', generated)
        self.assertIn('"title": "29元100G"', generated)
        self.assertNotIn("api-2", generated)  # 无详情页 → 不建空壳链接
        self.assertNotIn("https://a.example", generated)  # 外部出站只在 nav 详情页

    def test_nav_page_injects_source_and_related_articles(self):
        root = make_root(with_nav=True)
        build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        page = (root / "content" / "generated" / "nav" / "api-1.md").read_text(encoding="utf-8")
        self.assertIn('relatedArticles:', page)
        self.assertIn('article-n1', page)  # 反向关联来自文章 navIds
        self.assertIn('source:', page)

    def test_index_template_uses_card_partial_no_outbound(self):
        tpl = (REPO / "layouts" / "index.html").read_text(encoding="utf-8")
        self.assertIn('partial "simcard.html"', tpl)
        self.assertNotIn('rel="sponsored nofollow noopener"', tpl)  # 出口 rel 收在 partial 内
        self.assertNotIn("promoUrl", tpl)  # 出口 URL 不上卡片
        self.assertNotIn("已核对入口", tpl)  # 标题已改为套餐语义

    def test_nav_page_injects_derived_sim_for_hero(self):
        root = make_root(with_nav=True)
        build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        page = (root / "content" / "generated" / "nav" / "api-1.md").read_text(encoding="utf-8")
        runtime = json.loads((root / "data" / "nav-cards-runtime.json").read_text(encoding="utf-8"))
        card = next(c for c in runtime["items"] if c["navId"] == "api-1")
        self.assertIn("sim:", page)
        for key in ("headline", "price", "chips", "metrics", "blockText"):
            self.assertIn(f'"{key}"', page)
        self.assertIn(card["sim"]["headline"], page)
        self.assertIn(card["sim"]["price"], page)
        self.assertFalse((root / "content" / "generated" / "nav" / "api-2.md").exists())

    def test_nav_hero_template_contract(self):
        tpl = (REPO / "layouts" / "nav.html").read_text(encoding="utf-8")
        css = (REPO / "static" / "css" / "site.css").read_text(encoding="utf-8")
        self.assertIn("{{ $sim := .Params.sim | default dict }}", tpl)
        self.assertIn('class="detail-hero', tpl)
        self.assertIn('detail-hero__img', tpl)
        self.assertIn('sim-card__metrics', tpl)
        self.assertIn('sim-btn--lg', tpl)
        self.assertIn('<div class="prose">{{ .Content }}</div>', tpl)
        self.assertIn('<div class="exit">', tpl)  # 页底辅助入口保留
        self.assertNotIn("唯一出站", tpl)
        self.assertNotIn("<script", tpl.lower())
        self.assertIn(".detail-hero {", css)
        self.assertIn(".detail-hero--plain", css)
        self.assertIn(".detail-hero__actions .sim-btn { width: 100%; }", css)
        self.assertNotIn("<script", css.lower())

    def test_body_key_values_become_spec_table_without_changing_values(self):
        md = build_site._body_to_spec_md(
            "套餐名称：29元192G\n资费|说明：A|B\n1、首充100元\n月租费用:29元/月")
        self.assertIn("| 套餐名称 | 29元192G |", md)
        self.assertIn(r"| 资费\|说明 | A\|B |", md)  # 管道符转义，不丢值
        self.assertIn("1、首充100元", md)
        self.assertIn("| 月租费用 | 29元/月 |", md)

    def test_nav_page_injects_related_nav_from_same_category(self):
        root = make_root(with_nav=True)
        nav_path = root / "data" / "navlinks.json"
        doc = json.loads(nav_path.read_text(encoding="utf-8"))
        doc["items"].append({"navId": "api-3", "title": "套餐三", "summary": "30元150G",
                             "url": "https://a.example/p3",
                             "tags": ["广电", "topic:pricing", "30元/月", "150G通用"]})
        nav_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        detail_path = root / "data" / "nav-details.json"
        det = json.loads(detail_path.read_text(encoding="utf-8"))
        det["pages"].append({"navId": "api-3", "title": "套餐三",
                             "body": "月租费用：30元/月\n通用流量：150G",
                             "source": "official-api-transcript"})
        detail_path.write_text(json.dumps(det, ensure_ascii=False), encoding="utf-8")
        build_site.run_build(root, runner=lambda cmd, cwd: Proc())
        page = (root / "content" / "generated" / "nav" / "api-1.md").read_text(encoding="utf-8")
        self.assertIn("relatedNav:", page)
        self.assertIn('"/nav/api-3/"', page)
        self.assertNotIn('"navId": "api-1"', page.split("relatedNav:", 1)[1])

    def test_nav_footer_removes_sources_and_adds_related_nav(self):
        tpl = (REPO / "layouts" / "nav.html").read_text(encoding="utf-8")
        css = (REPO / "static" / "css" / "site.css").read_text(encoding="utf-8")
        self.assertNotIn('class="sources"', tpl)
        self.assertIn('class="related-nav"', tpl)
        self.assertIn("showRelatedNav", tpl)
        order = [tpl.find('<div class="prose">'), tpl.find('class="related-nav"'),
                 tpl.find('<div class="exit">')]
        self.assertEqual(order, sorted(order))
        self.assertIn(".related-nav__grid {", css)
        self.assertIn(".nav-detail .prose table {", css)
        self.assertIn("display: table; table-layout: fixed;", css)
        self.assertIn(".nav-detail .prose table th:first-child, .nav-detail .prose table td:first-child {", css)
        self.assertIn(".nav-detail .prose table tbody tr:nth-child(even) td {", css)
        self.assertNotIn(".nav-detail .prose table th { width: 8em;", css)
        self.assertIn(".related-nav__grid { grid-template-columns: 1fr; }", css)


class HeroTests(unittest.TestCase):
    """首屏 hero：eyebrow 域名化、两栏结构、入口配置驱动、排行区块开关。"""

    def test_hero_eyebrow_uses_site_domain(self):
        index = (REPO / "layouts" / "index.html").read_text(encoding="utf-8")
        eyebrow_line = next(x for x in index.splitlines() if "hero-eyebrow" in x and "Params" in x)
        # siteDomain 必须优先于 heroEyebrow 默认值
        self.assertLess(eyebrow_line.index("siteDomain"), eyebrow_line.index("heroEyebrow"))
        config = (REPO / "hugo.toml").read_text(encoding="utf-8")
        self.assertIn('siteDomain = "kaka.yxtcfw.cn"', config)

    def test_hero_two_column_structure(self):
        index = (REPO / "layouts" / "index.html").read_text(encoding="utf-8")
        for token in ('class="hero-inner"', 'class="hero-main"', 'class="hero-entries"', 'with $.Site.Params.heroEntries'):
            self.assertIn(token, index)
        css = (REPO / "static" / "css" / "site.css").read_text(encoding="utf-8")
        self.assertIn(".hero-inner { display: grid;", css)
        self.assertIn(".hero-entries { display: grid;", css)
        self.assertIn(".hero-inner { grid-template-columns: minmax(0, 1fr);", css)  # 移动端堆叠

    def test_hero_entries_are_config_driven(self):
        index = (REPO / "layouts" / "index.html").read_text(encoding="utf-8")
        self.assertIn("showHeroEntries", index)
        self.assertIn(".enabled | default true", index)
        self.assertIn("hero-entry__label", index)
        self.assertIn("with .note", index)
        self.assertIn('hasPrefix $u "#"', index)  # 页内锚点不被 relURL 加前缀
        config = (REPO / "hugo.toml").read_text(encoding="utf-8")
        self.assertIn("showHeroEntries = true", config)
        self.assertIn("[[params.heroEntries]]", config)
        # 三个入口：按地区办理 / 所有流量卡 / 排行
        self.assertEqual(config.count("[[params.heroEntries]]"), 3)
        self.assertIn('label = "按地区办理"', config)
        self.assertIn('label = "所有流量卡"', config)
        self.assertIn('label = "排行"', config)
        self.assertIn('url = "#regions"', config)
        self.assertIn('url = "#entries"', config)
        self.assertIn('url = "/ranks/best-value/"', config)
        # 旧入口已移除
        for gone in ('label = "文章"', 'url = "#categories"', 'url = "/status/"'):
            self.assertNotIn(gone, config)
        # 已核对条目区块标题（与 hero 入口文案区分）
        self.assertIn('entriesTitle = "全部套餐"', config)

    def test_params_scalars_not_swallowed_by_array_table(self):
        # TOML 数组表之后的普通键会被吞进最后一个数组元素（曾引入过该 bug）。
        params = tomllib.loads((REPO / "hugo.toml").read_text(encoding="utf-8"))["params"]
        self.assertEqual(params["entriesTitle"], "全部套餐")
        self.assertNotIn("entriesTitle", params["heroEntries"][-1])
        for key in ("entriesNote", "ledgerLabel", "regionsTitle", "exitNote",
                    "relatedNavTitle", "regionPickerManualNote"):
            self.assertIn(key, params)
            self.assertNotIn(key, params["heroEntries"][-1])
        self.assertEqual(set(params["heroEntries"][-1]), {"label", "url", "note"})

    def test_home_ranks_block_disabled_but_rank_links_kept(self):
        config = (REPO / "hugo.toml").read_text(encoding="utf-8")
        self.assertIn("showRanks = false", config)
        base = (REPO / "layouts" / "baseof.html").read_text(encoding="utf-8")
        self.assertIn('"/ranks/best-value/"', base)  # 顶部导航排行链接保留
        index = (REPO / "layouts" / "index.html").read_text(encoding="utf-8")
        self.assertIn('showRanks', index)  # 首页区块仍受开关控制，可回退


class FrontendTests(unittest.TestCase):
    """通用前端模板契约：令牌、SEO、模块开关、五类页面组件。"""

    def test_css_has_design_tokens_and_no_js(self):
        css = (REPO / "static" / "css" / "site.css").read_text(encoding="utf-8")
        for token in ("--text:", "--bg:", "--accent:", "--container:",
                      "--measure:", "prefers-color-scheme", "prefers-reduced-motion"):
            self.assertIn(token, css)
        self.assertNotIn("<script", css)

    def test_head_has_seo(self):
        head = (REPO / "layouts" / "partials" / "head.html").read_text(encoding="utf-8")
        for token in ("rel=\"canonical\"", "og:title", "og:url", "application/ld+json",
                      "name=\"robots\"", "viewport"):
            self.assertIn(token, head)

    def test_baseof_has_skip_link_landmarks_and_modules(self):
        base = (REPO / "layouts" / "baseof.html").read_text(encoding="utf-8")
        for token in ("skip-link", "<header", "<main", "<footer", "aria-current",
                      ".Site.Params.nav.articles", '"/articles/"'):
            self.assertIn(token, base)
        # header 只留首页+文章，不再自动列内容树分类、不再放运行状态
        self.assertNotIn("tree.nodes", base)
        self.assertNotIn("/status/", base)
        self.assertNotIn("/categories/", base)

    def test_templates_use_module_switches(self):
        for name in ("nav.html", "single.html"):
            tpl = (REPO / "layouts" / name).read_text(encoding="utf-8")
            self.assertIn(".Site.Params.modules.showBreadcrumb", tpl)
            self.assertIn(".Site.Params.modules.showToc", tpl)
            self.assertIn("article-layout", tpl)

    def test_bloglist_and_nav_use_data_not_section(self):
        bloglist = (REPO / "layouts" / "bloglist.html").read_text(encoding="utf-8")
        self.assertIn('index .Site.Data "article-list-runtime"', bloglist)
        self.assertIn("post-row", bloglist)
        self.assertIn("displayDate", bloglist)  # 日期截断派生，不用 slice
        self.assertNotIn("slice", bloglist)
        index = (REPO / "layouts" / "index.html").read_text(encoding="utf-8")
        self.assertIn('partial "simcard.html"', index)
        self.assertIn("nav-ledger", index)
        self.assertIn("class=\"empty\"", index)
        self.assertNotIn('partial "filterbar.html"', index)
        self.assertNotIn('showFilters', index)

    def test_simcard_uses_sim189_info_layer(self):
        card = (REPO / "layouts" / "partials" / "simcard.html").read_text(encoding="utf-8")
        for token in ("$sim.headline", "$sim.chips", "$sim.metrics", "$sim.blockText",
                      "$sim.price", "查看详情", "官方办理", "$card.checkedDate", "checked-badge", "核对日期：",
                      "sponsored nofollow noopener", "flip-card__face--front",
                      'loading="lazy"', "sim-card__metrics"):
            self.assertIn(token, card)
        self.assertIn('<article class="nav-card', card)
        self.assertNotIn("navfacts.html", card)
        # 四类页面共用同一张卡，不再各写一套信息行
        for name in ("index.html", "list.html", "rank.html", "region.html"):
            caller = (REPO / "layouts" / name).read_text(encoding="utf-8")
            self.assertIn('partial "simcard.html"', caller)
            self.assertNotIn('partial "navcard.html"', caller)

    def test_navlinks_v5_has_no_unknown_top_level_fields(self):
        doc = json.loads((REPO / "data" / "navlinks.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], "navlinks/v5")
        # source 审计标注；spec 是接口原文抽取字段；clean/urlKey 是清洗层审计与去重键
        allowed = {"navId", "title", "summary", "url", "image", "tags", "source",
                   "operator", "detailRef", "spec", "clean", "urlKey"}
        for item in doc["items"]:
            self.assertTrue(set(item.keys()).issubset(allowed), item.get("navId"))
            self.assertTrue(item.get("navId"))
            self.assertTrue(item.get("title"))
            self.assertTrue(isinstance(item.get("tags"), list))
        self.assertFalse((REPO / "data" / "card-fields.json").exists())

    def test_category_page_groups_nav_by_first_tag(self):
        tpl = (REPO / "layouts" / "list.html").read_text(encoding="utf-8")
        for token in (".Site.Data.categories.items", 'index .Site.Data "nav-cards-runtime"',
                      'partial "simcard.html"', 'index .Site.Data "home-runtime"',
                      '$op.operator', 'id="group-'):
            self.assertIn(token, tpl)
        self.assertNotIn(".Site.Data.navlinks.items", tpl)
        self.assertNotIn("cat-chips", tpl)
        self.assertNotIn("where $navItems \"category\"", tpl)
        self.assertNotIn(".Site.Data.tree.nodes", tpl)

    def test_collection_all_page_has_top_n_more_link(self):
        tpl = (REPO / "layouts" / "collections.html").read_text(encoding="utf-8")
        css = (REPO / "static" / "css" / "site.css").read_text(encoding="utf-8")
        self.assertIn('$isAll := not .Params.currentSlug', tpl)
        self.assertIn('{{ with .moreUrl }}', tpl)
        self.assertIn('查看该运营商全部入口', tpl)
        self.assertIn('partial "simcard.html"', tpl)  # 独立页仍用完整卡
        self.assertIn('.nav-group-more', css)
        cfg = json.loads((REPO / "config" / "home.json").read_text(encoding="utf-8"))
        self.assertTrue(1 <= int(cfg.get("collectionGroupTopN") or 0) <= 20)

    def test_css_has_navcard_tag_variants_and_no_host(self):
        css = (REPO / "static" / "css" / "site.css").read_text(encoding="utf-8")
        for token in (".nav-card__tags", ".tag--topic", ".tag--spec",
                      ".nav-card { display: flex", ".nav-card__media { flex: 0 0 96px",
                      ".nav-card__body { flex: 1 1 auto", ".nav-card__media { display: none",
                      ".nav-card__facts .fact:not(:last-child)::after",
                      ".nav-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr))"):
            self.assertIn(token, css)
        self.assertNotIn(".nav-card__host", css)
        self.assertNotIn(".nav-card__icon", css)
        self.assertNotIn(".nav-card__thumb", css)
        self.assertNotIn("auto-fill, minmax(240px", css)
        for token in (".sim-card__headline", ".sim-card__chips", ".sim-card__metrics",
                      ".sim-metric__value", ".sim-card__block", ".sim-btn--primary",
                      ".sim-chip--price"):
            self.assertIn(token, css)

    def test_shared_simcard_keeps_lazy_media_and_two_column_grid(self):
        card = (REPO / "layouts" / "partials" / "simcard.html").read_text(encoding="utf-8")
        self.assertIn('flip-card__face--front', card)
        self.assertIn('loading="lazy"', card)
        self.assertIn('decoding="async"', card)
        self.assertNotIn('nav-card__thumb', card)
        css = (REPO / "static" / "css" / "site.css").read_text(encoding="utf-8")
        self.assertIn("grid-template-columns: repeat(2, minmax(0, 1fr))", css)

    def test_full_frontend_components_present(self):
        base = (REPO / "layouts" / "baseof.html").read_text(encoding="utf-8")
        self.assertIn('"/ranks/best-value/"', base)
        self.assertIn(".Site.Params.nav.rank", base)
        self.assertNotIn('"/search/"', base)
        self.assertNotIn("region-entry", base)
        self.assertNotIn("region-picker.html", base)
        config = (REPO / "hugo.toml").read_text(encoding="utf-8")
        for key in ("showHero", "showCategories", "showLatest", "showRegions"):
            self.assertIn(key, config)
        self.assertIn("showSearch = false", config)
        self.assertIn("showRegionPicker = false", config)
        self.assertNotIn("showFilters", config)
        card = (REPO / "layouts" / "partials" / "simcard.html").read_text(encoding="utf-8")
        self.assertIn('loading="lazy"', card)
        self.assertIn('decoding="async"', card)
        self.assertNotIn("data-tags=", card)
        self.assertFalse((REPO / "layouts" / "partials" / "filterbar.html").exists())
        self.assertFalse((REPO / "layouts" / "search.html").exists())
        css = (REPO / "static" / "css" / "site.css").read_text(encoding="utf-8")
        self.assertIn(".sr-only", css)
        for token in (".search-form", ".search-results", ".region-picker", ".region-entry"):
            self.assertNotIn(token, css)
        for token in (".filterbar", ".cat-chips", ".filter.is-active", ".nav-card[hidden]"):
            self.assertNotIn(token, css)
        self.assertTrue((REPO / "layouts" / "404.html").is_file())


class RankTopicTests(unittest.TestCase):
    def test_rank_pages_sorted_from_official_details_no_network(self):
        root = make_root(with_nav=True)
        nav = json.loads((root / "data" / "navlinks.json").read_text(encoding="utf-8"))
        nav["items"][1]["tags"] = ["联通套餐", "联通", "19元/月", "50G通用"]
        (root / "data" / "navlinks.json").write_text(json.dumps(nav, ensure_ascii=False), encoding="utf-8")
        details = json.loads((root / "data" / "nav-details.json").read_text(encoding="utf-8"))
        details["pages"][0]["body"] += "\n合约期限：12个月\n禁发地区：广东省,河南省"
        (root / "data" / "nav-details.json").write_text(json.dumps(details, ensure_ascii=False), encoding="utf-8")
        before = {p.name: p.read_bytes() for p in (root / "data").iterdir()}

        views = build_site._rank_views(root)
        # 全部榜单按性价比（通用÷月租）降序：api-1=100/29≈3.45 > api-2=50/19≈2.63
        self.assertEqual([c["navId"] for c in views["bestValue"]], ["api-1", "api-2"])
        self.assertEqual([c["navId"] for c in views["lowPrice"]], ["api-1", "api-2"])
        self.assertEqual(views["enrich"], {"contractPeriod": 1, "noCitys": 1})
        # 关键信息走结构化 keyFacts，不再重复追加到 tags/summary
        self.assertEqual(views["bestValue"][0]["keyFacts"], [
            {"label": "月租", "value": "29元/月"},
            {"label": "通用", "value": "100G"},
            {"label": "合约", "value": "12个月"},
            {"label": "禁发", "value": "2地"},
        ])
        self.assertNotIn("12个月合约", views["bestValue"][0]["tags"])
        self.assertNotIn("禁发2地", views["bestValue"][0]["tags"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in (root / "data").iterdir()})

    def test_rank_and_topic_pages_generated(self):
        root = make_root(with_nav=True)
        nav = json.loads((root / "data" / "navlinks.json").read_text(encoding="utf-8"))
        nav["items"][0]["tags"] = ["广电", "29元/月", "100G通用", "200分钟"]
        (root / "data" / "navlinks.json").write_text(json.dumps(nav, ensure_ascii=False), encoding="utf-8")
        details = json.loads((root / "data" / "nav-details.json").read_text(encoding="utf-8"))
        details["pages"][0]["body"] += (
            "\n合约期限：24个月\n禁发地区：广东省,河南省,河北省\n年龄要求：18-65周岁\n")
        (root / "data" / "nav-details.json").write_text(
            json.dumps(details, ensure_ascii=False), encoding="utf-8")
        tree = json.loads((root / "data" / "tree.json").read_text(encoding="utf-8"))
        tree["concepts"] = [{"id": "n1", "type": "QuestionConcept", "prefLabel": "问题一",
                             "definition": "说明"}]
        (root / "data" / "tree.json").write_text(json.dumps(tree, ensure_ascii=False), encoding="utf-8")
        target = root / "content" / "generated"
        target.mkdir(parents=True, exist_ok=True)
        report = {}
        build_site._write_rank_pages(root, target, report)
        # 只有含性价比信号的子集会生成页：bestValue / lowPrice / leastBlocked
        self.assertEqual(report["generatedRankPages"], 3)
        self.assertEqual(report["generatedTopicPages"], 1)
        low = (target / "ranks" / "best-value.md").read_text(encoding="utf-8")
        self.assertIn('layout: "rank"', low)
        for slug in ("best-value", "low-price", "least-blocked"):
            self.assertTrue((target / "ranks" / f"{slug}.md").is_file(), slug)
        # 无信号的子集不建空壳页
        for slug in ("high-flow", "most-call", "no-contract"):
            self.assertFalse((target / "ranks" / f"{slug}.md").exists(), slug)
        least = (target / "ranks" / "least-blocked.md").read_text(encoding="utf-8")
        self.assertIn('rankSlug: "least-blocked"', least)
        self.assertIn('title: "少禁区性价比榜"', least)
        topic = (target / "topics" / "n1.md").read_text(encoding="utf-8")
        self.assertIn('layout: "topic"', topic)
        self.assertIn("article-n1", topic)

    def test_extra_rank_dimensions_skip_missing_fields(self):
        root = make_root(with_nav=True)
        nav = json.loads((root / "data" / "navlinks.json").read_text(encoding="utf-8"))
        nav["items"][0]["tags"] = ["广电", "29元/月", "100G通用", "200分钟"]
        (root / "data" / "navlinks.json").write_text(json.dumps(nav, ensure_ascii=False), encoding="utf-8")
        details = json.loads((root / "data" / "nav-details.json").read_text(encoding="utf-8"))
        details["pages"][0]["body"] += (
            "\n合约期限：24个月\n禁发地区：广东省,河南省,河北省\n年龄要求：18-65周岁\n")
        (root / "data" / "nav-details.json").write_text(
            json.dumps(details, ensure_ascii=False), encoding="utf-8")
        views = build_site._rank_views(root)
        # 有性价比信号 + 命中子集的榜单含 api-1
        for key in ("bestValue", "lowPrice", "leastBlocked"):
            self.assertEqual([c["navId"] for c in views[key]], ["api-1"], key)
        # 缺字段/未达门槛的子集为空，不伪造
        for key in ("highFlow", "mostCall", "noContract"):
            self.assertEqual(views[key], [], key)
        self.assertEqual(views["leastBlocked"][0]["keyFacts"][-1],
                         {"label": "禁发", "value": "3地"})

    def test_region_specific_cards_not_in_least_blocked_rank(self):
        for region_statement in ("仅限重庆", "仅发成都 南充 宜宾 达州", "以运营商审核为准"):
            with self.subTest(statement=region_statement):
                root = make_root(with_nav=True)
                details = json.loads((root / "data" / "nav-details.json").read_text(encoding="utf-8"))
                details["pages"][0]["body"] = (
                    f"套餐资费：29元/月，100G通用流量。\n禁发地区：{region_statement}")
                details["pages"].append({
                    "navId": "api-2", "body": "套餐资费：19元/月\n禁发地区：广东省,河南省",
                })
                (root / "data" / "nav-details.json").write_text(
                    json.dumps(details, ensure_ascii=False), encoding="utf-8")
                views = build_site._rank_views(root)
                # 地区专属文案（仅限/仅发/审核为准）不产生「N地」禁发事实，
                # 少禁区子集因此不误收；api-2 正文的「广东省,河南省」也不构成 N地。
                self.assertNotIn("api-1", [c["navId"] for c in views["leastBlocked"]])
                specific = next(c for c in views["bestValue"] if c["navId"] == "api-1")
                self.assertNotIn("禁发", [f["label"] for f in specific["keyFacts"]])

    def test_least_blocked_counts_fullwidth_commas(self):
        root = make_root(with_nav=True)
        details = json.loads((root / "data" / "nav-details.json").read_text(encoding="utf-8"))
        details["pages"][0]["body"] += "\n禁发地区：黑龙江，辽宁，北京，新疆，西藏"
        details["pages"].append({
            "navId": "api-2", "body": "禁发地区：广东省,河南省,江苏省",
        })
        (root / "data" / "nav-details.json").write_text(
            json.dumps(details, ensure_ascii=False), encoding="utf-8")
        views = build_site._rank_views(root)
        # 全角逗号正确计数为 5 地，api-1 命中「≤5地」少禁区子集；
        # api-2 缺流量无性价比信号，不进任何榜单。
        self.assertEqual([c["navId"] for c in views["leastBlocked"]], ["api-1"])
        self.assertEqual(views["leastBlocked"][0]["keyFacts"][-1],
                         {"label": "禁发", "value": "5地"})

    def test_rank_gate_empty_data_no_fabrication(self):
        root = Path(tempfile.mkdtemp())
        (root / "data").mkdir()
        (root / "hugo.toml").write_text('baseURL = "/"\n', encoding="utf-8")
        (root / "data" / "tree.json").write_text("{}", encoding="utf-8")
        target = root / "content" / "generated"
        target.mkdir(parents=True)
        report = {}
        build_site._write_rank_pages(root, target, report)
        self.assertEqual(report["generatedRankPages"], 0)
        self.assertEqual(report["generatedTopicPages"], 0)
        self.assertFalse((target / "ranks" / "low-price.md").exists())

    def test_rank_nav_and_home_entry_points(self):
        rank = (REPO / "layouts" / "rank.html").read_text(encoding="utf-8")
        for token in ('class="rank-nav"', ".Params.rankNav", ".Params.rankSlug", "aria-current"):
            self.assertIn(token, rank)
        index = (REPO / "layouts" / "index.html").read_text(encoding="utf-8")
        self.assertIn('$meta.rankLinks', index)  # 榜单入口数据驱动，不在模板硬编码 slug
        self.assertNotIn('"longest-contract"', index)
        self.assertNotIn('"widest-age"', index)
        base = (REPO / "layouts" / "baseof.html").read_text(encoding="utf-8")
        self.assertIn('"/ranks/best-value/"', base)

    def test_rank_rules_come_from_config(self):
        doc = json.loads((REPO / "config" / "collections.json").read_text(encoding="utf-8"))
        self.assertEqual([s["slug"] for s in doc["collections"]], [
            "best-value", "low-price", "high-flow",
            "most-call", "least-blocked", "no-contract"])
        for spec in doc["collections"]:
            self.assertEqual(spec["value"]["field"], "spec.costPerformance")
        root = make_root(with_nav=True)
        # 给 api-2 补流量信号，使两卡都有性价比（best-value 无筛选）
        nav = json.loads((root / "data" / "navlinks.json").read_text(encoding="utf-8"))
        nav["items"][1]["tags"].append("50G通用")
        (root / "data" / "navlinks.json").write_text(json.dumps(nav, ensure_ascii=False), encoding="utf-8")
        cfg_path = root / "config" / "collections.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["collections"] = [dict(cfg["collections"][0], slug="custom-flow",
                                   viewKey="customFlow", title="自定义榜单")]
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        views = build_site._rank_views(root)
        self.assertEqual([c["navId"] for c in views["customFlow"]], ["api-1", "api-2"])
        self.assertNotIn("lowPrice", views)
        target = root / "content" / "generated"
        target.mkdir(parents=True, exist_ok=True)
        report = {}
        build_site._write_rank_pages(root, target, report)
        self.assertEqual(report["generatedRankPages"], 1)
        self.assertTrue((target / "ranks" / "custom-flow.md").is_file())
        self.assertFalse((target / "ranks" / "low-price.md").exists())

    def test_empty_rank_config_generates_no_pages(self):
        root = make_root(with_nav=True)
        (root / "config" / "collections.json").write_text(
            json.dumps({"schema": "collections/v1", "collections": []}, ensure_ascii=False),
            encoding="utf-8")
        target = root / "content" / "generated"
        target.mkdir(parents=True, exist_ok=True)
        report = {}
        build_site._write_rank_pages(root, target, report)
        self.assertEqual(report["generatedRankPages"], 0)
        self.assertFalse((target / "ranks" / "low-price.md").exists())

    def test_rank_templates_have_no_client_js(self):
        for name in ("rank.html", "topic.html"):
            text = (REPO / "layouts" / name).read_text(encoding="utf-8")
            self.assertNotIn("<script", text)
            self.assertNotIn("fetch(", text)


class FlipCardTests(unittest.TestCase):
    """零 JS 翻转卡：上半翻转（正图/背详情），下半固定（名称/价格/入口）。"""

    def setUp(self):
        self.card = (REPO / "layouts" / "partials" / "simcard.html").read_text(encoding="utf-8")
        self.css = (REPO / "static" / "css" / "site.css").read_text(encoding="utf-8")

    def test_zero_js_checkbox_toggle(self):
        for token in ('type="checkbox"', 'class="flip-card__toggle sr-only"',
                      'for="{{ $flipID }}"', 'id="{{ $flipID }}"',
                      'page.Scratch.Get "flipcard-seq"', 'page.Scratch.Set "flipcard-seq"'):
            self.assertIn(token, self.card)
        for token in ("<script", "onclick=", "addEventListener", "onchange="):
            self.assertNotIn(token, self.card)

    def test_css_drives_flip_without_script(self):
        for token in ('.flip-card__toggle:checked + .flip-card__scene .flip-card__inner',
                      'transform: rotateY(180deg)', 'transform-style: preserve-3d',
                      'perspective: 1000px', 'backface-visibility: hidden',
                      '.flip-card__face--back { transform: rotateY(180deg)'):
            self.assertIn(token, self.css)
        self.assertNotIn("<script", self.css)

    def test_front_image_back_details(self):
        for token in ('class="flip-card__face flip-card__face--front"',
                      'class="flip-card__face flip-card__face--back"',
                      '{{ if and $card.image (not $isBlocked) }}', '$sim.headline', '$sim.chips',
                      '$sim.metrics', '$sim.blockText'):
            self.assertIn(token, self.card)
        # 背面详情仍在 DOM 中，未用 hidden / aria-hidden 整体屏蔽
        self.assertNotIn('aria-hidden="true" class="flip-card__face--back', self.card)

    def test_no_image_card_shows_details_without_flip(self):
        # 无主图走 {{ else }} 分支：直接铺详情，无 checkbox / label / flip 结构
        static_branch = self.card.split('{{/* 无图或本地区明确不办：', 1)[1].split('*/}}', 1)[1]
        self.assertIn('nav-card nav-card--static', static_branch)
        self.assertIn('class="nav-card__detail"', static_branch)
        for token in ('$sim.headline', '$sim.chips', '$sim.metrics', '$sim.blockText'):
            self.assertIn(token, static_branch)
        for token in ('checkbox', 'flip-card__scene', 'flip-card__inner',
                      'flip-card__face', 'flip-card__toggle', 'page.Scratch'):
            self.assertNotIn(token, static_branch)
        for token in ('.nav-card--static { display: block',
                      '.nav-card__detail { display: block; min-height: 220px'):
            self.assertIn(token, self.css)

    def test_blocked_variant_skips_flip_and_image(self):
        """本地区明确不办的卡不走翻转、不渲染主图：看图对不办的产品无意义。"""
        self.assertIn('{{ $isBlocked := eq $variant "blocked" }}', self.card)
        self.assertIn('{{ if and $card.image (not $isBlocked) }}', self.card)
        # 静态分支仍带 variant 类名，blocked 的边框/透明度样式照常生效
        self.assertIn('nav-card nav-card--static{{ with $variant }}', self.card)
        static_branch = self.card.split('{{/* 无图或本地区明确不办：', 1)[1].split('*/}}', 1)[1]
        self.assertNotIn('<img', static_branch)
        self.assertNotIn('$card.image', static_branch)

    def test_large_screen_three_column_breakpoints(self):
        # ≥1200px 三列；基础两列与 <720px 单列保留
        self.assertIn('@media (min-width: 1200px)', self.css)
        self.assertIn('grid-template-columns: repeat(3, minmax(0, 1fr))', self.css)
        self.assertIn('.nav-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr))', self.css)
        self.assertIn('@media (max-width: 719px)', self.css)
        self.assertIn('.nav-grid { grid-template-columns: 1fr; }', self.css)

    def test_name_price_entry_fixed_in_bar(self):
        bar = self.card.split('<div class="nav-card__bar">', 1)[1]
        for token in ('class="nav-card__title"', '$sim.price', '查看详情', '官方办理',
                      'sponsored nofollow noopener'):
            self.assertIn(token, bar)
        # 固定条在翻转区之后，不参与 3D 旋转
        self.assertLess(self.card.index('class="flip-card"'),
                        self.card.index('<div class="nav-card__bar">'))
        self.assertIn('.nav-card__bar { padding: 12px 16px 14px; }', self.css)

    def test_unique_id_per_card_and_three_variants_kept(self):
        # 页内自增序号保证同页多卡 id 唯一（排行页同一商品可进多榜）
        self.assertIn('{{ $seq := add (page.Scratch.Get "flipcard-seq" | default 0) 1 }}', self.card)
        self.assertIn('{{ $flipID := printf "fc-%d" $seq }}', self.card)
        for variant in ("available", "city", "blocked"):
            self.assertIn(f'.nav-card--{variant} {{', self.css)
        self.assertIn('class="nav-card nav-card--flip{{ with $variant }}', self.card)
        self.assertIn('region-badge{{ with $badgeKind }}', self.card)


class SeoTests(unittest.TestCase):
    def test_product_jsonld_only_from_real_tags(self):
        nav = {"navId": "api-1", "title": "套餐一"}
        self.assertIsNone(build_site._product_jsonld(nav, ["广电套餐", "192G通用"]))
        ld = build_site._product_jsonld(nav, ["广电套餐", "广电", "29元/月", "192G通用"])
        self.assertEqual(ld["@type"], "Product")
        self.assertEqual(ld["offers"]["price"], "29")
        self.assertEqual(ld["offers"]["priceCurrency"], "CNY")
        self.assertEqual(ld["brand"]["name"], "广电")
        self.assertIn("192", ld["description"])

    def test_nav_page_carries_product_jsonld_in_runtime_data(self):
        root = make_root(with_nav=True)
        target = root / "content" / "generated"
        target.mkdir(parents=True, exist_ok=True)
        report, ld = {}, {}
        build_site._write_nav_pages(root, target, report, jsonld_pages=ld)
        self.assertTrue((target / "nav" / "api-1.md").exists())
        self.assertIn("/nav/api-1/", ld)
        self.assertEqual(ld["/nav/api-1/"]["@type"], "Product")
        self.assertEqual(ld["/nav/api-1/"]["offers"]["priceCurrency"], "CNY")

    def test_head_jsonld_contract(self):
        head = (REPO / "layouts" / "partials" / "head.html").read_text(encoding="utf-8")
        self.assertIn('index .Site.Data "jsonld-runtime"', head)
        self.assertIn("$ldPages", head)
        self.assertIn("index $ldPages .RelPermalink", head)
        self.assertIn("application/ld+json", head)
        self.assertNotIn("FAQPage", head)
        self.assertNotIn("append $items", head)
        self.assertIn(".Params.image | default .Site.Params.ogImage", head)

    def test_item_list_jsonld_from_real_navs(self):
        ld = build_site._item_list_jsonld(
            [{"navId": "api-1", "title": "A"}, {"navId": "api-2", "title": "B"}],
            "https://kaka.yxtcfw.cn/")
        self.assertEqual(ld["@type"], "ItemList")
        self.assertEqual(ld["numberOfItems"], 2)
        self.assertEqual(len(ld["itemListElement"]), 2)
        self.assertEqual(ld["itemListElement"][0]["position"], 1)
        self.assertEqual(ld["itemListElement"][1]["url"], "https://kaka.yxtcfw.cn/nav/api-2/")
        self.assertIsNone(build_site._item_list_jsonld([], "https://example.com/"))

    def test_item_list_jsonld_skips_entries_without_page(self):
        ld = build_site._item_list_jsonld([
            {"navId": "api-1", "title": "A", "hasPage": False},
            {"navId": "api-2", "title": "B", "hasPage": True},
        ], "https://kaka.yxtcfw.cn/")
        self.assertEqual(ld["numberOfItems"], 1)
        self.assertEqual(ld["itemListElement"][0]["url"], "https://kaka.yxtcfw.cn/nav/api-2/")

    def test_ledger_stats_computed_from_real_data(self):
        root = make_root(with_nav=True)
        stats = build_site._ledger_stats(root)
        self.assertEqual(stats["itemCount"], 2)
        self.assertEqual(stats["detailCount"], 1)
        self.assertEqual(stats["minPrice"], "19")
        self.assertEqual(stats["operatorCount"], 2)  # tags 中广电/联通两个运营商短名
        self.assertEqual(stats["lastChecked"], "")

    def test_ledger_stats_no_fabrication(self):
        root = Path(tempfile.mkdtemp())
        (root / "data").mkdir()
        stats = build_site._ledger_stats(root)
        self.assertEqual(stats, {"itemCount": 0, "detailCount": 0, "operatorCount": 0,
                                 "minPrice": "", "lastChecked": ""})

    def test_index_ledger_reads_stats_not_hardcoded(self):
        index = (REPO / "layouts" / "index.html").read_text(encoding="utf-8")
        self.assertIn('index $site.Data "ledger-runtime"', index)
        self.assertIn("$stats.minPrice", index)
        self.assertNotIn("100万", index)

    def test_write_generated_emits_runtime_ledger_and_jsonld_data(self):
        root = make_root(with_nav=True)
        report = {}
        build_site._write_generated(root, report)
        ledger = json.loads((root / "data" / "ledger-runtime.json").read_text(encoding="utf-8"))
        self.assertEqual(ledger, build_site._ledger_stats(root))
        self.assertEqual(report["ledgerRuntimeFile"], "data/ledger-runtime.json")
        doc = json.loads((root / "data" / "jsonld-runtime.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], "jsonld-runtime/v1")
        self.assertIn("/", doc["pages"])
        self.assertEqual(doc["pages"]["/"]["@type"], "ItemList")
        self.assertEqual(doc["pages"]["/"]["numberOfItems"],
                         len(doc["pages"]["/"]["itemListElement"]))
        self.assertEqual(report["jsonldRuntimeFile"], "data/jsonld-runtime.json")
        self.assertGreaterEqual(report["jsonldPageCount"], 1)

    def test_write_generated_emits_runtime_regions_data(self):
        root = make_root(with_nav=True)
        report = {}
        build_site._write_generated(root, report)
        doc = json.loads((root / "data" / "regions-runtime.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], "regions-runtime/v2")
        self.assertEqual(report["regionsRuntimeFile"], "data/regions-runtime.json")
        self.assertIn("classified", report["regionSummary"])
        self.assertIn("disclaimer", report["regionSummary"])

    def test_nav_cards_runtime_drops_build_only_fields_and_uses_compact_json(self):
        root = make_root(with_nav=True)
        report = {}
        build_site._write_generated(root, report)
        raw = (root / "data" / "nav-cards-runtime.json").read_text(encoding="utf-8")
        doc = json.loads(raw)
        self.assertEqual(doc["schema"], "nav-cards-runtime/v1")
        for card in doc["items"]:
            self.assertNotIn("tags", card)
            self.assertIn("navId", card)
            self.assertIn("operator", card)  # list.html 分组依赖
            self.assertIn("sim", card)
            self.assertIn("keyFacts", card)  # 构建门禁仍依赖
        self.assertNotIn("\n  ", raw)  # 紧凑序列化，不落缩进空白
        self.assertTrue(raw.endswith("\n"))

    def test_nav_cards_runtime_carries_official_key_facts(self):
        root = make_root(with_nav=True)
        (root / "data" / "nav-details.json").write_text(json.dumps({
            "schema": "nav-details/v1",
            "pages": [
                {"navId": "api-1", "title": "套餐一",
                 "body": "配送方式：菜鸟\n激活方式：快递激活\n年龄要求：18-65周岁\n"
                         "合约期限：12个月\n禁发地区：北京市,广东省,西藏自治区\n"},
                {"navId": "api-2", "title": "套餐二", "body": "套餐资费：19元/月。"},
            ]}, ensure_ascii=False), encoding="utf-8")
        report = {}
        build_site._write_generated(root, report)
        doc = json.loads((root / "data" / "nav-cards-runtime.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], "nav-cards-runtime/v1")
        self.assertEqual(report["navCardsRuntimeFile"], "data/nav-cards-runtime.json")
        first = next(c for c in doc["items"] if c["navId"] == "api-1")
        self.assertEqual(first["keyFacts"], [
            {"label": "月租", "value": "29元/月"},
            {"label": "通用", "value": "100G"},
            {"label": "年龄", "value": "18-65周岁"},
            {"label": "合约", "value": "12个月"},
            {"label": "配送", "value": "菜鸟"},
            {"label": "激活", "value": "快递激活"},
            {"label": "禁发", "value": "3地"},
        ])
        second = next(c for c in doc["items"] if c["navId"] == "api-2")
        self.assertEqual(second["keyFacts"], [{"label": "月租", "value": "19元/月"}])
        self.assertEqual(first["sim"]["headline"], "¥29/月 · 100G")
        self.assertEqual(first["sim"]["blockText"], "禁发 3 个地区，其余地区可发")
        self.assertEqual(len(doc["items"]), 2)

    def test_non_api_source_also_gets_facts(self):
        """新平台条目（非 api- 前缀）同样参与正文派生，不再被前缀排除。"""
        root = make_root(with_nav=True)
        nav = json.loads((root / "data" / "navlinks.json").read_text(encoding="utf-8"))
        nav["items"].append({
            "navId": "haoka87-999", "title": "新平台卡", "summary": "示例",
            "url": "https://example.com/x", "tags": [], "source": "haoka87",
        })
        (root / "data" / "navlinks.json").write_text(
            json.dumps(nav, ensure_ascii=False), encoding="utf-8")
        details = json.loads((root / "data" / "nav-details.json").read_text(encoding="utf-8"))
        details["pages"].append({
            "navId": "haoka87-999", "title": "新平台卡",
            "body": "套餐资费：39元/月。\n合约期限：12个月\n禁发地区：北京市\n",
        })
        (root / "data" / "nav-details.json").write_text(
            json.dumps(details, ensure_ascii=False), encoding="utf-8")
        report = {}
        build_site._write_generated(root, report)
        doc = json.loads((root / "data" / "nav-cards-runtime.json").read_text(encoding="utf-8"))
        card = next(c for c in doc["items"] if c["navId"] == "haoka87-999")
        labels = [f["label"] for f in card["keyFacts"]]
        # 正文里有的标准标签（合约/禁发）应被派生；月租无标准 tag 时不伪造
        self.assertIn("合约", labels)
        self.assertIn("禁发", labels)
        self.assertNotIn("月租", labels)
        self.assertTrue(card["hasPage"])
        report2 = {}
        build_site._write_generated(root, report2)
        self.assertGreaterEqual(report2.get("enrichedCards", {}).get("noCitys", 0), 1)

    def test_nav_cards_runtime_term_fact_order_and_same_price_skip(self):
        root = make_root(with_nav=True)
        details = json.loads((root / "data" / "nav-details.json").read_text(encoding="utf-8"))
        details["pages"][0]["body"] += (
            "\n合约期限：12个月\n次月起41元200G通用流量。\n禁发地区：广东省\n"
            "年龄要求：18-65周岁\n配送方式：菜鸟\n激活方式：快递激活\n")
        details["pages"].append({
            "navId": "api-2", "title": "套餐二",
            "body": "套餐资费：19元/月。\n次月起19元继续，月租不变。\n",
        })
        (root / "data" / "nav-details.json").write_text(
            json.dumps(details, ensure_ascii=False), encoding="utf-8")
        report = {}
        build_site._write_generated(root, report)
        doc = json.loads((root / "data" / "nav-cards-runtime.json").read_text(encoding="utf-8"))
        first = next(c for c in doc["items"] if c["navId"] == "api-1")
        self.assertEqual([f["label"] for f in first["keyFacts"]],
                         ["月租", "期限", "通用", "年龄", "合约", "配送", "激活", "禁发"])
        self.assertEqual(first["keyFacts"][1], {"label": "期限", "value": "次月起41元"})
        second = next(c for c in doc["items"] if c["navId"] == "api-2")
        self.assertNotIn("期限", [f["label"] for f in second["keyFacts"]])

    def test_facts_follow_benchmark_site_order_and_include_call(self):
        root = make_root(with_nav=True)
        nav = json.loads((root / "data" / "navlinks.json").read_text(encoding="utf-8"))
        nav["items"][0]["tags"] = ["联通套餐", "29元/月", "100G通用", "30G定向", "200分钟"]
        (root / "data" / "navlinks.json").write_text(
            json.dumps(nav, ensure_ascii=False), encoding="utf-8")
        details = json.loads((root / "data" / "nav-details.json").read_text(encoding="utf-8"))
        details["pages"][0]["body"] += (
            "\n合约期限：12个月\n次月起41元200G通用流量。\n禁发地区：广东省\n"
            "年龄要求：18-65周岁\n配送方式：菜鸟\n激活方式：快递激活\n")
        (root / "data" / "nav-details.json").write_text(
            json.dumps(details, ensure_ascii=False), encoding="utf-8")
        report = {}
        build_site._write_generated(root, report)
        doc = json.loads((root / "data" / "nav-cards-runtime.json").read_text(encoding="utf-8"))
        first = next(c for c in doc["items"] if c["navId"] == "api-1")
        self.assertEqual([f["label"] for f in first["keyFacts"]],
                         ["月租", "期限", "通用", "定向", "通话", "年龄", "合约",
                          "配送", "激活", "禁发"])
        self.assertIn({"label": "通话", "value": "200分钟"}, first["keyFacts"])
        self.assertIn({"label": "月租", "value": "29元/月"}, first["keyFacts"])

    def test_sim_view_maps_existing_facts_only(self):
        facts = [
            {"label": "月租", "value": "29元/月"},
            {"label": "期限", "value": "次月起41元"},
            {"label": "通用", "value": "100G"},
            {"label": "通话", "value": "200分钟"},
            {"label": "年龄", "value": "18-65周岁"},
            {"label": "合约", "value": "12个月"},
            {"label": "禁发", "value": "3地"},
        ]
        sim = build_site._sim_view(facts)
        self.assertEqual(sim["headline"], "¥29/月 · 100G")
        self.assertEqual(sim["price"], "¥29")
        self.assertEqual([c["tone"] for c in sim["chips"]],
                         ["price", "amber", "brand", "green", "muted"])
        self.assertEqual(sim["metrics"], [
            {"label": "月租费用", "value": "¥29"},
            {"label": "通用流量", "value": "100G"},
            {"label": "通话分钟", "value": "200分钟"},
            {"label": "合约期", "value": "12个月"},
        ])
        self.assertEqual(sim["blockText"], "禁发 3 个地区，其余地区可发")
        empty = build_site._sim_view([{"label": "配送", "value": "菜鸟"}])
        self.assertEqual(empty["headline"], "")
        self.assertEqual(empty["chips"], [])
        self.assertEqual([m["value"] for m in empty["metrics"]], ["—"] * 4)
        self.assertEqual(empty["blockText"], "")

    def test_cards_and_rank_views_inherit_image_map(self):
        root = make_root(with_nav=True)
        (root / "data" / "nav-images.json").write_text(json.dumps({
            "schema": "nav-images/v1", "source": "list-api.path",
            "items": [{"navId": "api-1", "image": "https://img.test/a.jpg"}],
            "missing": ["api-2"],
        }, ensure_ascii=False), encoding="utf-8")
        report = {}
        build_site._write_generated(root, report)
        doc = json.loads((root / "data" / "nav-cards-runtime.json").read_text(encoding="utf-8"))
        first = next(c for c in doc["items"] if c["navId"] == "api-1")
        second = next(c for c in doc["items"] if c["navId"] == "api-2")
        self.assertEqual(first["image"], "https://img.test/a.jpg")
        self.assertNotIn("image", second)  # 无图降级纯文本，不写空字段
        views = build_site._rank_views(root)
        self.assertEqual(views["imageCount"], 1)
        self.assertTrue(any(c["navId"] == "api-1" and
                            c.get("image") == "https://img.test/a.jpg"
                            for c in views["lowPrice"]))

    def test_spec_facts_only_read_existing_tags(self):
        self.assertEqual(build_site._spec_facts(
            ["30G定向", "192G通用", "29元/月", "200G"]), [
            {"label": "通用", "value": "192G"},
            {"label": "定向", "value": "30G"},
        ])
        self.assertEqual(build_site._spec_facts(["约100G通用", "通用流量", "0G定向"]), [])

    def test_detail_flow_facts_reads_only_positive_numbers(self):
        body = "通用流量：155\n定向流量：30\n说明：通用约100G，定向流量：0\n"
        self.assertEqual(build_site._detail_flow_facts(body), [
            {"label": "通用", "value": "155G"},
            {"label": "定向", "value": "30G"},
        ])
        self.assertEqual(build_site._detail_flow_facts("定向流量：0\n通用流量：约30"), [])

    def test_region_pages_are_layout_driven_and_skip_empty(self):
        root = make_root(with_nav=True)
        report = {}
        build_site._write_generated(root, report)
        view = {"provinces": [
            {"slug": "beijing", "name": "北京市", "short": "北京",
             "available": [{"navId": "api-1", "title": "套餐一", "summary": "29元100G",
                            "url": "", "tags": [], "hasPage": True}],
             "blocked": [], "partial": [], "availableCount": 1, "blockedCount": 0},
            {"slug": "empty", "name": "空省", "short": "空",
             "available": [], "blocked": [], "partial": [], "availableCount": 0, "blockedCount": 0},
        ], "summary": {"disclaimer": "以官方实时审核为准。"}}
        build_site._write_region_pages(root, root / "content" / "generated", report, view=view)
        self.assertEqual(report["generatedRegionPages"], 1)
        page = (root / "content" / "generated" / "regions" / "beijing.md").read_text(encoding="utf-8")
        self.assertIn('layout: "region"', page)
        self.assertIn('/regions/beijing/', page)
        self.assertIn('regionAvailable:', page)
        self.assertFalse((root / "content" / "generated" / "regions" / "empty.md").exists())
        index = (REPO / "layouts" / "index.html").read_text(encoding="utf-8")
        self.assertIn('"regions-runtime"', index)
        self.assertIn('region-tile', index)
        self.assertIn('add .availableCount .cityLimitedCount', index)  # 入口计入市级可办

    def test_region_page_three_zones_and_city_scope(self):
        root = make_root(with_nav=True)
        report = {}
        build_site._write_generated(root, report)
        view = {"provinces": [
            {"slug": "sichuan", "name": "四川省", "short": "四川",
             "available": [{"navId": "api-1", "title": "全省卡", "hasPage": True}],
             "cityLimited": [{"navId": "api-2", "title": "成都卡", "hasPage": True,
                              "scopeKind": "cityAllow", "scopeText": "仅成都可办"}],
             "blocked": [{"navId": "api-3", "title": "不办卡"}],
             "partial": ["api-2"],
             "availableCount": 1, "cityLimitedCount": 1, "blockedCount": 1,
             "provinceCount": 1},
        ], "summary": {"disclaimer": "以官方实时审核为准。"}}
        build_site._write_region_pages(root, root / "content" / "generated", report, view=view)
        page = (root / "content" / "generated" / "regions" / "sichuan.md").read_text(encoding="utf-8")
        self.assertIn('regionAvailable:', page)
        self.assertIn('regionCityLimited:', page)
        self.assertIn('cityLimitedCount: "1"', page)
        self.assertIn('"scopeText": "仅成都可办"', page)
        self.assertIn('regionAvailable: ["api-1"]', page)
        self.assertNotIn('keyFacts', page)  # front matter 不再内嵌全量卡
        tpl = (REPO / "layouts" / "region.html").read_text(encoding="utf-8")
        self.assertIn('index .Site.Data "nav-cards-runtime"', tpl)
        self.assertIn('$cardIndex.Get $navId', tpl)
        for needle in ('全省可办理', '仅部分城市可办', '明确不办',
                       'regionCityLimited', '$card.scopeText', '"badgeKind" "city"',
                       '"badgeKind" "blocked"', 'region-disclaimer'):
            self.assertIn(needle, tpl)
        shared = (REPO / "layouts" / "partials" / "simcard.html").read_text(encoding="utf-8")
        self.assertIn('region-badge--', shared)
        cfg = (REPO / "hugo.toml").read_text(encoding="utf-8")
        self.assertIn('regionCityNote', cfg)

    def test_region_material_uses_available_only(self):
        root = make_root(with_nav=True)
        view = {"provinces": [
            {"slug": "sichuan", "name": "四川省", "short": "四川",
             "available": ["api-1", {"navId": "api-2"}],
             "cityLimited": [{"navId": "api-3", "scopeText": "仅成都可办"}],
             "blocked": ["api-4"],
             "availableCount": 2, "cityLimitedCount": 1, "blockedCount": 1},
        ], "summary": {"disclaimer": "以官方实时审核为准。"}}
        captured = {}

        def fake_scene(_root, nav_ids, **kwargs):
            captured["ids"] = list(nav_ids)
            captured["title"] = kwargs.get("title")
            return {"copyText": "测试素材"}

        with patch.object(build_site._vertical_flowcard, "build_scene_for_nav_ids", fake_scene):
            report = {}
            build_site._write_region_pages(
                root, root / "content" / "generated", report, view=view)
        self.assertEqual(captured["ids"], ["api-1", "api-2"])  # 仅全省可办
        self.assertIn("四川", captured["title"])
        self.assertEqual(report["regionMaterialCount"], 1)
        page = (root / "content" / "generated" / "regions" / "sichuan.md").read_text(encoding="utf-8")
        self.assertIn("materialCopy:", page)
        self.assertIn("测试素材", page)

    def test_material_copy_sits_at_content_bottom(self):
        nav = (REPO / "layouts" / "nav.html").read_text(encoding="utf-8")
        rank = (REPO / "layouts" / "rank.html").read_text(encoding="utf-8")
        region = (REPO / "layouts" / "region.html").read_text(encoding="utf-8")
        self.assertLess(nav.index('<div class="exit">'), nav.index('class="material-copy"'))
        self.assertLess(nav.index('class="material-copy"'), nav.index('<aside class="toc"'))
        self.assertLess(rank.index('class="nav-grid"'), rank.index('class="material-copy"'))
        self.assertLess(region.index('region-disclaimer'), region.index('class="material-copy"'))

    def test_region_secondary_zones_use_compact_rows(self):
        tpl = (REPO / "layouts" / "region.html").read_text(encoding="utf-8")
        row = (REPO / "layouts" / "partials" / "nav-row.html").read_text(encoding="utf-8")
        css = (REPO / "static" / "css" / "site.css").read_text(encoding="utf-8")
        # 仅部分城市 / 明确不办改为紧凑行；全省可办仍用完整卡
        self.assertEqual(tpl.count('partial "nav-row.html"'), 2)
        self.assertEqual(tpl.count('class="nav-row-list"'), 2)
        self.assertIn('partial "simcard.html"', tpl)
        self.assertIn('"badgeText" $entry.scopeText "badgeKind" "city"', tpl)
        self.assertIn('"badgeText" "本地区不办" "badgeKind" "blocked"', tpl)
        # 紧凑行只留可索引标题、关键参数、状态与一个出口
        for token in ("nav-row__link", "nav-row__title", "region-badge",
                      "sponsored nofollow noopener"):
            self.assertIn(token, row)
        for token in ("flip-card", "<img", "官方办理", "查看详情", "sim-card__actions"):
            self.assertNotIn(token, row)
        # 样式与移动端断点
        self.assertIn(".nav-row-list {", css)
        self.assertIn(".nav-row__link {", css)
        self.assertIn(".nav-row-list { grid-template-columns: 1fr; }", css)

    def test_region_picker_removed_and_static_region_block_kept(self):
        base = (REPO / "layouts" / "baseof.html").read_text(encoding="utf-8")
        self.assertNotIn('id="region-entry"', base)
        self.assertNotIn('partial "region-picker.html"', base)
        self.assertFalse((REPO / "layouts" / "partials" / "region-picker.html").exists())
        self.assertFalse((REPO / "scripts" / "build_search.py").exists())
        self.assertFalse((REPO / "static" / "search" / "index.json").exists())
        index = (REPO / "layouts" / "index.html").read_text(encoding="utf-8")
        self.assertIn('"showRegions"', index)
        self.assertIn('region-tile', index)
        self.assertIn('"/regions/%s/"', index)
        cfg = (REPO / "hugo.toml").read_text(encoding="utf-8")
        self.assertIn('showRegions = true', cfg)

    def test_sitemap_excludes_generated_directory(self):
        sitemap = (REPO / "layouts" / "sitemap.xml").read_text(encoding="utf-8")
        self.assertIn('eq .RelPermalink "/generated/"', sitemap)
        self.assertIn("<lastmod>", sitemap)
        self.assertNotIn("range .Site.RegularPages", sitemap)


class SeoOptimizationTests(unittest.TestCase):
    """批次 AH SEO 优化：独立描述、sitemap 时间/去重、og:image、robots、JSON-LD。"""

    def test_head_exposes_og_image_and_status_noindex(self):
        head = (REPO / "layouts" / "partials" / "head.html").read_text(encoding="utf-8")
        self.assertIn('property="og:image"', head)
        self.assertIn('name="twitter:image"', head)
        self.assertIn('.Params.image', head)
        self.assertIn('noindex,follow', head)
        self.assertIn('eq .RelPermalink "/status/"', head)

    def test_sitemap_uses_seo_modified_and_dedup(self):
        sitemap = (REPO / "layouts" / "sitemap.xml").read_text(encoding="utf-8")
        self.assertIn('.Params.seoModified', sitemap)
        self.assertNotIn('.Lastmod.Format', sitemap)
        self.assertIn('isset $seen .RelPermalink', sitemap)
        self.assertIn('hasPrefix .RelPermalink "/status/"', sitemap)
        self.assertIn('<lastmod>', sitemap)

    def test_robots_template_declares_sitemap(self):
        robots = (REPO / "layouts" / "robots.txt").read_text(encoding="utf-8")
        self.assertIn('User-agent: *', robots)
        self.assertIn('Sitemap: {{ .Site.BaseURL }}sitemap.xml', robots)
        self.assertIn('Disallow: /generated/', robots)

    def test_seo_helpers_only_use_real_dates(self):
        self.assertEqual(build_site._seo_date("2026-12-04T10:00:00Z"), "2026-12-04")
        self.assertEqual(build_site._seo_date("", "bad-date", None), "")
        # 真实仓 nav-details 无日期字段 → 如实返回空，不伪造构建日。
        self.assertEqual(build_site._detail_dates(REPO), {})
        # 临时样本验证有真实字段时才提取。
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            (root / "data" / "nav-details.json").write_text(json.dumps({
                "pages": [{"navId": "n1", "checkedAt": "2026-12-01T10:00:00Z"},
                          {"navId": "n2", "verifiedAt": "2026-12-03"},
                          {"navId": "n3"}]}, ensure_ascii=False), encoding="utf-8")
            dates = build_site._detail_dates(root)
            self.assertEqual(dates, {"n1": "2026-12-01", "n2": "2026-12-03"})

    def test_article_jsonld_and_breadcrumb_from_real_fields(self):
        article = {"id": "article-x", "title": "测试文章", "cardDesc": "要点"}
        ld = build_site._article_jsonld(article, "https://example.com/", "2026-12-04")
        self.assertEqual(ld["@type"], "Article")
        self.assertEqual(ld["headline"], "测试文章")
        self.assertEqual(ld["datePublished"], "2026-12-04")
        self.assertEqual(ld["dateModified"], "2026-12-04")
        self.assertEqual(ld["description"], "要点")
        self.assertEqual(ld["mainEntityOfPage"], "https://example.com/articles/article-x/")
        self.assertEqual(build_site._article_jsonld({}, "https://example.com/", ""), None)
        crumb = build_site._breadcrumb_jsonld(
            [("首页", "/"), ("全部文章", "/articles/")], "https://example.com/")
        self.assertEqual(crumb["@type"], "BreadcrumbList")
        self.assertEqual([x["position"] for x in crumb["itemListElement"]], [1, 2])

    def test_graph_jsonld_merges_multiple_objects(self):
        one = build_site._graph_jsonld({"@type": "Article"})
        self.assertEqual(one["@type"], "Article")
        self.assertEqual(one["@context"], "https://schema.org")
        many = build_site._graph_jsonld({"@type": "Article"}, {"@type": "BreadcrumbList"})
        self.assertEqual(len(many["@graph"]), 2)
        self.assertIsNone(build_site._graph_jsonld(None))

    def test_write_generated_injects_description_and_article_jsonld(self):
        root = make_root(with_nav=True)
        report = {}
        build_site._write_generated(root, report)
        doc = json.loads((root / "data" / "jsonld-runtime.json").read_text(encoding="utf-8"))
        # 首页仍为 ItemList（不破坏原契约）；文章页新增 Article+Breadcrumb @graph。
        self.assertEqual(doc["pages"]["/"]["@type"], "ItemList")
        article_pages = [k for k in doc["pages"] if k.startswith("/articles/article")]
        self.assertTrue(article_pages, "应至少有一篇详情页 JSON-LD")
        ld = doc["pages"][article_pages[0]]
        self.assertIn("@graph", ld)
        types = [x["@type"] for x in ld["@graph"]]
        self.assertIn("Article", types)
        self.assertIn("BreadcrumbList", types)
        # 文章 front matter 含独立 description。
        article_mds = [p for p in (root / "content" / "generated" / "articles").glob("*.md")
                       if not p.name.startswith("_")]
        self.assertTrue(article_mds)
        self.assertIn('description: "卡片描述"', article_mds[0].read_text(encoding="utf-8"))


class ArticleEntryLinkTests(unittest.TestCase):
    """AJ2：文章页必须渲染「本文核对过的入口」内链（此前模板漏接，数据白生成）。"""

    def test_single_template_renders_nav_links(self):
        tpl = (REPO / "layouts" / "single.html").read_text(encoding="utf-8")
        self.assertIn(".Params.navLinks", tpl, "single.html 必须消费 navLinks")
        self.assertIn("本文核对过的入口", tpl)
        self.assertIn("showArticleNavLinks", tpl, "区块需可配置关闭")

    def test_nav_links_only_point_to_detail_pages_with_body(self):
        links = build_site._article_nav_links(REPO, {"navIds": ["api-5260", "api-4494", "不存在的id"]})
        details = json.loads((REPO / "data" / "nav-details.json").read_text(encoding="utf-8"))["pages"]
        with_body = {str(p["navId"]) for p in details if str(p.get("body") or "").strip()}
        self.assertTrue(links, "真实仓应至少解析出一个入口")
        for link in links:
            self.assertEqual(link["url"], f"/nav/{link['id']}/")
            self.assertIn(link["id"], with_body, "只允许指向有正文的详情页")
            self.assertTrue(link["title"])

    def test_article_without_nav_ids_yields_no_links(self):
        self.assertEqual(build_site._article_nav_links(REPO, {"navIds": []}), [])
        self.assertEqual(build_site._article_nav_links(REPO, {}), [])


class StaleRegionOutputTests(unittest.TestCase):
    """AJ1：配置移除地区后，输出目录旧页面必须清理（Hugo 不清输出目录）。"""

    def _root(self, tmp: str, provinces: list[dict]) -> Path:
        root = Path(tmp)
        (root / "config").mkdir(parents=True, exist_ok=True)
        (root / "config" / "regions.json").write_text(
            json.dumps({"provinces": provinces}), encoding="utf-8")
        return root

    def test_prune_removes_regions_not_in_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp, [{"code": "110000", "name": "北京市", "short": "北京", "slug": "beijing"}])
            out = root / "public"
            for slug in ("beijing", "taiwan", "xianggang", "aomen"):
                (out / "regions" / slug).mkdir(parents=True)
                (out / "regions" / slug / "index.html").write_text("x", encoding="utf-8")
            report: dict = {}
            build_site._prune_stale_region_outputs(root, out, report)
            self.assertTrue((out / "regions" / "beijing" / "index.html").is_file())
            for slug in ("taiwan", "xianggang", "aomen"):
                self.assertFalse((out / "regions" / slug).exists(), f"{slug} 残留会造成线上死链")
            self.assertEqual(report["prunedRegionOutputs"], ["aomen", "taiwan", "xianggang"])

    def test_prune_noop_when_output_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp, [])
            report: dict = {}
            build_site._prune_stale_region_outputs(root, root / "public", report)
            self.assertNotIn("prunedRegionOutputs", report)


class FaqPageTests(unittest.TestCase):
    def _root(self, tmp, faq_doc):
        root = Path(tmp)
        (root / "data").mkdir(parents=True, exist_ok=True)
        (root / "content").mkdir(parents=True, exist_ok=True)
        if faq_doc is not None:
            (root / "data" / "faqs.json").write_text(
                json.dumps(faq_doc, ensure_ascii=False), encoding="utf-8")
        return root

    def test_no_data_skips_faq_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp, None)
            report: dict = {}
            ld: dict = {}
            build_site._faq_page(root, root / "content" / "generated", report, ld)
            self.assertFalse(report["generatedFaqPage"])
            self.assertFalse((root / "data" / "faq-runtime.json").exists())
            self.assertNotIn("/faq/", ld)

    def test_generates_runtime_page_and_jsonld(self):
        faq_doc = {"schema": "faqs/v1", "segments": [
            {"id": "official", "label": "官方", "source": "haoka87", "sourceUrl": "https://x.example",
             "groups": [{"id": "type-1", "label": "通用办理", "items": [
                 {"id": "a", "question": "问一？", "answer": "答一"},
                 {"id": "b", "question": "", "answer": "空问应过滤"},
             ]}]},
            {"id": "manual", "label": "通用办理", "source": "lm3", "sourceUrl": "",
             "groups": [{"id": "manual-1", "label": "领卡前", "items": [
                 {"id": "c", "question": "问二？", "answer": "答二"},
             ]}]},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp, faq_doc)
            report: dict = {}
            ld: dict = {}
            build_site._faq_page(root, root / "content" / "generated", report, ld)
            self.assertTrue(report["generatedFaqPage"])
            self.assertEqual(report["faqCount"], 2)
            runtime = json.loads((root / "data" / "faq-runtime.json").read_text(encoding="utf-8"))
            self.assertEqual(runtime["total"], 2)
            self.assertEqual(len(runtime["segments"]), 2)
            items = runtime["segments"][0]["groups"][0]["items"]
            self.assertEqual(len(items), 1)  # 空问题被过滤
            page = (root / "content" / "generated" / "faq" / "_index.md").read_text(encoding="utf-8")
            self.assertIn("layout: \"faq\"", page)
            self.assertIn("url: \"/faq/\"", page)
            self.assertIn("faqCount: \"2\"", page)
            self.assertEqual(ld["/faq/"]["@type"], "FAQPage")
            self.assertEqual(len(ld["/faq/"]["mainEntity"]), 2)
            self.assertEqual(ld["/faq/"]["mainEntity"][0]["acceptedAnswer"]["text"], "答一")

    def test_empty_segments_do_not_create_empty_shell(self):
        faq_doc = {"schema": "faqs/v1", "segments": [
            {"id": "official", "label": "官方", "groups": [{"id": "g", "label": "组", "items": []}]},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp, faq_doc)
            report: dict = {}
            ld: dict = {}
            build_site._faq_page(root, root / "content" / "generated", report, ld)
            self.assertFalse(report["generatedFaqPage"])
            self.assertFalse((root / "content" / "generated" / "faq").exists())

    def test_template_has_no_source_or_original_link(self):
        repo = Path(__file__).resolve().parents[3]
        tpl = (repo / "layouts" / "faq.html").read_text(encoding="utf-8")
        self.assertNotIn("{{ with $seg.source }}", tpl)
        self.assertNotIn("来源：", tpl)
        self.assertNotIn("查看原文", tpl)
        self.assertIn("faq-hero", tpl)
        self.assertIn("faq-item__num", tpl)
        self.assertIn("faq-item__icon", tpl)

    def test_faq_styles_cover_new_states(self):
        repo = Path(__file__).resolve().parents[3]
        css = (repo / "static" / "css" / "site.css").read_text(encoding="utf-8")
        self.assertIn(".faq-hero", css)
        self.assertIn(".faq-item__num", css)
        self.assertIn(".faq-item__icon::before", css)
        self.assertIn(".faq-item[open]", css)
        self.assertNotIn(".faq-item__q::before", css)


if __name__ == "__main__":
    unittest.main()
