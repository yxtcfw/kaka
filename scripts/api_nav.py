"""推广商品 API 采集（Python 移植自旧仓 api-nav.js）。

纪律：I/O 全注入（http_fn / sleep），默认零真实网络；营销话术 words/keywords 隔离、
永不落盘；翻页失败显式记 errors 并返回已抓部分，绝不伪造数据。
输出 nav 条目按 productID/url 幂等去重，人工条目（无 productId）永不覆盖。
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

SCRIPTS = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree.store import load_json, atomic_write_json  # noqa: E402

# 判重键只剔除统计类归因参数；promoUrl 的 tk/pro 必须保留——
# tk 为推广位（全站相同）、pro 为商品 id，去掉会把不同商品误判为重复。
_TRACKING_KEYS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
                  "spm", "from", "ref"}


def url_key(raw: str) -> str:
    """归一化 URL：去归因参数、去 www、去 fragment，用于判重。"""
    try:
        parts = urllib.parse.urlsplit(str(raw or ""))
    except ValueError:
        return str(raw or "")
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    kept = [(k, v) for k, v in query if k.lower() not in _TRACKING_KEYS]
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/") or "/"
    return f"{host}{path}?{urllib.parse.urlencode(sorted(kept))}" if kept else f"{host}{path}"


def product_id_from_url(raw: str) -> str | None:
    """从推广链接的 pro 查询参数恢复商品 id（v3 不再单独存 productId）。"""
    try:
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(str(raw or "")).query,
                                            keep_blank_values=True))
    except ValueError:
        return None
    return str(query.get("pro") or "").strip() or None

DEFAULT_CONFIG: dict[str, Any] = {
    "schema": "api-nav/v1",
    "enabled": True,
    "endpoint": "",
    "id": "",
    "query": {},
    "page": {"start": 1, "maxPages": 4, "perPage": 20, "rateRps": 0, "timeoutMs": 15000},
    "maxItems": 0,
    "dedupeBy": "productID",
    "categoryByIsp": {},
    "defaultCategory": "资费套餐",
    "cardDescMax": 60,
    "rel": "sponsored nofollow noopener",
    "hasContent": False,
}


def build_url(cfg: dict, page: int) -> str:
    q: list[tuple[str, str]] = [("Id", str(cfg.get("id") or ""))]
    for key, value in (cfg.get("query") or {}).items():
        q.append((str(key), str(value)))
    paging = cfg.get("page") or {}
    q.append(("page", str(page)))
    q.append(("limit", str(paging.get("perPage") or 20)))
    return f"{cfg.get('endpoint', '')}?{urllib.parse.urlencode(q)}"


def make_network_http():
    """真实 HTTP GET 工厂：仅在显式 network=True 时由 CLI 构造。"""

    def http_fn(url: str, timeout_ms: int = 15000) -> dict:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=max(1, timeout_ms / 1000)) as resp:
            return {"status": resp.status, "text": resp.read().decode("utf-8", "replace")}

    return http_fn


def fetch_all(cfg: dict, *, http_fn: Callable | None = None,
              sleep_fn: Callable | None = None, network: bool = False) -> dict:
    """翻页拉取；http_fn 注入时零网络，否则仅 network=True 才用真实请求。"""
    if http_fn is None and not network:
        return {"items": [], "meta": {"count": None, "fetched": 0, "pages": 0,
                                      "errors": ["未注入 http_fn 且 network 未启用"]}}
    http = http_fn or make_network_http()
    sleep = sleep_fn or (lambda ms: time.sleep(ms / 1000))
    paging = cfg.get("page") or {}
    max_pages = int(paging.get("maxPages") or 4)
    start = int(paging.get("start") or 1)
    timeout = int(paging.get("timeoutMs") or 15000)
    rate_rps = float(paging.get("rateRps") or 0)
    max_items = int(cfg.get("maxItems") or 0)

    items: list[dict] = []
    errors: list[str] = []
    count = None
    for page in range(start, start + max_pages):
        if rate_rps > 0 and page > start:
            sleep(int(1000 / rate_rps))
        try:
            res = http(build_url(cfg, page), timeout) or {}
            status = int(res.get("status") or 0)
            text = str(res.get("text") or "")
        except Exception as exc:
            errors.append(f"page={page} {type(exc).__name__}")
            continue
        if status != 200 or not text:
            errors.append(f"page={page} status={status} empty={not text}")
            continue
        try:
            doc = json.loads(text)
        except (ValueError, TypeError):
            errors.append(f"page={page} JSON 解析失败")
            continue
        if int(doc.get("code") or 0) != 0:
            errors.append(f"page={page} code={doc.get('code')}")
            continue
        if count is None:
            count = doc.get("count")
        batch = doc.get("data") if isinstance(doc.get("data"), list) else []
        if not batch:
            break
        for item in batch:
            items.append(item)
            if max_items > 0 and len(items) >= max_items:
                break
        if max_items > 0 and len(items) >= max_items:
            break
    return {"items": items, "meta": {"count": count, "fetched": len(items),
                                     "pages": max_pages, "errors": errors}}


def _clamp_desc(text: str, max_chars: int) -> str:
    chars = list(str(text or ""))
    return "".join(chars[:max_chars]) if len(chars) > max_chars else "".join(chars)


def desc_from_product(product: dict, max_chars: int = 60) -> str:
    """客观参数 → cardDesc；words/keywords 营销话术绝不入内。

    字段优先级：运营商/套餐 → 流量/通话 → 年龄/选号/照片。超出 max_chars
    时尾部字段先被截掉，核心资费参数必然保留。
    """
    isp = str(product.get("isp") or "").strip()
    taocan = str(product.get("taocan") or "").strip()
    price = str(product.get("nowPrice") if product.get("nowPrice") is not None
                else (product.get("oldPrice") if product.get("oldPrice") is not None else ""))
    general = str(product.get("tyLiuliang")) if product.get("tyLiuliang") is not None else ""
    talk = str(product.get("tonghua")) if product.get("tonghua") is not None else ""
    parts = []
    if isp:
        parts.append(isp)
    if taocan:
        parts.append(taocan)
    elif price:
        parts.append(f"{price}元档")
    detail = []
    if general:
        detail.append(f"通用{general}G")
    if talk and talk != "0":
        detail.append(f"通话{talk}分钟")
    age1, age2 = product.get("age1"), product.get("age2")
    if age1 is not None or age2 is not None:
        age = "-".join(str(x) for x in (age1, age2) if x is not None)
        if age:
            detail.append(f"年龄{age}岁")
    if str(product.get("isSelectNum") or "").strip() == "支持选号":
        detail.append("可选号")
    if str(product.get("isPhotos") or "").strip() == "需传照片":
        detail.append("需照片")
    base = " ".join(parts) + ("，" + "·".join(detail) if detail else "")
    return _clamp_desc(base or "运营商产品目录参数页", max_chars)


# 详情正文标签 → 结构化值（只在官方转录正文里取，不编造、不截断语义）
_DETAIL_LABELS = {
    "合约期限": "contractPeriod",
    "禁发地区": "noCitys",
    "年龄要求": "ages",
    "配送方式": "expressMeth",
    "激活方式": "actMeth",
}


def facts_from_detail_body(body: str) -> dict:
    """从 product_detail.py 转录的正文解析客观字段。

    详情正文是官方 API 的逐字转录；这里只做「标签：值」行解析，
    不生成新数字、不推断缺失值，缺字段返回空字符串。
    """
    result = {key: "" for key in _DETAIL_LABELS.values()}
    for line in str(body or "").splitlines():
        text = line.strip()
        if "：" not in text:
            continue
        label, value = text.split("：", 1)
        key = _DETAIL_LABELS.get(label.strip())
        if key and value.strip() and not result[key]:
            result[key] = value.strip()
    return result


# 以下口径不是「禁发名单」：白名单语义（仅发某地 / 发货范围）与模糊口径（以审核为准）。
# 把它们按逗号计数会伪造禁发地数，导致地区专属卡误入禁区最少榜。
# 白名单词与 scripts/regions.py 的 allowKeywords 内置默认保持一致，避免两条链路口径漂移；
# 「发货地区:郑州市区…」这类把可办范围写进禁发字段的官方转录必须判为 0 禁发地。
_NON_DENYLIST_MARKERS = (
    "仅发", "仅限", "仅支持", "仅可", "可办理",
    "发货地区", "发货范围", "发货区域", "可发地区",
    "以运营商审核为准", "以实际审核为准", "以审核为准", "详询运营商", "以官方为准",
)


def excluded_region_count(no_citys: str) -> int:
    """禁发地区字符串（中英文逗号分隔）→ 地区数；空值/白名单/模糊口径返回 0，不估算。"""
    text = str(no_citys or "").strip()
    if not text:
        return 0
    if any(marker in text for marker in _NON_DENYLIST_MARKERS):
        return 0
    return len([x for x in re.split(r"[,，]", text) if x.strip()])


# 卡片关键信息顺序：先看办理门槛（合约/期限/禁发），再看办理条件与履约方式。
_KEY_FACT_ORDER = (
    ("contractPeriod", "合约", False),
    ("noCitys", "禁发", True),
    ("ages", "年龄", False),
    ("expressMeth", "配送", False),
    ("actMeth", "激活", False),
)

# 只认官方正文里两种明确的变价句式；「每月返10元」「叠加10元减免包」不算。
_TERM_RE = re.compile(r"(?:第\s*(\d+)\s*个月起|次月起)\s*(\d+(?:\.\d+)?)\s*元")


def current_price_from_tags(tags: list[str]) -> str | None:
    """列表 tags 的当前月租（NN元/月）；只认精确格式，缺失返回 None。"""
    for tag in tags or []:
        m = re.match(r"^(\d+(?:\.\d+)?)元/月$", str(tag).strip())
        if m:
            return m.group(1)
    return None


def term_fact_from_detail(body: str, current_price: str | None = None,
                          *, max_chars: int = 20) -> dict | None:
    """官方转录正文 → 期限提示：只取两种句式，不推断数字、不补空标签。

    - 句式仅限「第N个月起M元」「次月起M元」。
    - 多处匹配按出现顺序，取第一条与当前月租不同的金额；同价不算变价。
    - 返回值最多 max_chars 字；完整原文仍在详情页。
    """
    base = None
    if current_price not in (None, ""):
        try:
            base = float(current_price)
        except (TypeError, ValueError):
            base = None
    for match in _TERM_RE.finditer(str(body or "")):
        amount = match.group(2)
        if base is not None:
            try:
                if abs(float(amount) - base) < 1e-9:
                    continue
            except ValueError:
                continue
        raw = match.group(0).strip()
        value = raw if len(raw) <= max_chars else raw[:max_chars] + "…"
        return {"label": "期限", "value": value}
    return None


def key_facts_from_detail(body: str, *, max_items: int = 6,
                          max_chars: int = 14,
                          current_price: str | None = None) -> list[dict]:
    """官方转录正文 → 卡片关键信息标签：只取已有值，不推断、不编造。

    禁发地区只显示地区数（完整名单留在详情页）；期限只认两种变价句式且同价不显示；
    其余字段超长截断并加省略号，原文仍完整保存在详情正文。
    """
    if max_items < 1:
        return []
    term = term_fact_from_detail(body, current_price)
    facts = facts_from_detail_body(body)
    out: list[dict] = []
    limit = max_items - 1 if term else max_items
    for key, label, as_count in _KEY_FACT_ORDER:
        raw = str(facts.get(key) or "").strip()
        if not raw:
            continue
        if as_count:
            count = excluded_region_count(raw)
            if not count:
                continue
            value = f"{count}地"
        else:
            value = raw if len(raw) <= max_chars else raw[:max_chars] + "…"
        out.append({"label": label, "value": value})
        if len(out) >= limit:
            break
    if term:
        index = next((i + 1 for i, fact in enumerate(out) if fact["label"] == "合约"), 0)
        out.insert(index, term)
    return out


def enrich_nav_items(items: list[dict], details_pages: list[dict],
                     *, card_desc_max: int = 60, append_labels: bool = True) -> dict:
    """把详情转录的客观字段补进 nav 卡片（追加标签、必要时补写 summary）。

    - 只补详情正文已有的值；不覆盖人工条目、不写营销话术。
    - append_labels=False 时只统计不改写（卡片已有结构化关键信息行，避免重复）。
    - 返回新增统计，便于报告留痕。
    """
    by_nav = {}
    for page in details_pages or []:
        if isinstance(page, dict) and page.get("navId") and str(page.get("body") or "").strip():
            by_nav[str(page["navId"])] = str(page["body"])
    enriched = {"contractPeriod": 0, "noCitys": 0}
    for nav in items or []:
        if not isinstance(nav, dict) or not str(nav.get("navId") or "").startswith("api-"):
            continue  # 人工条目永不改写
        body = by_nav.get(str(nav["navId"]))
        if not body:
            continue
        facts = facts_from_detail_body(body)
        tags = [str(t) for t in (nav.get("tags") or []) if str(t).strip()]
        added = []
        contract = facts.get("contractPeriod") or ""
        if contract and not any("合约" in t for t in tags):
            label = contract if "长期" in contract else f"{contract}合约"
            added.append(label[:20])
            enriched["contractPeriod"] += 1
        count = excluded_region_count(facts.get("noCitys") or "")
        if count and not any("禁发" in t for t in tags):
            added.append(f"禁发{count}地")
            enriched["noCitys"] += 1
        if added and append_labels:
            nav["tags"] = tags + added
            summary = str(nav.get("summary") or "")
            if "以官方" not in summary:
                extra = "，".join(added)
                room = int(card_desc_max or 60) - len(summary)
                if room >= 8:
                    nav["summary"] = _clamp_desc(summary + "，" + extra, int(card_desc_max or 60))
    return enriched


def map_product(product: dict, cfg: dict | None = None) -> dict | None:
    """单条商品 → nav 条目（含 _marketing 内部字段，落盘前由 dedupe 剔除）。"""
    cfg = cfg or {}
    share_url = str(product.get("shareUrl") or "").strip()
    if not share_url:
        return None
    isp = str(product.get("isp") or "").strip()
    pid = product.get("productID")
    if pid is None:
        pid = product.get("productIDStr", product.get("id"))
    category_map = cfg.get("categoryByIsp") or {}
    category = category_map.get(isp) or cfg.get("defaultCategory") or "资费套餐"
    title = (str(product.get("name") or "").strip()
             or f"{isp} {product.get('taocan') or ''}".strip() or "运营商套餐")
    specs: dict[str, str] = {}

    def add(key: str, value: Any):
        text = str(value if value is not None else "").strip()
        if text:
            specs[key] = text

    def add_nonzero(key: str, value: Any):
        if str(value if value is not None else "").strip() != "0":
            add(key, value)

    add("taocan", product.get("taocan"))
    add("nowPrice", product.get("nowPrice"))
    add("oldPrice", product.get("oldPrice"))
    add_nonzero("tyLiuliang", product.get("tyLiuliang"))
    add_nonzero("dxLiuliang", product.get("dxLiuliang"))
    add_nonzero("tonghua", product.get("tonghua"))
    add("priceUnitStr", product.get("priceUnitStr"))
    add("isSelectNum", product.get("isSelectNum"))
    add("isPhotos", product.get("isPhotos"))
    if product.get("age1") is not None or product.get("age2") is not None:
        specs["age"] = "-".join(str(x) for x in (product.get("age1"), product.get("age2"))
                                if x is not None)
    if product.get("sales") is not None:
        specs["sales"] = str(product.get("sales"))
    # v3 六字段：规格从 specs 拼成可读标签，tags[0] 为主分类。
    tags: list[str] = [category]
    if isp:
        tags.append(isp)
    spec_formats = {"nowPrice": "{v}元/月", "tyLiuliang": "{v}G通用",
                    "dxLiuliang": "{v}G定向", "tonghua": "{v}分钟"}
    spec_exclude = {"oldPrice", "priceUnitStr", "isSelectNum", "isPhotos",
                    "age", "sales", "taocan", "dxLiuliang"}
    for key, value in specs.items():
        if key in spec_exclude:
            continue
        fmt = spec_formats.get(key)
        label = fmt.replace("{v}", value) if fmt else f"{key}: {value}"
        if label not in tags:
            tags.append(label)
    return {
        "navId": f"api-{pid if pid is not None else len(share_url)}",
        "title": title,
        "summary": desc_from_product(product, int(cfg.get("cardDescMax") or 60)),
        "url": share_url,
        "tags": tags,
        "_marketing": {"words": product.get("words") or "", "keywords": product.get("keywords") or []},
    }


def dedupe_products(raw_items: list[dict], cfg: dict | None = None) -> dict:
    """按 url 的 pro 参数（缺失退化 urlKey）去重，并剔除 _marketing 营销话术。"""
    cfg = cfg or {}
    seen: set[str] = set()
    items: list[dict] = []
    duplicates = 0
    for product in raw_items or []:
        mapped = map_product(product, cfg)
        if not mapped:
            duplicates += 1
            continue
        pid = product_id_from_url(mapped["url"])
        key = f"pid:{pid}" if pid else f"url:{url_key(mapped['url'])}"
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        clean = {k: v for k, v in mapped.items() if k != "_marketing"}
        items.append(clean)
    return {"items": items, "duplicates": duplicates}


def merge_nav(existing: list[dict], fresh: list[dict]) -> dict:
    """幂等合并：按 url 的 pro 参数 / url 判重，已存在的不覆盖。"""
    seen_pid: set[str] = set()
    seen_url: set[str] = set()
    for item in existing:
        pid = product_id_from_url(str(item.get("url") or ""))
        if pid:
            seen_pid.add(pid)
        seen_url.add(url_key(str(item.get("url") or "")))
    added: list[dict] = []
    skipped = {"duplicate": 0, "noUrl": 0}
    for item in fresh:
        url = str(item.get("url") or "")
        if not url:
            skipped["noUrl"] += 1
            continue
        pid = product_id_from_url(url)
        ukey = url_key(url)
        if (pid and pid in seen_pid) or ukey in seen_url:
            skipped["duplicate"] += 1
            continue
        if pid:
            seen_pid.add(pid)
        seen_url.add(ukey)
        added.append(item)
    return {"items": list(existing) + added, "added": added, "skipped": skipped}


def run_sync(root: Path | str, *, http_fn: Callable | None = None,
             sleep_fn: Callable | None = None, network: bool = False,
             dry_run: bool = True) -> dict:
    """采集 → 映射去重 → 合并 navlinks；默认 dry-run 零写盘。"""
    root = Path(root)
    cfg = dict(DEFAULT_CONFIG, **(load_json(root / "config" / "api-nav.json", {}) or {}))
    if cfg.get("enabled") is False:
        return {"stage": "sync-api-nav", "skipped": True, "reason": "config enabled=false"}

    fetched = fetch_all(cfg, http_fn=http_fn, sleep_fn=sleep_fn, network=network)
    deduped = dedupe_products(fetched["items"], cfg)
    nav_path = root / "data" / "navlinks.json"
    current = load_json(nav_path, {}) or {}
    merged = merge_nav(list(current.get("items") or []), deduped["items"])

    report = {
        "stage": "sync-api-nav",
        "fetched": fetched["meta"]["fetched"],
        "apiCount": fetched["meta"]["count"],
        "apiErrors": fetched["meta"]["errors"],
        "duplicates": deduped["duplicates"],
        "added": len(merged["added"]),
        "skipped": merged["skipped"],
        "total": len(merged["items"]),
        "degraded": bool(fetched["meta"]["errors"]) and fetched["meta"]["fetched"] == 0,
        "dryRun": dry_run,
    }
    if not dry_run and merged["added"]:
        next_doc = dict(current)
        next_doc["items"] = merged["items"]
        atomic_write_json(nav_path, next_doc)
        report["wrote"] = True
    else:
        report["wrote"] = False
    return report


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="推广商品 API → nav（默认 dry-run 零写盘、零网络）")
    parser.add_argument("--root", default=str(REPO_ROOT), help="实例仓根目录")
    parser.add_argument("--apply", action="store_true", help="实际写盘（默认只报告不写）")
    parser.add_argument("--network", action="store_true", help="启用真实请求（默认零网络）")
    args = parser.parse_args(argv)

    # 默认 dry-run（零写盘）；仅显式 --apply 才落盘。
    report = run_sync(args.root, network=args.network, dry_run=not args.apply)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
