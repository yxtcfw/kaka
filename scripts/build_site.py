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
import api_nav  # noqa: E402
import collection_rules  # noqa: E402
import regions  # noqa: E402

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


def _write_generated(root: Path, report: dict, *, with_categories: bool = False) -> None:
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
                       "description": "按问题类整理的流量卡选购文章，结论只依据已核对的官方详情。"}) + "\n",
        encoding="utf-8",
    )
    report["generatedArticleList"] = True

    # 真实统计块：构建期算好写入首页 front matter；Hugo 只读渲染，数字全部来自 data/。
    stats = _ledger_stats(root)
    home_ld = _item_list_jsonld(
        ((load_json(root / "data" / "navlinks.json", {}) or {}).get("items") or []),
        _site_base_url(root))
    # 首页由人工 content/_index.md 提供；不再生成 generated/_index.md（其 url="/" 会与首页争抢路由，
    # 使 Hugo 按 section 回退 list.html，统计块失效）。统计与 JSON-LD 只写 data/，Hugo 只读。
    stale_home = target / "_index.md"
    if stale_home.exists():
        stale_home.unlink()
    if home_ld:
        jsonld_pages["/"] = home_ld
    # B 类运行时数据：由构建期按 data/ 真实数据算好，Hugo 只读，不写人工 content/_index.md。
    ledger_path = root / "data" / "ledger-runtime.json"
    ledger_path.write_text(json.dumps(stats, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report["ledgerStats"] = stats
    report["ledgerRuntimeFile"] = str(ledger_path.relative_to(root))
    cards, _ = _build_cards(root)
    _write_nav_cards_runtime(root, report, cards)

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

    _write_nav_pages(root, target, report, jsonld_pages=jsonld_pages, cards=cards)
    _write_rank_pages(root, target, report, jsonld_pages=jsonld_pages)
    region_view = _write_regions_runtime(root, report)
    _write_region_pages(root, target, report, jsonld_pages=jsonld_pages,
                        view=region_view, cards=cards)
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


def _load_image_map(root: Path) -> dict[str, str]:
    """读 B 类主图映射；文件缺失返回空字典（不伪造图片 URL）。"""
    doc = load_json(root / "data" / "nav-images.json", {}) or {}
    return {str(item["navId"]): str(item.get("image") or "")
            for item in (doc.get("items") or [])
            if isinstance(item, dict) and item.get("navId") and item.get("image")}


def _body_to_spec_md(body: str) -> str:
    """官方转录正文 → 规格表 Markdown：值原样、顺序不变，非键值行保留为段落。

    只做排版结构，不抽取新事实、不改写任何值。连续的「键：值」行收进一张表，
    编号/说明行独立成段，避免整篇正文被 Markdown 合并成一坨软换行。
    """
    kv = re.compile(r"^\s*([^：:]{1,32})\s*[:：]\s*(.+?)\s*$")
    out: list[str] = []
    block: list[tuple[str, str]] = []
    esc = lambda text: str(text).replace("|", chr(92) + "|")

    def flush() -> None:
        if not block:
            return
        rows = ["| 项目 | 说明 |", "| --- | --- |"]
        rows += [f"| {esc(k)} | {esc(v)} |" for k, v in block]
        out.append("\n".join(rows))
        block.clear()

    for raw in str(body or "").splitlines():
        line = raw.strip()
        if not line:
            flush()
            continue
        matched = kv.match(line)
        if matched:
            block.append((matched.group(1).strip(), matched.group(2).strip()))
        else:
            flush()
            out.append(line)
    flush()
    return "\n\n".join(out)


def _related_nav_views(cards: list[dict], nav_id: str, category: str,
                       limit: int = 6) -> list[dict]:
    """相关 nav 详情页：同分类优先，按通用流量/月租接近度排序，不足再全站补位。

    只读构建期卡片视图，排除自身，只产站内 /nav/<id>/ 链接，零网络、零模型。
    """
    def number(value: Any) -> float | None:
        matched = re.search(r"\d+(?:\.\d+)?", str(value or ""))
        return float(matched.group()) if matched else None

    def fact_number(card: dict, labels: set[str]) -> float | None:
        for fact in (card.get("keyFacts") or []):
            if isinstance(fact, dict) and str(fact.get("label") or "") in labels:
                return number(fact.get("value"))
        return None

    def flow_of(card: dict) -> float | None:
        return fact_number(card, {"通用", "通用流量", "流量"})

    def price_of(card: dict) -> float | None:
        sim = card.get("sim") or {}
        if isinstance(sim, dict):
            value = number(sim.get("price"))
            if value is not None:
                return value
        return fact_number(card, {"月租", "月租费用"})

    def gap(a: float | None, b: float | None) -> float:
        return 1e9 if a is None or b is None else abs(a - b)

    current = next((c for c in cards if isinstance(c, dict)
                    and str(c.get("navId") or "") == nav_id), {})
    cur_flow, cur_price = flow_of(current), price_of(current)
    candidates = [c for c in cards if isinstance(c, dict)
                  and str(c.get("navId") or "") != nav_id and c.get("hasPage")]
    if not candidates:
        return []

    def cat_of(card: dict) -> str:
        tags = card.get("tags") or []
        return str(tags[0]) if tags else ""

    def rank(item: tuple[int, dict]) -> tuple[float, float, int]:
        idx, card = item
        return (gap(flow_of(card), cur_flow), gap(price_of(card), cur_price), idx)

    same = [c for c in candidates if cat_of(c) == category]
    others = [c for c in candidates if cat_of(c) != category]
    picked = [card for _, card in sorted(enumerate(same), key=rank)[:limit]]
    if len(picked) < limit:
        rest = [c for c in others if c not in picked]
        picked += [card for _, card in sorted(enumerate(rest), key=rank)[:limit - len(picked)]]

    views: list[dict] = []
    for card in picked:
        cid = str(card.get("navId") or "")
        sim = card.get("sim") or {}
        sim = sim if isinstance(sim, dict) else {}
        views.append({
            "navId": cid,
            "title": str(card.get("title") or cid),
            "url": f"/nav/{cid}/",
            "headline": str(sim.get("headline") or ""),
            "price": str(sim.get("price") or ""),
        })
    return views


def _write_nav_pages(root: Path, target: Path, report: dict,
                     jsonld_pages: dict | None = None,
                     cards: list[dict] | None = None) -> None:
    """按正文分流生成 nav 详情页：有正文才建页，无正文列表直跳、不建空壳页。

    事实正文只取 data/nav-details.json 的 pages[].body（官方转录），不调模型、不截断、
    不二次加工；intro 结构化段落在 Python 侧渲染为正文顶部段落，避免数组进 front matter。
    出站链接取 navlinks 的 url，rel 由脚本固定注入。hero 关键信息沿用同一批卡片视图的
    sim 派生值（构建期从官方转录抽取），不另起口径、不改 A 类源数据。正文键值行只做
    表格化排版，相关 nav 从同分类参数接近条目派生，均不改写 A 类源数据。
    """
    navlinks = ((load_json(root / "data" / "navlinks.json", {}) or {}).get("items") or [])
    cards_by_nav = {str(card.get("navId") or ""): card
                    for card in (cards or []) if isinstance(card, dict) and card.get("navId")}
    details = ((load_json(root / "data" / "nav-details.json", {}) or {}).get("pages") or [])
    articles = ((load_json(root / "data" / "articles.json", {}) or {}).get("articles") or [])
    image_map = _load_image_map(root)
    by_nav: dict[str, dict] = {}
    for page in details:
        if not isinstance(page, dict) or not page.get("navId"):
            continue
        if not str(page.get("body") or "").strip():
            continue
        by_nav[str(page["navId"])] = page

    # 反向关联：从文章 navIds 派生每个 nav 的相关文章，Hugo 只读渲染。
    related: dict[str, list[dict]] = {}
    for article in articles:
        if not isinstance(article, dict):
            continue
        aid = str(article.get("id") or "")
        if not aid:
            continue
        for raw in (article.get("navIds") or []):
            nid = str(raw or "")
            if not nid:
                continue
            related.setdefault(nid, []).append({
                "id": aid,
                "title": str(article.get("title") or aid),
                "url": f"/articles/{aid}/",
            })

    nav_dir = target / "nav"
    created = 0
    skipped: list[str] = []
    for nav in navlinks:
        if not isinstance(nav, dict) or not nav.get("navId"):
            continue
        nav_id = str(nav["navId"])
        page = by_nav.get(nav_id)
        if page is None:
            skipped.append(nav_id)
            continue
        # intro 结构化段落 → 正文顶部（避免把数组塞进 front matter）
        intro_md: list[str] = []
        for seg in (page.get("intro") or []):
            if not isinstance(seg, dict):
                continue
            seg_title = str(seg.get("title") or "").strip()
            seg_text = str(seg.get("text") or "").strip()
            if seg_title and seg_text:
                intro_md.append(f"### {seg_title}\n\n{seg_text}")
        body = str(page.get("body") or "").strip()
        content = "\n\n".join(intro_md + ([_body_to_spec_md(body)] if body else [])) + "\n"

        outbound = str(nav.get("url") or "")
        tags = [str(t) for t in (nav.get("tags") or []) if str(t).strip()]
        related_nav = _related_nav_views(cards or [], nav_id, tags[0] if tags else "")
        nav_title = str(nav.get("title") or nav_id)
        nav_summary = str(nav.get("summary") or "")
        nav_date = _seo_date(page.get("checkedAt"), page.get("verifiedAt"))
        params = {
            "title": nav_title,
            "layout": "nav",
            "url": f"/nav/{nav_id}/",
            "description": _seo_description(nav_summary, f"{nav_title}的资费、流量与办理限制核对。"),
            **({"seoModified": nav_date} if nav_date else {}),
            "navId": nav_id,
            "outbound": outbound,
            "rel": "sponsored nofollow noopener",
            "summary": str(nav.get("summary") or ""),
            "tags": tags,
            "category": tags[0] if tags else "",
            "source": str(page.get("source") or ""),
            "relatedArticles": related.get(nav_id, []),
        }
        if related_nav:
            params["relatedNav"] = related_nav
        if image_map.get(nav_id):
            params["image"] = image_map[nav_id]
        sim = cards_by_nav.get(nav_id, {}).get("sim") or {}
        if isinstance(sim, dict) and any(sim.values()):
            params["sim"] = sim
        product_ld = _product_jsonld(nav, tags)
        if product_ld and jsonld_pages is not None:
            jsonld_pages[f"/nav/{nav_id}/"] = product_ld
        nav_dir.mkdir(parents=True, exist_ok=True)
        (nav_dir / f"{nav_id}.md").write_text(
            _front_matter(params) + "\n" + content, encoding="utf-8")
        created += 1
    report["generatedNavPages"] = created
    report["navPagesSkipped"] = skipped


def _item_list_jsonld(navs: list[dict], base_url: str) -> dict | None:
    """从真实 nav 列表构造 ItemList JSON-LD；空列表返回 None。"""
    entries = []
    for i, nav in enumerate(navs or [], start=1):
        if not isinstance(nav, dict) or not nav.get("navId"):
            continue
        entries.append({
            "@type": "ListItem",
            "position": i,
            "name": str(nav.get("title") or nav["navId"]),
            "url": f"{base_url.rstrip('/')}/nav/{nav['navId']}/",
        })
    if not entries:
        return None
    return {"@context": "https://schema.org", "@type": "ItemList", "itemListElement": entries}


def _site_base_url(root: Path) -> str:
    """从 hugo.toml 读取 baseURL；缺失返回空串（不伪造 URL）。"""
    try:
        text = (root / "hugo.toml").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r'^\s*baseURL\s*=\s*"([^"]+)"', text, re.M)
    return str(m.group(1)) if m else ""


def _ledger_stats(root: Path) -> dict:
    """从 data/ 真实数据计算信任统计：不硬编码、不伪造、不可验证数字不出现。"""
    navlinks = ((load_json(root / "data" / "navlinks.json", {}) or {}).get("items") or [])
    details = ((load_json(root / "data" / "nav-details.json", {}) or {}).get("pages") or [])
    prices: list[float] = []
    operators: set[str] = set()
    for nav in navlinks:
        if not isinstance(nav, dict):
            continue
        for tag in (nav.get("tags") or []):
            text = str(tag)
            m = re.match(r"^(\d+(?:\.\d+)?)元/月$", text)
            if m:
                prices.append(float(m.group(1)))
            if text in {"移动", "联通", "电信", "广电", "中国移动", "中国联通", "中国电信", "中国广电"}:
                operators.add(text)
    dates = [str(p.get("checkedAt") or p.get("verifiedAt") or "")[:10]
             for p in details if isinstance(p, dict)]
    dates = sorted(d for d in dates if re.match(r"^\d{4}-\d{2}-\d{2}", d))
    return {
        "itemCount": len(navlinks),
        "detailCount": sum(1 for p in details if isinstance(p, dict) and str(p.get("body") or "").strip()),
        "operatorCount": len(operators),
        "minPrice": (f"{min(prices):g}" if prices else ""),
        "lastChecked": dates[-1] if dates else "",
    }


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


def _product_jsonld(nav: dict, tags: list[str]) -> dict | None:
    """从真实 tags 构造 Product JSON-LD；无价格则返回 None（不伪造）。"""
    price = flow = operator = ""
    for tag in tags:
        if not price:
            m = re.match(r"^(\d+(?:\.\d+)?)元/月$", tag)
            if m:
                price = m.group(1)
        if not flow:
            m = re.match(r"^(\d+(?:\.\d+)?)G通用$", tag)
            if m:
                flow = m.group(1)
        if not operator and tag in {"移动", "联通", "电信", "广电", "中国移动", "中国联通", "中国电信", "中国广电"}:
            operator = tag
    if not price:
        return None
    ld: dict[str, object] = {
        "@type": "Product",
        "name": str(nav.get("title") or nav.get("navId") or ""),
        "sku": str(nav.get("navId") or ""),
        "offers": {"@type": "Offer", "price": price, "priceCurrency": "CNY"},
    }
    if operator:
        ld["brand"] = {"@type": "Brand", "name": operator}
    if flow:
        ld["description"] = f"通用流量{flow}G"
    return ld


def _spec_facts(tags: list[str]) -> list[dict]:
    """从现成 spec 标签取通用/定向流量：只认 `NNG通用` / `NNG定向`，不推断。"""
    out: list[dict] = []
    for label, pattern in (("通用", r"^(\d+(?:\.\d+)?)G通用$"),
                           ("定向", r"^(\d+(?:\.\d+)?)G定向$")):
        for tag in tags:
            m = re.match(pattern, tag)
            if m and float(m.group(1)) > 0:
                out.append({"label": label, "value": f"{m.group(1)}G"})
                break
    return out


def _detail_flow_facts(body: str) -> list[dict]:
    """详情正文的通用/定向流量补数：只认纯数字且大于 0，缺字段返回空。

    tags 里的通用/定向来自列表 API，部分商品列表不含定向字段，
    但详情正文逐字转录了「定向流量：NN」，这里只做逐行读取，不推断。
    """
    out: dict[str, dict] = {}
    for line in str(body or "").splitlines():
        for label, key in (("通用流量", "通用"), ("定向流量", "定向")):
            prefix = label + "："
            if line.startswith(prefix):
                raw = line[len(prefix):].strip()
                if re.match(r"^\d+$", raw) and int(raw) > 0:
                    out.setdefault(key, {"label": key, "value": f"{raw}G"})
    return list(out.values())


# 同类导购站的字段串顺序：资费 → 资源 → 门槛/履约 → 禁发。
_FACT_ORDER = ("月租", "期限", "通用", "定向", "通话", "年龄",
               "合约", "配送", "激活", "禁发")


def _order_facts(items: list[dict]) -> list[dict]:
    """按同类站口径重排关键信息；未知标签排在末尾，不改变值。"""
    rank = {label: i for i, label in enumerate(_FACT_ORDER)}
    return sorted(items, key=lambda f: rank.get(str(f.get("label") or ""), len(rank)))


def _price_fact(tags: list[str]) -> list[dict]:
    """列表 tags 的现月租 → 月租字段；只认精确 `NN元/月`，不推断。"""
    price = api_nav.current_price_from_tags(tags)
    return [{"label": "月租", "value": f"{price}元/月"}] if price else []


def _call_fact(tags: list[str]) -> list[dict]:
    """列表 tags 的通话分钟 → 通话字段；只认精确 `NN分钟`，不推断。"""
    for tag in tags:
        m = re.match(r"^(\d+(?:\.\d+)?)分钟$", tag)
        if m and float(m.group(1)) > 0:
            return [{"label": "通话", "value": f"{m.group(1)}分钟"}]
    return []


# sim189 式信息层：只映射已抽取的 keyFacts，缺失项显示占位、不推断、不补文案。
_SIM_CHIP_TONES = {
    "期限": "price", "合约": "amber", "通用": "brand",
    "定向": "cyan", "通话": "green", "年龄": "muted",
}
_SIM_METRICS = (
    ("月租费用", "月租"), ("通用流量", "通用"),
    ("通话分钟", "通话"), ("合约期", "合约"),
)


def _sim_view(facts: list[dict]) -> dict:
    """关键事实 → sim189 卡内信息层：副标题、彩色标签、四宫格、禁发一句话。

    所有值都来自构建期已抽取的 keyFacts；没有值就不生成该节点，
    四宫格缺项用「—」占位，禁发只写地区数、完整名单仍留在详情页。
    """
    by_label = {str(f.get("label") or ""): str(f.get("value") or "")
                for f in facts if isinstance(f, dict) and f.get("label") and f.get("value")}
    price = by_label.get("月租", "")
    general = by_label.get("通用", "")
    m = re.match(r"^(\d+(?:\.\d+)?)元/月$", price)
    price_short = f"¥{m.group(1)}" if m else price

    headline: list[str] = []
    if price:
        headline.append(f"¥{m.group(1)}/月" if m else price)
    if general:
        headline.append(general)

    chips = [{"label": label, "value": by_label[label], "tone": tone}
             for label, tone in _SIM_CHIP_TONES.items() if by_label.get(label)]
    metrics = [{"label": label,
                "value": (price_short if key == "月租" else by_label.get(key, "")) or "—"}
               for label, key in _SIM_METRICS]

    count = re.match(r"^(\d+)地$", by_label.get("禁发", ""))
    block_text = f"禁发 {count.group(1)} 个地区，其余地区可发" if count else ""

    return {
        "headline": " · ".join(headline),
        "price": price_short,
        "chips": chips,
        "metrics": metrics,
        "blockText": block_text,
    }


def _build_cards(root: Path) -> tuple[list[dict], dict]:
    """构建期统一卡片视图：首页/分类/榜单/地区同源，零网络、不改原始 data/。

    关键信息按同类站字段串口径重排：月租/期限 → 通用/定向/通话 → 年龄/合约/配送/激活 → 禁发。
    值只取官方转录正文与现成 spec 标签；期限同当前月租不显示；人工条目不改写。
    """
    navlinks = ((load_json(root / "data" / "navlinks.json", {}) or {}).get("items") or [])
    details = ((load_json(root / "data" / "nav-details.json", {}) or {}).get("pages") or [])
    by_nav_body: dict[str, str] = {}
    for page in details:
        if isinstance(page, dict) and page.get("navId"):
            by_nav_body[str(page["navId"])] = str(page.get("body") or "")

    image_map = _load_image_map(root)
    cards: list[dict] = []
    for nav in navlinks:
        if not isinstance(nav, dict) or not nav.get("navId"):
            continue
        nav_id = str(nav["navId"])
        body = by_nav_body.get(nav_id, "")
        tags = [str(t) for t in (nav.get("tags") or []) if str(t).strip()]
        current_price = (api_nav.current_price_from_tags(tags)
                         if nav_id.startswith("api-") else None)
        facts = (api_nav.key_facts_from_detail(body, current_price=current_price)
                 if nav_id.startswith("api-") else [])
        spec_facts = _spec_facts(tags) if nav_id.startswith("api-") else []
        have_labels = {f["label"] for f in spec_facts}
        for fact in (_detail_flow_facts(body) if nav_id.startswith("api-") else []):
            if fact["label"] not in have_labels:
                spec_facts.append(fact)
                have_labels.add(fact["label"])
        extra_facts = (_price_fact(tags) + _call_fact(tags)
                       if nav_id.startswith("api-") else [])
        merged = _order_facts(facts + spec_facts + extra_facts)
        cards.append({
            "navId": nav_id,
            "title": str(nav.get("title") or nav_id),
            "summary": str(nav.get("summary") or ""),
            "url": str(nav.get("url") or ""),
            "tags": tags,
            "hasPage": bool(body.strip()),
            "keyFacts": merged,
            # sim189 式信息层：只从 merged 映射，不新增采集、不改原始数据。
            "sim": _sim_view(merged),
            # B 类主图映射：无图就不写字段，卡片自然降级为纯文本。
            **({"image": image_map[nav_id]} if image_map.get(nav_id) else {}),
        })
    cfg = load_json(root / "config" / "api-nav.json", {}) or {}
    # 关键信息已由 keyFacts 独立成行，不再重复写进 summary/tags；统计仍完整留痕。
    enrich_stat = api_nav.enrich_nav_items(cards, details,
                                           card_desc_max=int(cfg.get("cardDescMax") or 60),
                                           append_labels=False)
    return cards, enrich_stat


def _write_nav_cards_runtime(root: Path, report: dict, cards: list[dict]) -> None:
    """B 类运行时卡片视图：首页/分类页只读，不触碰 navlinks.json。"""
    path = root / "data" / "nav-cards-runtime.json"
    path.write_text(json.dumps({"schema": "nav-cards-runtime/v1", "items": cards},
                               ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report["navCardsRuntimeFile"] = str(path.relative_to(root))
    report["navCardCount"] = len(cards)


def _rank_views(root: Path) -> dict:
    """构建期内存富化 + 榜单视图：规则全部来自 config/collections.json。

    富化仍来自详情正文（官方转录，已在本地），不发网络请求；人工条目不改写。
    筛选/取值/排序/缺值策略由声明式引擎 collection_rules 完成；空配置零榜单。
    运营商按 tags[0] 分类聚合。所有排序都在 Python 侧完成，模板零 JS。
    """
    cards, enrich_stat = _build_cards(root)
    image_map = _load_image_map(root)
    views = collection_rules.build_views(root, cards)

    operators: dict[str, list[dict]] = {}
    for card in cards:
        first = card["tags"][0] if card["tags"] else "未分类"
        operators.setdefault(first, []).append(card)
    views["operators"] = dict(sorted(operators.items()))
    views["enrich"] = enrich_stat
    views["imageCount"] = len(image_map)
    views["total"] = len(cards)
    return views


def _write_rank_pages(root: Path, target: Path, report: dict,
                      jsonld_pages: dict | None = None) -> None:
    """静态榜单页 + 专题页：Python 排序、Hugo 只读渲染，零客户端 JS。"""
    views = _rank_views(root)
    collection_rules.write_pages(root, target, report, views,
                                 jsonld_pages=jsonld_pages,
                                 front_matter_fn=_front_matter)
    report["enrichedCards"] = views["enrich"]
    report["navImageCount"] = views["imageCount"]
    report["rankSource"] = "local-official-details-no-network"

    # 专题页：按内容树问题类聚合文章 + 相关 nav（questionId 单向关联）
    tree = load_json(root / "data" / "tree.json", {}) or {}
    concepts = [c for c in (tree.get("concepts") or []) if isinstance(c, dict) and c.get("id")]
    articles = ((load_json(root / "data" / "articles.json", {}) or {}).get("articles") or [])
    topic_dir = target / "topics"
    created = 0
    for concept in concepts:
        qid = str(concept["id"])
        matched = [a for a in articles if isinstance(a, dict) and qid in _as_id_list(a.get("questionId"))]
        if not matched:
            continue
        topic_dir.mkdir(parents=True, exist_ok=True)
        topic_title = str(concept.get("prefLabel") or qid)
        topic_note = str(concept.get("definition") or "")
        topic_dates = [_seo_date(a.get("generatedAt")) for a in matched if isinstance(a, dict)]
        topic_dates = [d for d in topic_dates if d]
        params = {
            "title": topic_title,
            "layout": "topic", "url": f"/topics/{qid}/",
            "description": _seo_description(topic_note, f"{topic_title}的常见问题与核对要点。"),
            **({"seoModified": max(topic_dates)} if topic_dates else {}),
            "topicNote": topic_note,
            "topicId": qid,
            "articles": [{"id": str(a.get("id")), "title": str(a.get("title") or a.get("id")),
                          "url": f"/articles/{a.get('id')}/",
                          "cardDesc": str(a.get("cardDesc") or "")} for a in matched],
        }
        (topic_dir / f"{qid}.md").write_text(_front_matter(params) + "\n", encoding="utf-8")
        created += 1
    report["generatedTopicPages"] = created


def _write_regions_runtime(root: Path, report: dict) -> None:
    """按官方详情『禁发地区』字段构建省级可办/不办视图（B 类，只写 data/）。

    地区语义解析与省市民归一都在 regions.py 纯函数完成；这里只负责读真实数据、
    落盘与报告留痕。原始 navlinks.json / nav-details.json 永不改写。
    """
    details = ((load_json(root / "data" / "nav-details.json", {}) or {}).get("pages") or [])
    cards, _ = _build_cards(root)
    view = regions.build_region_views(cards, details, regions.load_region_config(root))
    path = root / "data" / "regions-runtime.json"
    path.write_text(json.dumps(view, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report["regionsRuntimeFile"] = str(path.relative_to(root))
    report["regionSummary"] = view["summary"]
    return view


def _write_region_pages(root: Path, target: Path, report: dict,
                        jsonld_pages: dict | None = None,
                        view: dict | None = None,
                        cards: list[dict] | None = None) -> None:
    """34 个省级列表页：桶内只存 navId，卡片详情按 id 从统一 runtime 查表。

    避免在 34 个 front matter 与 regions-runtime 里复制完整卡片；零卡片不建空壳页。
    """
    view = view or {}
    provinces = [p for p in (view.get("provinces") or []) if isinstance(p, dict) and p.get("slug")]
    summary = view.get("summary") or {}
    disclaimer = str(summary.get("disclaimer") or "地区口径依据官方详情整理，最终以官方实时审核为准。")
    cards = cards if cards is not None else _build_cards(root)[0]
    card_by_id = {str(c.get("navId") or ""): c for c in cards
                  if isinstance(c, dict) and c.get("navId")}
    region_dir = target / "regions"
    created = 0
    for prov in provinces:
        available_ids = [regions._card_ref_id(x) for x in (prov.get("available") or [])]
        city_limited = [c for c in (prov.get("cityLimited") or []) if isinstance(c, dict)]
        blocked_ids = [regions._card_ref_id(x) for x in (prov.get("blocked") or [])]
        if not available_ids and not city_limited and not blocked_ids:
            continue  # 不生成空壳页
        slug = str(prov["slug"])
        region_title = f"{prov.get('short') or prov.get('name') or slug}可办理套餐"
        params = {
            "title": region_title,
            "layout": "region",
            "url": f"/regions/{slug}/",
            "description": _seo_description(
                disclaimer, f"{region_title}：按官方详情整理的可办理范围与限制。"),
            "regionName": str(prov.get("name") or ""),
            "regionShort": str(prov.get("short") or prov.get("name") or ""),
            "regionSlug": slug,
            "regionNote": disclaimer,
            "regionAvailable": available_ids,
            "regionCityLimited": city_limited,
            "regionBlocked": blocked_ids,
            "regionPartial": [str(x) for x in (prov.get("partial") or [])],
            "availableCount": len(available_ids),
            "cityLimitedCount": len(city_limited),
            "blockedCount": len(blocked_ids),
        }
        jsonld_items = [card_by_id[i] for i in available_ids if i in card_by_id]
        region_ld = _item_list_jsonld(jsonld_items, _site_base_url(root))
        if region_ld and jsonld_pages is not None:
            jsonld_pages[f"/regions/{slug}/"] = region_ld
        region_dir.mkdir(parents=True, exist_ok=True)
        (region_dir / f"{slug}.md").write_text(_front_matter(params) + "\n", encoding="utf-8")
        created += 1
    report["generatedRegionPages"] = created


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

    destination = base / out_dir
    command = [hugo or "hugo", "--minify", "--destination", str(destination)]
    report["command"] = command
    if dry_run:
        report.update({"dryRun": True, "skipped": False, "ok": True,
                       "reason": "dry-run：未生成内容页、未执行 Hugo"})
        return report

    _write_generated(base, report, with_categories=with_categories)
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
