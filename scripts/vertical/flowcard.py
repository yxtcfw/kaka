"""流量卡导购站品类产出：nav 卡片/详情页、榜单/专题、地区页。

从 build_site.py 迁入的行业逻辑（808 行），集中在此文件。build_site.py 只留
文章页/JSON-LD/SEO/分类/状态的通用层，并按 config/vertical.json 装配本包。

纪律：不改 A 类源数据；无正文 nav 不建空壳页；所有写路径由 root/target 派生；
值只取 data/ 真实数据与官方转录正文，不编造、不推断、零网络、零模型。
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import sys
SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree.store import load_json  # noqa: E402
import api_nav  # noqa: E402
import collection_rules  # noqa: E402
import cost_perf  # noqa: E402
import regions  # noqa: E402
from make_material_pack import build_scene_for_nav_ids  # noqa: E402

from .base import Vertical, load_lexicon  # noqa: E402

FrontMatterFn = Callable[[dict], str]


# ---------------------------------------------------------------- 通用工具（品类内部）

def _item_list_jsonld(navs: list[dict], base_url: str) -> dict | None:
    entries = []
    for i, nav in enumerate(navs or [], start=1):
        if not isinstance(nav, dict) or not nav.get("navId"):
            continue
        entries.append({
            "@type": "ListItem", "position": i,
            "name": str(nav.get("title") or nav["navId"]),
            "url": f"{base_url.rstrip('/')}/nav/{nav['navId']}/",
        })
    if not entries:
        return None
    return {"@context": "https://schema.org", "@type": "ItemList", "itemListElement": entries}


def _site_base_url(root: Path) -> str:
    try:
        text = (root / "hugo.toml").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r'^\s*baseURL\s*=\s*"([^"]+)"', text, re.M)
    return str(m.group(1)) if m else ""


def _seo_date(*values: Any) -> str:
    for value in values:
        text = str(value or "")[:10]
        if re.match(r"^\d{4}-\d{2}-\d{2}$", text):
            return text
    return ""


def _seo_description(primary: Any, fallback: Any = "") -> str:
    return str(primary or "").strip() or str(fallback or "").strip()


def _as_id_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    return [str(x) for x in (value or []) if str(x).strip()]


def _load_image_map(root: Path) -> dict[str, str]:
    doc = load_json(root / "data" / "nav-images.json", {}) or {}
    return {str(item["navId"]): str(item.get("image") or "")
            for item in (doc.get("items") or [])
            if isinstance(item, dict) and item.get("navId") and item.get("image")}


# ---------------------------------------------------------------- 正文表格化 / 相关 nav

def _body_to_spec_md(body: str) -> str:
    """官方转录正文 → 规格表 Markdown：值原样、顺序不变，非键值行保留为段落。"""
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
    """相关 nav 详情页：同分类优先，按通用流量/月租接近度排序，不足再全站补位。"""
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
            "navId": cid, "title": str(card.get("title") or cid),
            "url": f"/nav/{cid}/", "headline": str(sim.get("headline") or ""),
            "price": str(sim.get("price") or ""),
        })
    return views


# ---------------------------------------------------------------- 卡片视图（sim189）

def _product_jsonld(nav: dict, tags: list[str], lexicon: dict | None = None) -> dict | None:
    price = flow = operator = ""
    lex_api = (lexicon or {}).get("apiNav") or {}
    operators = [str(x) for x in (lex_api.get("operatorNames") or [])] or [
        "移动", "联通", "电信", "广电", "中国移动", "中国联通", "中国电信", "中国广电"]
    price_re = str(lex_api.get("priceTagPattern") or r"^(\d+(?:\.\d+)?)元/月$")
    flow_re = str(lex_api.get("flowTagPattern") or r"^(\d+(?:\.\d+)?)G通用$")
    for tag in tags:
        if not price:
            m = re.match(price_re, tag)
            if m:
                price = m.group(1)
        if not flow:
            m = re.match(flow_re, tag)
            if m:
                flow = m.group(1)
        if not operator and tag in operators:
            operator = tag
    if not price:
        return None
    ld: dict[str, object] = {
        "@type": "Product", "name": str(nav.get("title") or nav.get("navId") or ""),
        "sku": str(nav.get("navId") or ""),
        "offers": {"@type": "Offer", "price": price, "priceCurrency": "CNY"},
    }
    if operator:
        ld["brand"] = {"@type": "Brand", "name": operator}
    if flow:
        ld["description"] = str(lex_api.get("jsonldFlowDescription") or "通用流量{flow}G").replace("{flow}", flow)
    return ld


def _spec_facts(tags: list[str], lexicon: dict | None = None) -> list[dict]:
    lex_api = (lexicon or {}).get("apiNav") or {}
    general_label = str(lex_api.get("generalFlowLabel") or "通用")
    directed_label = str(lex_api.get("directedFlowLabel") or "定向")
    out: list[dict] = []
    for label, pattern in ((general_label, r"^(\d+(?:\.\d+)?)G通用$"),
                           (directed_label, r"^(\d+(?:\.\d+)?)G定向$")):
        for tag in tags:
            m = re.match(pattern, tag)
            if m and float(m.group(1)) > 0:
                out.append({"label": label, "value": f"{m.group(1)}G"})
                break
    return out


def _spec_facts_from_view(spec: dict | None) -> list[dict]:
    """v5 spec → keyFacts：只转录 v5 契约允许且接口原文已有的字段。"""
    if not isinstance(spec, dict):
        return []
    out: list[dict] = []
    for key, label, suffix in (
        ("monthlyFee", "月租", "元/月"),
        ("generalFlow", "通用", "G"),
        ("directionalFlow", "定向", "G"),
        ("voiceMinutes", "通话", "分钟"),
        ("ageRange", "年龄", ""),
        ("contractTerm", "合约", ""),
        ("delivery", "配送", ""),
    ):
        value = str(spec.get(key) or "").strip()
        if not value or value in {"0", "0.0"}:
            continue
        # 通话分钟 <1 的是单价漏写「元」的脏值（如 0.19 实为 0.19元/分钟），
        # 包内分钟不可能小于 1；展示层不输出，避免误导为通话时长。
        if key == "voiceMinutes" and re.fullmatch(r"\d+(?:\.\d+)?", value) \
                and 0 < float(value) < 1:
            continue
        if suffix and re.fullmatch(r"\d+(?:\.\d+)?", value):
            value = f"{value}{suffix}"
        out.append({"label": label, "value": value})
    return out


def _dedupe_facts(items: list[dict]) -> list[dict]:
    """同 label 只保留首条；调用方把 spec 放最前，即 spec 优先于正文正则。"""
    seen: set[str] = set()
    out: list[dict] = []
    for fact in items:
        label = str(fact.get("label") or "")
        if label in seen:
            continue
        seen.add(label)
        out.append(fact)
    return out


def _detail_flow_facts(body: str, lexicon: dict | None = None) -> list[dict]:
    lex_api = (lexicon or {}).get("apiNav") or {}
    pairs = (
        (str(lex_api.get("detailGeneralLabel") or "通用流量"), "通用"),
        (str(lex_api.get("detailDirectedLabel") or "定向流量"), "定向"),
    )
    out: dict[str, dict] = {}
    for line in str(body or "").splitlines():
        for label, key in pairs:
            prefix = label + "："
            if line.startswith(prefix):
                raw = line[len(prefix):].strip()
                if re.match(r"^\d+$", raw) and int(raw) > 0:
                    out.setdefault(key, {"label": key, "value": f"{raw}G"})
    return list(out.values())


_FACT_ORDER = ("月租", "期限", "通用", "定向", "通话", "年龄",
               "合约", "配送", "激活", "禁发")


def _order_facts(items: list[dict], lexicon: dict | None = None) -> list[dict]:
    order = tuple((lexicon or {}).get("vertical", {}).get("factOrder") or _FACT_ORDER)
    rank = {label: i for i, label in enumerate(order)}
    return sorted(items, key=lambda f: rank.get(str(f.get("label") or ""), len(rank)))


def _price_fact(tags: list[str], lexicon: dict | None = None) -> list[dict]:
    price = api_nav.current_price_from_tags(tags, lexicon)
    return [{"label": "月租", "value": f"{price}元/月"}] if price else []


def _call_fact(tags: list[str], lexicon: dict | None = None) -> list[dict]:
    lex_api = (lexicon or {}).get("apiNav") or {}
    pattern = str(lex_api.get("callTagPattern") or r"^(\d+(?:\.\d+)?)分钟$")
    for tag in tags:
        m = re.match(pattern, tag)
        if m and float(m.group(1)) > 0:
            return [{"label": "通话", "value": f"{m.group(1)}分钟"}]
    return []


_SIM_CHIP_TONES = {
    "期限": "price", "合约": "amber", "通用": "brand",
    "定向": "cyan", "通话": "green", "年龄": "muted",
}
_SIM_METRICS = (
    ("月租费用", "月租"), ("通用流量", "通用"),
    ("通话分钟", "通话"), ("合约期", "合约"),
)


def _sim_view(facts: list[dict], lexicon: dict | None = None) -> dict:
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
    return {"headline": " · ".join(headline), "price": price_short,
            "chips": chips, "metrics": metrics, "blockText": block_text}


def _build_cards(root: Path, lexicon: dict | None = None) -> tuple[list[dict], dict]:
    navlinks = ((load_json(root / "data" / "navlinks.json", {}) or {}).get("items") or [])
    details = ((load_json(root / "data" / "nav-details.json", {}) or {}).get("pages") or [])
    by_nav_body: dict[str, str] = {}
    by_nav_date: dict[str, str] = {}
    for page in details:
        if isinstance(page, dict) and page.get("navId"):
            nav_id = str(page["navId"])
            by_nav_body[nav_id] = str(page.get("body") or "")
            page_date = _seo_date(page.get("checkedAt"), page.get("verifiedAt"))
            if page_date:
                by_nav_date[nav_id] = page_date
    clean_date = _seo_date(
        (load_json(root / "data" / "clean" / "key-facts.json", {}) or {}).get("generatedAt"))

    image_map = _load_image_map(root)
    cards: list[dict] = []
    for nav in navlinks:
        if not isinstance(nav, dict) or not nav.get("navId"):
            continue
        nav_id = str(nav["navId"])
        body = by_nav_body.get(nav_id, "")
        tags = [str(t) for t in (nav.get("tags") or []) if str(t).strip()]
        # 所有来源统一加工：正文/标签从各平台真实字段派生，无对应字段时自然为空，不伪造。
        current_price = api_nav.current_price_from_tags(tags, lexicon)
        facts = api_nav.key_facts_from_detail(body, current_price=current_price, lexicon=lexicon)
        spec_facts = _spec_facts(tags, lexicon)
        have_labels = {f["label"] for f in spec_facts}
        for fact in _detail_flow_facts(body, lexicon):
            if fact["label"] not in have_labels:
                spec_facts.append(fact)
                have_labels.add(fact["label"])
        extra_facts = _price_fact(tags, lexicon) + _call_fact(tags, lexicon)
        # v5 spec 是接口原文直接抽取的字段，优先于 tags/正文正则派生结果。
        view_spec = nav.get("spec") if isinstance(nav.get("spec"), dict) else None
        spec_view_facts = _spec_facts_from_view(view_spec)
        merged = _order_facts(_dedupe_facts(
            spec_view_facts + spec_facts + facts + extra_facts), lexicon)
        # 展示层归一：存量数据里残留的脏 title/宣传语在此纠偏，防止 bot 回写覆盖后复发。
        display_title = api_nav.normalize_title(nav.get("title") or nav_id)
        display_summary, _ = api_nav.normalize_voice_text(nav.get("summary") or "")
        cards.append({
            "navId": nav_id, "title": display_title,
            "summary": display_summary, "url": str(nav.get("url") or ""),
            "operator": str(nav.get("operator") or ""),
            "tags": tags, "hasPage": bool(body.strip()), "keyFacts": merged,
            "checkedDate": by_nav_date.get(nav_id) or clean_date,
            "sim": _sim_view(merged, lexicon),
            **({"spec": dict(view_spec)} if view_spec else {}),
            **({"image": image_map[nav_id]} if image_map.get(nav_id) else {}),
        })
    cfg = load_json(root / "config" / "api-nav.json", {}) or {}
    enrich_stat = api_nav.enrich_nav_items(cards, details,
                                           card_desc_max=int(cfg.get("cardDescMax") or 60),
                                           append_labels=False, lexicon=lexicon)
    # 性价比：通用流量÷月租，构建期写入 spec.costPerformance 并按降序统一排序。
    # 缺值不伪造、排末尾；下游 runtime / 首页 / 合集 / 地区 / 榜单共用此顺序。
    for card in cards:
        cost_perf.enrich_card(card)
    cards = cost_perf.rank_cards(cards)
    return cards, enrich_stat


# ---------------------------------------------------------------- ledger

def _ledger_stats(root: Path, lexicon: dict | None = None) -> dict:
    navlinks = ((load_json(root / "data" / "navlinks.json", {}) or {}).get("items") or [])
    details = ((load_json(root / "data" / "nav-details.json", {}) or {}).get("pages") or [])
    prices: list[float] = []
    operators: set[str] = set()
    lex_api = (lexicon or {}).get("apiNav") or {}
    operator_names = [str(x) for x in (lex_api.get("operatorNames") or [])] or [
        "移动", "联通", "电信", "广电", "中国移动", "中国联通", "中国电信", "中国广电"]
    price_pattern = str(lex_api.get("ledgerPricePattern") or r"^(\d+(?:\.\d+)?)元/月$")
    for nav in navlinks:
        if not isinstance(nav, dict):
            continue
        for tag in (nav.get("tags") or []):
            text = str(tag)
            m = re.match(price_pattern, text)
            if m:
                prices.append(float(m.group(1)))
            if text in operator_names:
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


# ---------------------------------------------------------------- 页面写入

def _write_nav_pages(root: Path, target: Path, report: dict, *,
                     jsonld_pages: dict, cards: list[dict],
                     front_matter_fn: FrontMatterFn,
                     lexicon: dict | None = None) -> None:
    navlinks = ((load_json(root / "data" / "navlinks.json", {}) or {}).get("items") or [])
    cards_by_nav = {str(card.get("navId") or ""): card
                    for card in (cards or []) if isinstance(card, dict) and card.get("navId")}
    details = ((load_json(root / "data" / "nav-details.json", {}) or {}).get("pages") or [])
    articles = ((load_json(root / "data" / "articles.json", {}) or {}).get("articles") or [])
    material_single = ((load_json(root / "data" / "material-packs.json", {}) or {}).get("single") or {})
    image_map = _load_image_map(root)
    by_nav: dict[str, dict] = {}
    for page in details:
        if not isinstance(page, dict) or not page.get("navId"):
            continue
        if not str(page.get("body") or "").strip():
            continue
        by_nav[str(page["navId"])] = page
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
                "id": aid, "title": str(article.get("title") or aid),
                "url": f"/articles/{aid}/"})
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
        intro_md: list[str] = []
        for seg in api_nav.normalize_region_intro(page.get("intro"), lexicon):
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
        nav_title = api_nav.normalize_title(nav.get("title") or nav_id)
        nav_summary, _ = api_nav.normalize_voice_text(nav.get("summary") or "")
        nav_date = _seo_date(page.get("checkedAt"), page.get("verifiedAt"))
        params = {
            "title": nav_title, "layout": "nav", "url": f"/nav/{nav_id}/",
            "description": _seo_description(nav_summary, f"{nav_title}的资费、流量与办理限制核对。"),
            **({"seoModified": nav_date} if nav_date else {}),
            "navId": nav_id, "outbound": outbound,
            "rel": "sponsored nofollow noopener",
            "summary": nav_summary, "tags": tags,
            "category": tags[0] if tags else "", "source": str(page.get("source") or ""),
            "relatedArticles": related.get(nav_id, []),
            "materialCopy": str((material_single.get(nav_id) or {}).get("copyText") or ""),
        }
        if related_nav:
            params["relatedNav"] = related_nav
        if image_map.get(nav_id):
            params["image"] = image_map[nav_id]
        sim = cards_by_nav.get(nav_id, {}).get("sim") or {}
        if isinstance(sim, dict) and any(sim.values()):
            params["sim"] = sim
        product_ld = _product_jsonld(nav, tags, lexicon)
        if product_ld and jsonld_pages is not None:
            jsonld_pages[f"/nav/{nav_id}/"] = product_ld
        nav_dir.mkdir(parents=True, exist_ok=True)
        (nav_dir / f"{nav_id}.md").write_text(
            front_matter_fn(params) + "\n" + content, encoding="utf-8")
        created += 1
    report["generatedNavPages"] = created
    report["navPagesSkipped"] = skipped


def _rank_views(root: Path, lexicon: dict | None = None) -> dict:
    cards, enrich_stat = _build_cards(root, lexicon)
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


def _write_rank_pages(root: Path, target: Path, report: dict, *,
                      jsonld_pages: dict, front_matter_fn: FrontMatterFn,
                      lexicon: dict | None = None) -> None:
    views = _rank_views(root, lexicon)
    collection_rules.write_pages(root, target, report, views,
                                 jsonld_pages=jsonld_pages, front_matter_fn=front_matter_fn)
    report["enrichedCards"] = views["enrich"]
    report["navImageCount"] = views["imageCount"]
    report["rankSource"] = "local-official-details-no-network"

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
            "title": topic_title, "layout": "topic", "url": f"/topics/{qid}/",
            "description": _seo_description(topic_note, f"{topic_title}的常见问题与核对要点。"),
            **({"seoModified": max(topic_dates)} if topic_dates else {}),
            "topicNote": topic_note, "topicId": qid,
            "articles": [{"id": str(a.get("id")), "title": str(a.get("title") or a.get("id")),
                          "url": f"/articles/{a.get('id')}/",
                          "cardDesc": str(a.get("cardDesc") or "")} for a in matched],
        }
        (topic_dir / f"{qid}.md").write_text(front_matter_fn(params) + "\n", encoding="utf-8")
        created += 1
    report["generatedTopicPages"] = created


def _write_list_meta_runtime(root: Path, report: dict, *, today: str | None = None) -> dict:
    """构建期写列表页统一排序说明：规则文案 + 构建日期 + 6 个榜单入口。

    数据全部派生自 A 类 config/collections.json 与构建日期，模板只做只读展示，
    避免排序说明与真实排序漂移、首页榜单入口出现死链。
    """
    cfg = load_json(root / "config" / "collections.json", {}) or {}
    specs = [s for s in (cfg.get("collections") or []) if isinstance(s, dict) and s.get("slug")]
    rank_links = [{
        "slug": str(s.get("slug") or ""),
        "title": str(s.get("shortTitle") or s.get("title") or s["slug"]),
        "note": str(s.get("tileNote") or ""),
    } for s in specs]
    date = str(today or datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d"))
    doc = {
        "schema": "list-meta-runtime/v1",
        "sortRule": str(cfg.get("listSortRule") or ""),
        "dateLabel": str(cfg.get("listSortDateLabel") or "数据整理日期"),
        "generatedDate": date,
        "rankLinks": rank_links,
    }
    path = root / "data" / "list-meta-runtime.json"
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report["listMetaRuntimeFile"] = str(path.relative_to(root))
    report["listMetaRankLinks"] = len(rank_links)
    return doc


def _write_regions_runtime(root: Path, report: dict, *,
                           lexicon: dict | None = None) -> dict:
    details = ((load_json(root / "data" / "nav-details.json", {}) or {}).get("pages") or [])
    cards, _ = _build_cards(root, lexicon)
    view = regions.build_region_views(cards, details, regions.load_region_config(root),
                                      regions.load_lexicon(root))
    path = root / "data" / "regions-runtime.json"
    path.write_text(json.dumps(view, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report["regionsRuntimeFile"] = str(path.relative_to(root))
    report["regionSummary"] = view["summary"]
    return view


def _write_region_pages(root: Path, target: Path, report: dict, *,
                        jsonld_pages: dict, view: dict | None,
                        cards: list[dict] | None, front_matter_fn: FrontMatterFn) -> None:
    view = view or {}
    provinces = [p for p in (view.get("provinces") or []) if isinstance(p, dict) and p.get("slug")]
    summary = view.get("summary") or {}
    disclaimer = str(summary.get("disclaimer") or "地区口径依据官方详情整理，最终以官方实时审核为准。")
    cards = cards if cards is not None else _build_cards(root)[0]
    card_by_id = {str(c.get("navId") or ""): c for c in cards
                  if isinstance(c, dict) and c.get("navId")}
    region_dir = target / "regions"
    created = 0
    material_created = 0
    for prov in provinces:
        available_ids = [regions._card_ref_id(x) for x in (prov.get("available") or [])]
        city_limited = [c for c in (prov.get("cityLimited") or []) if isinstance(c, dict)]
        blocked_ids = [regions._card_ref_id(x) for x in (prov.get("blocked") or [])]
        if not available_ids and not city_limited and not blocked_ids:
            continue
        slug = str(prov["slug"])
        region_short = str(prov.get("short") or prov.get("name") or slug)
        region_title = f"{region_short}可办理套餐"
        # 地区创作素材：仅取全省可办理条目，最多 compareTopN 张；
        # 部分城市与明确不办不进素材，避免创作时误写成可办理推荐。
        material_copy = ""
        if available_ids:
            mat_cfg = load_json(root / "config" / "material-pack.json", {}) or {}
            mat_n = max(1, int(mat_cfg.get("compareTopN") or 10))
            scene = build_scene_for_nav_ids(
                root, available_ids[:mat_n], scope="compare",
                title=f"{region_short}可办理套餐创作素材")
            material_copy = str(scene.get("copyText") or "")
        if material_copy:
            material_created += 1
        params = {
            "title": region_title, "layout": "region", "url": f"/regions/{slug}/",
            "description": _seo_description(
                disclaimer, f"{region_title}：按官方详情整理的可办理范围与限制。"),
            "materialCopy": material_copy,
            "regionName": str(prov.get("name") or ""),
            "regionShort": str(prov.get("short") or prov.get("name") or ""),
            "regionSlug": slug, "regionNote": disclaimer,
            "regionAvailable": available_ids, "regionCityLimited": city_limited,
            "regionBlocked": blocked_ids,
            "regionPartial": [str(x) for x in (prov.get("partial") or [])],
            "availableCount": len(available_ids),
            "cityLimitedCount": len(city_limited), "blockedCount": len(blocked_ids),
        }
        jsonld_items = [card_by_id[i] for i in available_ids if i in card_by_id]
        region_ld = _item_list_jsonld(jsonld_items, _site_base_url(root))
        if region_ld and jsonld_pages is not None:
            jsonld_pages[f"/regions/{slug}/"] = region_ld
        region_dir.mkdir(parents=True, exist_ok=True)
        (region_dir / f"{slug}.md").write_text(front_matter_fn(params) + "\n", encoding="utf-8")
        created += 1
    report["generatedRegionPages"] = created
    report["regionMaterialCount"] = material_created


def _write_nav_cards_runtime(root: Path, report: dict, cards: list[dict]) -> None:
    path = root / "data" / "nav-cards-runtime.json"
    # Hugo 只读模板消费字段：operator 被 list.html 分组依赖，keyFacts/spec 被
    # 榜单与事实门禁读取，都必须保留；tags 是构建期中间字段，不进运行时产物。
    # 紧凑序列化：Hugo 不依赖缩进，去掉 indent 空白可省约一半体积。
    slim = [{k: v for k, v in card.items() if k != "tags"}
            for card in cards]
    path.write_text(json.dumps({"schema": "nav-cards-runtime/v1", "items": slim},
                               ensure_ascii=False, separators=(",", ":")) + "\n",
                    encoding="utf-8")
    report["navCardsRuntimeFile"] = str(path.relative_to(root))
    report["navCardCount"] = len(cards)


# ---------------------------------------------------------------- home & collection

def _load_home_config(root: Path) -> dict:
    return load_json(root / "config" / "home.json", {}) or {}


def _home_views(root: Path, cards: list[dict]) -> dict:
    """首页运营商分组精选视图。

    只保留 config/home.json 声明的运营商；cards 已由 _build_cards 按性价比降序
    排好，分桶保序后直接取前 featuredPerOperator 条。operator 为空的条目不进
    首页，只在合集页「未分类」分组展示，不编造运营商。
    """
    cfg = _load_home_config(root)
    limit = max(0, int(cfg.get("featuredPerOperator") or 12))
    ops = [o for o in (cfg.get("operators") or []) if isinstance(o, dict) and o.get("name")]
    names = [str(o["name"]) for o in ops]
    slug_map = {str(o["name"]): str(o.get("slug") or "") for o in ops}
    collection_url = str(cfg.get("collectionUrl") or "/collections/all/")
    unc_cfg = cfg.get("unclassified") or {}
    unc_name = str(unc_cfg.get("name") or "未分类")
    unc_slug = str(unc_cfg.get("slug") or "unclassified")

    buckets: dict[str, list[dict]] = {name: [] for name in names}
    unclassified: list[dict] = []
    for card in cards:
        if str(card.get("operator") or "") in buckets:
            buckets[str(card["operator"])].append(card)
        else:
            unclassified.append(card)

    groups = []
    for name in names:
        # cards 已由 _build_cards 按性价比降序排好，分桶保序；这里直接取前 N，
        # 不再按 keyFacts 条数重排，确保首页精选与各列表页口径一致。
        ranked = buckets[name]
        slug = slug_map.get(name, "")
        groups.append({
            "operator": name, "slug": slug, "total": len(ranked),
            "featured": ranked[:limit],
            "collectionUrl": f"{collection_url}#group-{slug}",
        })
    return {
        "schema": "home-runtime/v1", "groups": groups,
        "unclassified": {"name": unc_name, "slug": unc_slug,
                         "count": len(unclassified), "items": unclassified},
        "total": len(cards),
        "featuredTotal": sum(len(g["featured"]) for g in groups),
    }


def _write_home_runtime(root: Path, report: dict, cards: list[dict]) -> dict:
    view = _home_views(root, cards)
    path = root / "data" / "home-runtime.json"
    path.write_text(json.dumps(view, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report["homeRuntimeFile"] = str(path.relative_to(root))
    report["homeGroups"] = len(view["groups"])
    report["homeFeaturedCount"] = view["featuredTotal"]
    report["homeUnclassifiedCount"] = view["unclassified"]["count"]
    return view


def _write_collection_pages(root: Path, target: Path, report: dict, *,
                            cards: list[dict], front_matter_fn: FrontMatterFn,
                            home: dict | None = None,
                            jsonld_pages: dict[str, dict] | None = None) -> None:
    """生成合集总页 + 每个运营商独立页（含未分类），复刻地区页一 slug 一页模式。

    总页每组只保留 Top N 卡片并给组内入口；独立页保留本组全量卡片。顶部导航同样指向独立页。
    """
    view = home or _home_views(root, cards)
    cfg = _load_home_config(root)
    collection_url = str(cfg.get("collectionUrl") or "/collections/all/")
    collection_base = collection_url.rstrip("/").rsplit("/", 1)[0] or ""
    try:
        top_n = max(1, int(cfg.get("collectionGroupTopN") or 6))
    except (TypeError, ValueError):
        top_n = 6
    known = {str(g["operator"]) for g in view["groups"]}
    groups = []
    for g in view["groups"]:
        op = str(g["operator"])
        src = [c for c in cards if str(c.get("operator") or "") == op]
        groups.append({"operator": op, "slug": str(g.get("slug") or ""),
                       "count": len(src), "items": src})
    unc = view["unclassified"]
    unc_name = str(unc["name"])
    unc_src = [c for c in cards if str(c.get("operator") or "") not in known]
    groups.append({"operator": unc_name, "slug": str(unc["slug"]),
                   "count": len(unc_src), "items": unc_src})

    # 顶部导航：每个分组指向自己的独立页；URL 由 collectionUrl 的父路径派生。
    operator_nav = []
    for g in groups:
        slug = str(g.get("slug") or "")
        if not slug:
            continue
        page_url = f"{collection_base}/{slug}/" if collection_base else f"/{slug}/"
        operator_nav.append({"operator": g["operator"], "slug": slug,
                             "url": page_url, "count": g["count"]})

    coll_dir = target / "collections"
    coll_dir.mkdir(parents=True, exist_ok=True)
    base_url = _site_base_url(root)

    # 总页：每组 Top N + 组内独立页入口，避免一次铺全量卡片。
    all_groups = []
    for g in groups:
        slug = str(g.get("slug") or "")
        shown = list(g["items"][:top_n])
        more_url = ""
        if slug and g["count"] > len(shown):
            more_url = f"{collection_base}/{slug}/" if collection_base else f"/{slug}/"
        all_groups.append({"operator": g["operator"], "slug": slug,
                           "count": g["count"], "items": shown,
                           "moreUrl": more_url})

    all_slug = collection_url.strip("/").split("/")[-1] or "all"
    all_params = {
        "title": "全部条目合集",
        "layout": "collections",
        "url": collection_url,
        "description": "按运营商分组列出每组精选条目，完整列表见运营商独立页；资费以官方实时页面为准。",
        "groups": all_groups,
        "operatorNav": operator_nav,
        "currentSlug": "",
        "total": len(cards),
    }
    (coll_dir / f"{all_slug}.md").write_text(
        front_matter_fn(all_params) + "\n", encoding="utf-8")
    all_ld = _item_list_jsonld(cards, base_url)
    if all_ld and jsonld_pages is not None:
        jsonld_pages[collection_url] = all_ld

    # 独立页：一组一页，独立标题/面包屑/JSON-LD，只渲染本组卡片。
    created = 1
    for entry in operator_nav:
        g = next(x for x in groups if str(x.get("slug")) == entry["slug"])
        op = str(g["operator"])
        title = f"{op}条目合集" if op == unc_name else f"{op}套餐合集"
        params = {
            "title": title,
            "layout": "collections",
            "url": entry["url"],
            "description": _seo_description(
                "", f"{title}：按官方详情核对的{op}套餐，资费以官方实时页面为准。"),
            "groups": [g],
            "operatorNav": operator_nav,
            "currentSlug": entry["slug"],
            "total": g["count"],
        }
        page_ld = _item_list_jsonld(g["items"], base_url)
        if page_ld and jsonld_pages is not None:
            jsonld_pages[entry["url"]] = page_ld
        (coll_dir / f"{entry['slug']}.md").write_text(
            front_matter_fn(params) + "\n", encoding="utf-8")
        created += 1

    report["generatedCollectionPages"] = created
    report["generatedOperatorPages"] = created - 1
    report["collectionGroups"] = len(groups)


# ---------------------------------------------------------------- 品类装配

class FlowcardVertical(Vertical):
    """流量卡导购品类：按构建期统一卡片视图渲染 nav/榜单/地区。"""

    name = "flowcard"

    def render(self, root: Path, target: Path, report: dict, *,
               jsonld_pages: dict[str, dict], front_matter_fn: FrontMatterFn) -> None:
        lexicon = load_lexicon(root)
        lex_api = (lexicon or {}).get("apiNav") or {}
        stats = _ledger_stats(root, lexicon)
        report["ledgerStats"] = stats
        ledger_path = root / "data" / "ledger-runtime.json"
        ledger_path.write_text(json.dumps(stats, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
        report["ledgerRuntimeFile"] = str(ledger_path.relative_to(root))

        cards, _ = _build_cards(root, lexicon)
        _write_nav_cards_runtime(root, report, cards)
        home = _write_home_runtime(root, report, cards)
        _write_collection_pages(root, target, report, cards=cards,
                                front_matter_fn=front_matter_fn, home=home,
                                jsonld_pages=jsonld_pages)
        _write_nav_pages(root, target, report, jsonld_pages=jsonld_pages, cards=cards,
                         front_matter_fn=front_matter_fn, lexicon=lexicon)
        _write_rank_pages(root, target, report, jsonld_pages=jsonld_pages,
                          front_matter_fn=front_matter_fn, lexicon=lexicon)
        _write_list_meta_runtime(root, report)
        view = _write_regions_runtime(root, report, lexicon=lexicon)
        _write_region_pages(root, target, report, jsonld_pages=jsonld_pages,
                            view=view, cards=cards, front_matter_fn=front_matter_fn)

    def prune_stale_outputs(self, root: Path, destination: Path, report: dict) -> None:
        cfg = regions.load_region_config(root)
        valid = {str(p.get("slug")) for p in (cfg.get("provinces") or []) if p.get("slug")}
        out_regions = destination / "regions"
        if not out_regions.is_dir():
            return
        removed: list[str] = []
        for child in sorted(out_regions.iterdir()):
            if child.is_dir() and child.name not in valid:
                shutil.rmtree(child)
                removed.append(child.name)
        if removed:
            report["prunedRegionOutputs"] = removed


VERTICAL_CLASS = FlowcardVertical


# 测试可达的纯函数（保持与 build_site 原实现同签名）
__all__ = [
    "VERTICAL_CLASS", "FlowcardVertical", "_body_to_spec_md", "_related_nav_views",
    "_product_jsonld", "_spec_facts", "_spec_facts_from_view", "_dedupe_facts",
    "_detail_flow_facts", "_order_facts",
    "_price_fact", "_call_fact", "_sim_view", "_build_cards", "_rank_views",
    "_load_home_config", "_home_views", "_write_home_runtime", "_write_collection_pages",
    "_ledger_stats", "_write_list_meta_runtime", "_item_list_jsonld", "_site_base_url", "_seo_date",
    "_seo_description", "_as_id_list", "_load_image_map",
    "_FACT_ORDER", "_SIM_CHIP_TONES", "_SIM_METRICS",
]
