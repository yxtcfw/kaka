#!/usr/bin/env python3
"""Hugo 构建入口（N2）：Python 从 data/*.json 生成临时内容页，Hugo 只读渲染。

纪律：
- Hugo 不生成、不回写 data；数据缺失时跳过，不伪造页面。
- 生成页只写 `content/generated/`（gitignore），构建结束保留供检查，不触碰人工内容。
- 未安装 Hugo 或 hugo.toml 缺失时返回 skipped；Hugo 退出码非 0 时 ok=false，不假装成功。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree.store import load_json  # noqa: E402
import vertical  # noqa: E402
import vertical.flowcard as _vertical_flowcard  # noqa: E402 兼容层：见文末 re-export

# 品类产出通过 vertical 装配；未注册时只产文章页（安全降级，不生成空壳 nav/地区页）。

STAGE = "build-site"
GENERATED_REL = "content/generated"


def _yaml_string(value: Any) -> str:
    """用 JSON 做 YAML 标量/流集合，避免中文/引号破坏 front matter。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return json.dumps(str(value or ""), ensure_ascii=False)


def _as_id_list(value: Any) -> list[str]:
    """把 questionId 归一为字符串数组：新数据为列表，旧单值字符串兼容读入。"""
    if isinstance(value, str):
        value = [value]
    return [str(x) for x in (value or []) if str(x).strip()]


def _question_labels(root: Path, question_ids: list[str]) -> list[dict]:
    """问题类 id → prefLabel 映射，供前端显示；找不到时回退为 id。"""
    tree = load_json(root / "data" / "tree.json", {}) or {}
    by_id: dict[str, str] = {}
    for concept in tree.get("concepts") or []:
        if isinstance(concept, dict) and concept.get("id"):
            by_id[str(concept["id"])] = str(concept.get("prefLabel") or concept["id"])
    return [{"id": qid, "label": by_id.get(qid, qid)} for qid in question_ids]


def _has_headings(body: str) -> bool:
    """检测正文是否含 Markdown 二级/三级小标题，决定是否渲染 TOC。"""
    for line in str(body or "").splitlines():
        stripped = line.lstrip()
        if stripped.startswith("## ") or stripped.startswith("### "):
            return True
    return False


def _front_matter(params: dict) -> str:
    lines = ["---"]
    for key, value in params.items():
        lines.append(f"{key}: {_yaml_string(value)}")
    lines.append("---")
    return "\n".join(lines)


def _article_nav_links(root: Path, article: dict) -> list[dict]:
    """文章关联的 nav 只指向有详情页的 /nav/<navId>/，外部出站留在 nav 详情页。"""
    navlinks = ((load_json(root / "data" / "navlinks.json", {}) or {}).get("items") or [])
    details = ((load_json(root / "data" / "nav-details.json", {}) or {}).get("pages") or [])
    by_id: dict[str, dict] = {}
    for nav in navlinks:
        if isinstance(nav, dict) and nav.get("navId"):
            by_id[str(nav["navId"])] = nav
    with_detail: dict[str, str] = {}
    for page in details:
        if not isinstance(page, dict) or not page.get("navId"):
            continue
        if not str(page.get("body") or "").strip():
            continue
        nav_id = str(page["navId"])
        with_detail[nav_id] = str(page.get("title") or "")

    links: list[dict] = []
    seen: set[str] = set()
    for raw in (article.get("navIds") or []):
        nav_id = str(raw or "")
        if not nav_id or nav_id in seen or nav_id not in with_detail:
            continue
        seen.add(nav_id)
        nav = by_id.get(nav_id) or {}
        links.append({
            "id": nav_id,
            "title": str(nav.get("summary") or nav.get("title") or with_detail[nav_id] or nav_id),
            "url": f"/nav/{nav_id}/",
        })
    return links


def _faq_page(root: Path, target: Path, report: dict,
              jsonld_pages: dict[str, dict]) -> None:
    """FAQ 页：读 data/faqs.json（A 类，人工/采集写入），零数据时跳过不造空壳。

    51 条长答案不塞 front matter，另写 data/faq-runtime.json 供 Hugo 只读渲染；
    同时注入 FAQPage JSON-LD（仅依据真实条目）。
    """
    doc = load_json(root / "data" / "faqs.json", {}) or {}
    segments = [s for s in (doc.get("segments") or []) if isinstance(s, dict)]
    # 只保留有内容的段/组，按 A 类原顺序；total 以清洗后实际渲染条目为准
    cleaned = []
    for seg in segments:
        groups = [{"id": str(g.get("id") or ""), "label": str(g.get("label") or ""),
                   "items": [{"id": str(i.get("id") or ""),
                              "question": str(i.get("question") or ""),
                              "answer": str(i.get("answer") or "")}
                             for i in (g.get("items") or []) if isinstance(i, dict)
                             and i.get("question") and i.get("answer")]}
                  for g in (seg.get("groups") or []) if isinstance(g, dict)]
        groups = [g for g in groups if g["items"]]
        if groups:
            cleaned.append({"id": str(seg.get("id") or ""),
                            "label": str(seg.get("label") or ""),
                            "source": str(seg.get("source") or ""),
                            "sourceUrl": str(seg.get("sourceUrl") or ""),
                            "groups": groups})
    total = sum(len(g["items"]) for s in cleaned for g in s["groups"])
    if not total:
        report["generatedFaqPage"] = False
        return
    runtime = {"schema": "faq-runtime/v1", "segments": cleaned, "total": total}
    rt_path = root / "data" / "faq-runtime.json"
    rt_path.write_text(json.dumps(runtime, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report["faqRuntimeFile"] = str(rt_path.relative_to(root))

    faq_dir = target / "faq"
    faq_dir.mkdir(parents=True, exist_ok=True)
    (faq_dir / "_index.md").write_text(
        _front_matter({"title": "常见问题", "layout": "faq", "url": "/faq/",
                       "description": "整理各平台官方常见问题与通用办理问答，按主题分组。",
                       "faqCount": total}) + "\n", encoding="utf-8")
    # FAQPage JSON-LD：mainEntity 只列真实问答（question/answer 均非空）
    entities = []
    for seg in cleaned:
        for grp in seg["groups"]:
            for item in grp["items"]:
                entities.append({"@type": "Question", "name": item["question"],
                                 "acceptedAnswer": {"@type": "Answer", "text": item["answer"]}})
    if entities:
        jsonld_pages["/faq/"] = {"@context": "https://schema.org", "@type": "FAQPage",
                                 "mainEntity": entities}
    report["generatedFaqPage"] = True
    report["faqCount"] = total


def _write_generated(root: Path, report: dict, *, with_categories: bool = False,
                     vertical_obj: Any = None) -> None:
    target = root / GENERATED_REL
    if target.exists():
        shutil.rmtree(target)
    (target / "articles").mkdir(parents=True, exist_ok=True)

    articles = ((load_json(root / "data" / "articles.json", {}) or {}).get("articles") or [])
    list_rows: list[dict] = []
    jsonld_pages: dict[str, dict] = {}
    for article in articles:
        if not isinstance(article, dict) or not article.get("id"):
            continue
        article_id = str(article["id"])
        question_ids = _as_id_list(article.get("questionId"))
        body = str(article.get("body") or "")
        display_date = str(article.get("generatedAt") or "")[:10]
        labels = _question_labels(root, question_ids)
        nav_links = _article_nav_links(root, article)
        article_title = str(article.get("title") or article_id)
        card_desc = str(article.get("cardDesc") or "")
        # SEO：每页独立 description（cardDesc 真值，无则 questionLabels 摘要，均不造数字）。
        seo_desc = _seo_description(card_desc, "；".join(x["label"] for x in labels[:2]))
        params = {
            "title": article_title,
            "layout": "single",
            "articleId": article_id,
            "url": f"/articles/{article_id}/",
            "description": seo_desc,
            "questionId": question_ids,
            "questionLabels": labels,
            "cardDesc": card_desc,
            "navLinks": nav_links,
            "origin": str(article.get("origin") or ""),
            # 用非保留键 updatedOn，避免 Hugo 把 date 当保留字段解析成完整时间戳。
            "updatedOn": display_date,
            "hasHeadings": _has_headings(body),
        }
        if display_date:
            # sitemap 的 lastmod 用此非保留字段，避免 date 保留字段破坏排序。
            params["seoModified"] = display_date
        article_ld = _article_jsonld(article, _site_base_url(root), display_date)
        breadcrumb = _breadcrumb_jsonld(
            [("首页", "/"), ("全部文章", "/articles/"), (article_title, f"/articles/{article_id}/")],
            _site_base_url(root))
        combined = _graph_jsonld(article_ld, breadcrumb)
        if combined and jsonld_pages is not None:
            jsonld_pages[f"/articles/{article_id}/"] = combined
        page = target / "articles" / f"{article_id}.md"
        page.write_text(_front_matter(params) + "\n" + body + "\n", encoding="utf-8")
        # 列表派生行（B 类）：日期截断/标签/入口数全部构建期算好，列表页只读。
        list_rows.append({
            "id": article_id,
            "title": str(article.get("title") or article_id),
            "cardDesc": str(article.get("cardDesc") or ""),
            "displayDate": display_date,
            "questionLabels": labels,
            "navCount": len(nav_links),
        })
    report["generatedArticles"] = len([a for a in articles if isinstance(a, dict) and a.get("id")])

    # B 类派生列表数据：列表页读它，避免在 A 类 articles.json 里塞展示字段。
    list_path = root / "data" / "article-list-runtime.json"
    list_path.write_text(json.dumps({"schema": "article-list-runtime/v1", "items": list_rows},
                                    ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report["articleListRuntimeFile"] = str(list_path.relative_to(root))
    report["articleListRows"] = len(list_rows)

    # 文章列表页：Hugo 用 .Site.RegularPages（section=articles）渲染，倒序取用。
    arts_dir = target / "articles"
    (arts_dir / "_index.md").write_text(
        _front_matter({"title": "全部文章", "layout": "bloglist", "url": "/articles/",
                       "description": _site_param(
                           root, "articleListDescription",
                           "按问题类整理的文章，结论只依据已核对的来源。")}) + "\n",
        encoding="utf-8",
    )
    report["generatedArticleList"] = True

    # 首页由人工 content/_index.md 提供；不再生成 generated/_index.md（其 url="/" 会与首页争抢路由，
    # 使 Hugo 按 section 回退 list.html，统计块失效）。统计与 JSON-LD 只写 data/，Hugo 只读。
    stale_home = target / "_index.md"
    if stale_home.exists():
        stale_home.unlink()

    # 站内搜索已移除：不生成搜索页，也不需要静态索引（零客户端 JS）。
    # 分类页：默认不生成。分类由用户创建（data/categories.json），内容树不自动产分类。
    # 仅当显式 --with-categories 且用户已创建至少一个分类时才建页，避免空壳页。
    categories_doc = load_json(root / "data" / "categories.json", {}) or {}
    user_categories = [c for c in (categories_doc.get("items") or [])
                       if isinstance(c, dict) and (c.get("id") or c.get("label"))]
    if with_categories and user_categories:
        cat_dir = target / "categories"
        cat_dir.mkdir(parents=True, exist_ok=True)
        (cat_dir / "_index.md").write_text(
            _front_matter({"title": "分类", "layout": "list", "url": "/categories/"}) + "\n",
            encoding="utf-8",
        )
        report["generatedCategories"] = True
    else:
        report["generatedCategories"] = False

    # 品类产出：nav 卡片/详情页、榜单/专题、地区页、ledger 统计。
    # 未显式传入时按 root 的 config/vertical.json 装配；未注册则安全降级只产文章页。
    if vertical_obj is None:
        name = vertical.default_vertical(root)
        vertical_obj = vertical.get_vertical(name, root) if name else None
    if vertical_obj is not None:
        vertical_obj.render(root, target, report,
                            jsonld_pages=jsonld_pages, front_matter_fn=_front_matter)
        report["vertical"] = getattr(vertical_obj, "name", "")
    else:
        report["vertical"] = ""

    # 首页 ItemList JSON-LD：与首页实际可见的精选卡片对齐，避免全量 nav 过度标注。
    home_doc = load_json(root / "data" / "home-runtime.json", {}) or {}
    featured: list[dict] = []
    for group in (home_doc.get("groups") or []):
        if isinstance(group, dict):
            featured.extend([x for x in (group.get("featured") or []) if isinstance(x, dict)])
    home_ld = _item_list_jsonld(featured, _site_base_url(root))
    if home_ld is None:
        home_ld = _item_list_jsonld(
            ((load_json(root / "data" / "navlinks.json", {}) or {}).get("items") or []),
            _site_base_url(root))
    if home_ld:
        jsonld_pages["/"] = home_ld

    # FAQ 页：站点级页面（非 vertical），数据来自 data/faqs.json；无数据时自动跳过。
    _faq_page(root, target, report, jsonld_pages)

    jsonld_path = root / "data" / "jsonld-runtime.json"
    jsonld_path.write_text(json.dumps({"schema": "jsonld-runtime/v1", "pages": jsonld_pages},
                                      ensure_ascii=False), encoding="utf-8")
    report["jsonldRuntimeFile"] = str(jsonld_path.relative_to(root))
    report["jsonldPageCount"] = len(jsonld_pages)

    status = load_json(root / "data" / "status.json", None)
    if isinstance(status, dict):
        status_dir = target / "status"
        status_dir.mkdir(parents=True, exist_ok=True)
        (status_dir / "_index.md").write_text(
            _front_matter({"title": "运行状态", "layout": "status", "url": "/status/",
                           "description": "产线运行状态与阶段记录（内部运维页）。"}) + "\n",
            encoding="utf-8",
        )
        report["generatedStatus"] = True
    else:
        report["generatedStatus"] = False


def _item_list_jsonld(navs: list[dict], base_url: str) -> dict | None:
    """从真实 nav 列表构造 ItemList JSON-LD；空列表返回 None。"""
    entries = []
    for nav in (navs or []):
        if not isinstance(nav, dict) or not nav.get("navId"):
            continue
        if nav.get("hasPage") is False:
            continue
        entries.append({
            "@type": "ListItem",
            "position": len(entries) + 1,
            "name": str(nav.get("title") or nav["navId"]),
            "url": f"{base_url.rstrip('/')}/nav/{nav['navId']}/",
        })
    if not entries:
        return None
    return {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "numberOfItems": len(entries),
        "itemListElement": entries,
    }


def _site_base_url(root: Path) -> str:
    """从 hugo.toml 读取 baseURL；缺失返回空串（不伪造 URL）。"""
    try:
        text = (root / "hugo.toml").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r'^\s*baseURL\s*=\s*"([^"]+)"', text, re.M)
    return str(m.group(1)) if m else ""


def _site_param(root: Path, key: str, default: str = "") -> str:
    """从 hugo.toml 的 [params] 段读取单个字符串参数；缺失返回 default。

    骨架不预置任何主题文案：实例仓在 hugo.toml 里按主题覆盖，模板/构建只读配置。
    """
    try:
        text = (root / "hugo.toml").read_text(encoding="utf-8")
    except OSError:
        return default
    in_params = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_params = stripped in ("[params]", "[params.modules]")
            continue
        if not in_params:
            continue
        m = re.match(r'^\s*' + re.escape(key) + r'\s*=\s*"([^"]*)"', line)
        if m:
            return str(m.group(1))
    return default


def _seo_date(*values: Any) -> str:
    """从真实字段取首个 YYYY-MM-DD；无真实日期返回空串（不填构建日、不造时间）。"""
    for value in values:
        text = str(value or "")[:10]
        if re.match(r"^\d{4}-\d{2}-\d{2}$", text):
            return text
    return ""


def _detail_dates(root: Path) -> dict[str, str]:
    """navId → 详情最后核对日期（只取 checkedAt/verifiedAt 真实字段）。"""
    details = ((load_json(root / "data" / "nav-details.json", {}) or {}).get("pages") or [])
    out: dict[str, str] = {}
    for page in details:
        if not isinstance(page, dict) or not page.get("navId"):
            continue
        date = _seo_date(page.get("checkedAt"), page.get("verifiedAt"))
        if date:
            out[str(page["navId"])] = date
    return out


def _seo_description(primary: Any, fallback: Any = "") -> str:
    """SEO 描述只取真实字段：主字段为空才退到次字段，都不为空串（由 head 回退站点描述）。"""
    return str(primary or "").strip() or str(fallback or "").strip()


def _breadcrumb_jsonld(items: list[tuple[str, str]], base_url: str) -> dict:
    """面包屑结构化数据：name/url 都由真实页面路径生成，零网络零推断。"""
    return {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": idx, "name": name,
             "item": f"{base_url.rstrip('/')}{path}"}
            for idx, (name, path) in enumerate(items, start=1)
        ],
    }


def _article_jsonld(article: dict, base_url: str, display_date: str) -> dict | None:
    """文章页 Article JSON-LD；只取真实标题/日期/摘要，缺字段如实省略。"""
    article_id = str(article.get("id") or "")
    headline = str(article.get("title") or "")
    if not article_id or not headline:
        return None
    url = f"{base_url.rstrip('/')}/articles/{article_id}/"
    ld: dict[str, object] = {
        "@type": "Article",
        "headline": headline,
        "mainEntityOfPage": url,
        "inLanguage": "zh-CN",
    }
    if display_date:
        ld["datePublished"] = display_date
        ld["dateModified"] = display_date
    desc = _seo_description(article.get("cardDesc"))
    if desc:
        ld["description"] = desc
    return ld


def _graph_jsonld(*objects: dict | None) -> dict | None:
    """同页多个结构化对象合并为 @graph；只有一个对象时原样返回。"""
    items = [obj for obj in objects if isinstance(obj, dict) and obj]
    if not items:
        return None
    if len(items) == 1:
        return items[0] if "@context" in items[0] else {
            "@context": "https://schema.org", **items[0]}
    return {"@context": "https://schema.org", "@graph": items}


def _tail(text: str, limit: int = 600) -> str:
    return str(text or "")[-limit:]


def run_build(
    root: Any,
    *,
    runner: Callable | None = None,
    hugo_bin: str | None = None,
    dry_run: bool = False,
    out_dir: str = "public",
    with_categories: bool = False,
) -> dict:
    """返回统一报告。runner 注入用于单测，签名 runner(cmd, cwd) -> proc。"""
    base = Path(root).resolve()
    report: dict[str, Any] = {
        "stage": STAGE, "ok": False, "skipped": False, "dryRun": dry_run,
        "reason": "", "generatedArticles": 0, "generatedNavPages": 0,
        "navPagesSkipped": [], "generatedStatus": False, "generatedCategories": False,
        "generatedArticleList": False, "generatedRankPages": 0, "generatedTopicPages": 0,
    }
    if not (base / "hugo.toml").is_file():
        report.update({"skipped": True, "reason": "缺 hugo.toml"})
        return report
    if not (base / "data" / "tree.json").is_file():
        report.update({"skipped": True, "reason": "缺 data/tree.json"})
        return report

    hugo = hugo_bin or shutil.which("hugo")
    if not hugo and runner is None:
        report.update({"skipped": True, "reason": "未安装 hugo"})
        return report

    # navlinks 契约门禁：按数据声明选 v4/v5 契约；仅实例仓带 schema/数据时生效，
    # 骨架通用仓无此 schema/数据，跳过（不伪造门禁）。失败阻断构建，不静默。
    nav_path = base / "data" / "navlinks.json"
    has_contract = any((base / "schemas" / f).is_file()
                       for f in ("navlinks-v5.json", "navlinks-v4.json"))
    if has_contract and nav_path.is_file():
        try:
            from schema.validate_navlinks import validate_navlinks_file
            errs, warns = validate_navlinks_file(base)
            declared = "navlinks/v4"
            try:
                declared = str(json.loads(nav_path.read_text(encoding="utf-8")).get("schema") or declared)
            except (OSError, ValueError):
                pass
            report["navContract"] = {
                "schema": declared, "ok": not errs,
                "errors": len(errs), "warnings": len(warns),
            }
            if errs:
                report.update({"ok": False, "reason": f"navlinks {declared} 契约校验失败",
                               "contractErrors": errs[:20]})
                return report
        except Exception as exc:
            report.update({"ok": False, "reason": f"navlinks 契约校验异常: {type(exc).__name__}"})
            return report

    destination = base / out_dir
    command = [hugo or "hugo", "--minify", "--destination", str(destination)]
    report["command"] = command
    if dry_run:
        report.update({"dryRun": True, "skipped": False, "ok": True,
                       "reason": "dry-run：未生成内容页、未执行 Hugo"})
        return report

    vertical_name = vertical.default_vertical(base)
    vertical_obj = vertical.get_vertical(vertical_name, base) if vertical_name else None
    _write_generated(base, report, with_categories=with_categories, vertical_obj=vertical_obj)
    if vertical_obj is not None:
        vertical_obj.prune_stale_outputs(base, destination, report)
    if runner is None:
        try:
            proc = subprocess.run(command, cwd=str(base), capture_output=True, text=True)
        except OSError as exc:
            report.update({"ok": False, "exitCode": -1,
                           "stderrTail": _tail(f"{type(exc).__name__}: {exc}"),
                           "reason": "Hugo 执行失败"})
            return report
        stdout, stderr, code = proc.stdout, proc.stderr, proc.returncode
    else:
        proc = runner(command, str(base))
        if isinstance(proc, tuple):
            code, stdout, stderr = proc
        else:
            code, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
    report.update({
        "ok": int(code or 0) == 0, "exitCode": int(code or 0),
        "stdoutTail": _tail(stdout), "stderrTail": _tail(stderr),
        "outputDir": out_dir,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
    })
    if not report["ok"]:
        report["reason"] = "Hugo 构建失败"
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Hugo 构建入口（Hugo 只读 data，不回写）")
    parser.add_argument("--root", default=str(SCRIPTS.parent), help="实例仓根目录")
    parser.add_argument("--dry-run", action="store_true", help="只输出计划，不生成内容页、不执行 Hugo")
    parser.add_argument("--out", default="public", help="输出目录（相对 root）")
    parser.add_argument("--hugo-bin", default=None, help="显式指定 hugo 可执行文件")
    parser.add_argument("--with-categories", action="store_true",
                        help="生成分类页（需用户已创建 data/categories.json 条目；默认不生成）")
    args = parser.parse_args(argv)
    print(json.dumps(run_build(args.root, dry_run=args.dry_run,
                               out_dir=args.out, hugo_bin=args.hugo_bin,
                               with_categories=args.with_categories),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


# ---------------------------------------------------------------- 兼容层（期 AP）
# 下列函数已迁入 vertical/flowcard.py，此处只做 re-export，保住旧调用方与单测路径。
# 新代码请用 vertical 包；真实实现只有一份，避免两处规则漂移。
_load_image_map = _vertical_flowcard._load_image_map
_body_to_spec_md = _vertical_flowcard._body_to_spec_md
_related_nav_views = _vertical_flowcard._related_nav_views
def _write_nav_pages(root, target, report, *, jsonld_pages=None, cards=None):
    return _vertical_flowcard._write_nav_pages(
        root, target, report, jsonld_pages=jsonld_pages if jsonld_pages is not None else {},
        cards=cards or [], front_matter_fn=_front_matter)
_ledger_stats = _vertical_flowcard._ledger_stats
_write_list_meta_runtime = _vertical_flowcard._write_list_meta_runtime
_product_jsonld = _vertical_flowcard._product_jsonld
_spec_facts = _vertical_flowcard._spec_facts
_detail_flow_facts = _vertical_flowcard._detail_flow_facts
_FACT_ORDER = _vertical_flowcard._FACT_ORDER
_order_facts = _vertical_flowcard._order_facts
_price_fact = _vertical_flowcard._price_fact
_call_fact = _vertical_flowcard._call_fact
_SIM_CHIP_TONES = _vertical_flowcard._SIM_CHIP_TONES
_SIM_METRICS = _vertical_flowcard._SIM_METRICS
_sim_view = _vertical_flowcard._sim_view
_build_cards = _vertical_flowcard._build_cards
_write_nav_cards_runtime = _vertical_flowcard._write_nav_cards_runtime
_rank_views = _vertical_flowcard._rank_views
def _write_rank_pages(root, target, report, *, jsonld_pages=None):
    return _vertical_flowcard._write_rank_pages(
        root, target, report, jsonld_pages=jsonld_pages if jsonld_pages is not None else {},
        front_matter_fn=_front_matter)
def _write_regions_runtime(root, report):
    return _vertical_flowcard._write_regions_runtime(root, report)
def _write_region_pages(root, target, report, *, jsonld_pages=None, view=None, cards=None):
    return _vertical_flowcard._write_region_pages(
        root, target, report, jsonld_pages=jsonld_pages if jsonld_pages is not None else {},
        view=view, cards=cards, front_matter_fn=_front_matter)
def _prune_stale_region_outputs(root, destination, report):
    """兼容转发：品类清理旧地区输出，实例方法见 vertical.flowcard.FlowcardVertical。"""
    return _vertical_flowcard.FlowcardVertical().prune_stale_outputs(root, destination, report)
