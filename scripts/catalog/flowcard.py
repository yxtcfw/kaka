"""流量卡推广商品目录源：单条商品 API + 官方详情 API（移植自 api_nav/product_detail）。

本模块是「品类 + 平台」垂直实现，不是通用骨架逻辑。换品类/换平台时新增同级模块，
在 config/catalog-sources.json 注册即可，不改 sync_catalog / build_site。

纪律：I/O 全注入（http_fn/post_fn/sleep_fn），默认零网络；营销话术 words/keywords
隔离、永不落盘；详情正文逐字转录，不截断、不编造数字；失败显式留痕。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree.store import load_json, atomic_write_json  # noqa: E402

from .base import CatalogSource  # noqa: E402

# ---------------------------------------------------------------- 通用纯函数

_TRACKING_KEYS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
                  "spm", "from", "ref"}


def url_key(raw: str) -> str:
    """归一化 URL：去归因参数、去 www，保路径与业务参数（含 hash 路由内商品 ID），用于判重。

    hash 路由 SPA 的商品 ID 在 fragment 的 query 里（如 /#/pages/detail/index?goods_id=6409）。
    旧实现整体丢 fragment 会把同域不同商品归一成一个键；现将 fragment query 并入同一
    过滤流程。无 fragment 的普通 URL 行为不变。
    """
    try:
        parts = urllib.parse.urlsplit(str(raw or ""))
    except ValueError:
        return str(raw or "")
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    frag = str(parts.fragment or "")
    if "?" in frag:
        query.extend(urllib.parse.parse_qsl(frag.split("?", 1)[1], keep_blank_values=True))
    kept = [(k, v) for k, v in query if k.lower() not in _TRACKING_KEYS]
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/") or "/"
    return f"{host}{path}?{urllib.parse.urlencode(sorted(kept))}" if kept else f"{host}{path}"


def product_id_from_url(raw: str) -> str | None:
    """从推广链接的 pro 查询参数恢复商品 id。"""
    try:
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(str(raw or "")).query,
                                            keep_blank_values=True))
    except ValueError:
        return None
    return str(query.get("pro") or "").strip() or None


def parse_promo_params(raw: str) -> tuple[str, str]:
    """从 promoUrl 解析 tk（推广位）/ pro（商品 id）。"""
    try:
        parts = urllib.parse.urlsplit(str(raw or ""))
        query = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
        return query.get("tk", ""), query.get("pro", "")
    except ValueError:
        return "", ""


def html_to_text(html: Any) -> str:
    """HTML 纯文本化：保留全部文字，只做标签剥离与实体还原、空行压缩。"""
    text = str(html if html is not None else "")
    text = re.sub(r"<br\s*/?\s*>", "\n", text, flags=re.I)
    text = re.sub(r"</(p|div|li|h[1-6]|tr)>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]*>", "", text)
    for entity, char in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
                         ("&quot;", '"')):
        text = text.replace(entity, char)
    text = re.sub(r"&#39;|&apos;", "'", text)
    text = re.sub(r"&#(\d+);", lambda m: chr(int(m.group(1))), text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _clamp_desc(text: str, max_chars: int) -> str:
    chars = list(str(text or ""))
    return "".join(chars[:max_chars]) if len(chars) > max_chars else "".join(chars)


# ---------------------------------------------------------------- 平台常量（词表优先，内置兜底）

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

# 客观字段 → 正文标签（与旧仓 buildDetailText 一致，顺序即正文顺序）
_SECTIONS = [
    ("套餐名称", ("pack", "name")),
    ("套餐资费", ("pack", "packageDetail")),
    ("优惠说明", ("pack", "offerDetail")),
    ("配送方式", ("pack", "expressMeth")),
    ("激活方式", ("pack", "actMeth")),
    ("首充要求", ("pack", "rechargeLink")),
    ("年龄要求", ("pack", "ages")),
    ("合约期限", ("pack", "contractPeriod")),
    ("禁发地区", ("pack", "noCitys")),
    ("适用范围", ("pack", "range")),
    ("活动流量", ("pack", "actFlow")),
    ("销户方式", ("pack", "offMeth")),
    ("网络制式", ("pack", "fgSup")),
    ("产品名称", ("pud", "productName")),
    ("资费套餐", ("pud", "taocan")),
    ("通用流量", ("pud", "tyLiuliang")),
    ("定向流量", ("pud", "dxLiuliang")),
    ("通话时长", ("pud", "tonghua")),
]

_DETAIL_LABELS = {
    "合约期限": "contractPeriod",
    "禁发地区": "noCitys",
    "年龄要求": "ages",
    "配送方式": "expressMeth",
    "激活方式": "actMeth",
}

_NON_DENYLIST_MARKERS = (
    "仅发", "仅限", "仅支持", "仅可", "可办理",
    "发货地区", "发货范围", "发货区域", "可发地区",
    "以运营商审核为准", "以实际审核为准", "以审核为准", "详询运营商", "以官方为准",
)

_KEY_FACT_ORDER = (
    ("contractPeriod", "合约", False),
    ("noCitys", "禁发", True),
    ("ages", "年龄", False),
    ("expressMeth", "配送", False),
    ("actMeth", "激活", False),
)

_TERM_RE = re.compile(r"(?:第\s*(\d+)\s*个月起|次月起)\s*(\d+(?:\.\d+)?)\s*元")

# 列表 spec 标签格式：runtime 数据契约，与词表 cardDesc 模板占位不同（{v} vs {value}）。
_SPEC_FORMATS = {
    "nowPrice": "{v}元/月",
    "tyLiuliang": "{v}G通用",
    "dxLiuliang": "{v}G定向",
    "tonghua": "{v}分钟",
}


# ---------------------------------------------------------------- 词表注入（config/lexicon.json）

def load_lexicon(root: Any) -> dict:
    """读领域词表；缺失/非法返回空结构，调用方按内置兜底处理。"""
    return load_json(Path(root) / "config" / "lexicon.json", {}) or {}


def _lex(lexicon: dict, section: str) -> dict:
    part = (lexicon or {}).get(section)
    return part if isinstance(part, dict) else {}


def _lex_list(lexicon: dict, section: str, key: str) -> list:
    value = _lex(lexicon, section).get(key)
    return value if isinstance(value, list) else []


# ---------------------------------------------------------------- 列表链路

def build_url(cfg: dict, page: int) -> str:
    q: list[tuple[str, str]] = [("Id", str(cfg.get("id") or ""))]
    for key, value in (cfg.get("query") or {}).items():
        q.append((str(key), str(value)))
    paging = cfg.get("page") or {}
    q.append(("page", str(page)))
    q.append(("limit", str(paging.get("perPage") or 20)))
    return f"{cfg.get('endpoint', '')}?{urllib.parse.urlencode(q)}"


def parse_list(doc: dict, lexicon: dict | None = None) -> tuple[list[dict], Any]:
    """列表响应 -> (商品列表, count)；code != 0 返回空。"""
    if int(doc.get("code") or 0) != 0:
        return [], None
    batch = doc.get("data") if isinstance(doc.get("data"), list) else []
    return batch, doc.get("count")


def make_network_http():
    """真实 HTTP GET 工厂：仅显式 network=True 时由 CLI 构造。"""
    import urllib.request

    def http_fn(url: str, timeout_ms: int = 15000) -> dict:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=max(1, timeout_ms / 1000)) as resp:
            return {"status": resp.status, "text": resp.read().decode("utf-8", "replace")}

    return http_fn


def fetch_all(cfg: dict, *, http_fn: Callable | None = None,
              sleep_fn: Callable | None = None, network: bool = False,
              lexicon: dict | None = None) -> dict:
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
        batch, page_count = parse_list(doc, lexicon)
        if count is None:
            count = page_count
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


# ---------------------------------------------------------------- 列表语义（词表优先）

def desc_from_product(product: dict, max_chars: int = 60, lexicon: dict | None = None) -> str:
    """客观参数 → cardDesc；words/keywords 营销话术绝不入内。"""
    lex = _lex(lexicon, "apiNav")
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
        parts.append(str(lex.get("priceTierTemplate") or "{price}元档").replace("{price}", price))
    detail = []
    if general:
        detail.append(str(lex.get("generalFlowTemplate") or "通用{value}G").replace("{value}", general))
    if talk and talk != "0":
        detail.append(str(lex.get("talkTemplate") or "通话{value}分钟").replace("{value}", talk))
    age1, age2 = product.get("age1"), product.get("age2")
    if age1 is not None or age2 is not None:
        age = "-".join(str(x) for x in (age1, age2) if x is not None)
        if age:
            detail.append(str(lex.get("ageTemplate") or "年龄{value}岁").replace("{value}", age))
    if str(product.get("isSelectNum") or "").strip() == str(lex.get("selectNumValue") or "支持选号"):
        detail.append(str(lex.get("selectNumLabel") or "可选号"))
    if str(product.get("isPhotos") or "").strip() == str(lex.get("photosValue") or "需传照片"):
        detail.append(str(lex.get("photosLabel") or "需照片"))
    base = " ".join(parts) + ("，" + "·".join(detail) if detail else "")
    return _clamp_desc(base or str(lex.get("descFallback") or "运营商产品目录参数页"), max_chars)


def map_product(product: dict, cfg: dict | None = None, lexicon: dict | None = None) -> dict | None:
    """单条商品 → nav 条目（含 _marketing 内部字段，落盘前由 dedupe 剔除）。"""
    cfg = cfg or {}
    lex = _lex(lexicon, "apiNav")
    share_url = str(product.get("shareUrl") or "").strip()
    if not share_url:
        return None
    isp = str(product.get("isp") or "").strip()
    pid = product.get("productID")
    if pid is None:
        pid = product.get("productIDStr", product.get("id"))
    category_map = cfg.get("categoryByIsp") or {}
    category = (category_map.get(isp) or cfg.get("defaultCategory")
                or lex.get("defaultCategory") or "资费套餐")
    title = (str(product.get("name") or "").strip()
             or f"{isp} {product.get('taocan') or ''}".strip()
             or str(lex.get("titleFallback") or "运营商套餐"))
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
    # spec 标签格式是 runtime 数据契约，词表的 generalFlowTemplate 是 cardDesc 模板
    # （{value} 占位），不可复用；这里固定用 {v} 格式，避免产出「通用{v}G」坏标签。
    spec_formats = _SPEC_FORMATS
    spec_exclude = {"oldPrice", "priceUnitStr", "isSelectNum", "isPhotos",
                    "age", "sales", "taocan", "dxLiuliang"}
    tags: list[str] = [category]
    if isp:
        tags.append(isp)
    for key, value in specs.items():
        if key in spec_exclude:
            continue
        fmt = spec_formats.get(key)
        label = fmt.replace("{v}", value) if fmt else f"{key}: {value}"
        if label not in tags:
            tags.append(label)
    summary = desc_from_product(product, int(cfg.get("cardDescMax") or 60), lexicon)
    # v4 契约：operator 承担首页运营商分类；isp 来自信源直属运营商字段，优先用它，
    # 判不出时从 tags/标题/摘要派生。source=flowcard 仅审计标注，不做分类。
    from ._common import derive_operator, spec as build_spec
    operator = str(isp or "").strip() if str(isp or "").strip() in {"移动", "联通", "电信", "广电"} else ""
    if not operator:
        operator = derive_operator(tags, title, summary)
    ages = [str(product.get(k)) for k in ("age1", "age2") if product.get(k) not in (None, "")]
    return {
        "navId": f"api-{pid if pid is not None else len(share_url)}",
        "title": title,
        "summary": summary,
        "url": share_url,
        "source": "flowcard",
        "operator": operator,
        "tags": tags,
        "spec": build_spec(
            monthlyFee=product.get("nowPrice"),
            generalFlow=product.get("tyLiuliang"),
            directionalFlow=product.get("dxLiuliang"),
            voiceMinutes=product.get("tonghua"),
            ageRange="-".join(ages),
        ),
        "_marketing": {"words": product.get("words") or "", "keywords": product.get("keywords") or []},
    }


def dedupe_products(raw_items: list[dict], cfg: dict | None = None,
                    lexicon: dict | None = None) -> dict:
    """按 url 的 pro 参数（缺失退化 urlKey）去重，并剔除 _marketing。"""
    cfg = cfg or {}
    seen: set[str] = set()
    items: list[dict] = []
    duplicates = 0
    for product in raw_items or []:
        mapped = map_product(product, cfg, lexicon)
        if not mapped:
            duplicates += 1
            continue
        pid = product_id_from_url(mapped["url"])
        key = f"pid:{pid}" if pid else f"url:{url_key(mapped['url'])}"
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        items.append({k: v for k, v in mapped.items() if k != "_marketing"})
    return {"items": items, "duplicates": duplicates}


def merge_nav(existing: list[dict], fresh: list[dict]) -> dict:
    """幂等合并：按 pro 商品码判重；同商品链接域名/路径变化时刷新 url。

    信源曾把 shareUrl 从旧域名迁到新域名（pro 码不变）。若只按 URL 判重，
    旧条目不会更新、新链接还会被当成新商品入库；这里按 pro 码回写 url，
    其余条目仍按 pro/url 判重，不覆盖人工条目。
    """
    items = [dict(i) for i in (existing or [])]
    by_pid: dict[str, dict] = {}
    for item in fresh or []:
        pid = product_id_from_url(str(item.get("url") or ""))
        if pid:
            by_pid[pid] = item
    refreshed: list[dict] = []
    refreshed_ids: list[str] = []
    for item in items:
        pid = product_id_from_url(str(item.get("url") or ""))
        incoming = by_pid.get(pid)
        if not incoming:
            continue
        changed = False
        for key in ("url", "spec"):
            if key in incoming and incoming.get(key) != item.get(key):
                item[key] = incoming[key]
                changed = True
        if not changed:
            continue
        refreshed.append({"navId": str(item.get("navId") or ""),
                          "url": item.get("url")})
        refreshed_ids.append(str(item.get("navId") or ""))
    seen_pid: set[str] = set()
    seen_url: set[str] = set()
    for item in items:
        pid = product_id_from_url(str(item.get("url") or ""))
        if pid:
            seen_pid.add(pid)
        seen_url.add(url_key(str(item.get("url") or "")))
    added: list[dict] = []
    skipped = {"duplicate": 0, "noUrl": 0}
    for item in fresh or []:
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
    return {"items": items + added, "added": added, "refreshed": refreshed,
            "refreshed_ids": refreshed_ids, "skipped": skipped}


# ---------------------------------------------------------------- 详情链路

def facts_from_detail_body(body: str, lexicon: dict | None = None) -> dict:
    """官方转录正文 -> 客观字段；只做「标签：值」行解析，不生成、不推断。"""
    labels = _lex(lexicon, "apiNav").get("detailLabels") or _DETAIL_LABELS
    result = {key: "" for key in labels.values()}
    for line in str(body or "").splitlines():
        text = line.strip()
        if "：" not in text:
            continue
        label, value = text.split("：", 1)
        key = labels.get(label.strip())
        if key and value.strip() and not result[key]:
            result[key] = value.strip()
    return result


def excluded_region_count(no_citys: str, lexicon: dict | None = None) -> int:
    """地区字段 -> 地区数；白名单/模糊口径返回 0，不估算。"""
    text = str(no_citys or "").strip()
    if not text:
        return 0
    allow = [str(x) for x in (_lex_list(lexicon, "regions", "allowKeywords")
                              or _lex_list(lexicon, "apiNav", "nonDenylistMarkers")
                              or _NON_DENYLIST_MARKERS)]
    unknown = [str(x) for x in (_lex_list(lexicon, "regions", "unknownKeywords")
                                or _NON_DENYLIST_MARKERS[-5:])]
    if any(marker in text for marker in allow + unknown):
        return 0
    return len([x for x in re.split(r"[,，]", text) if x.strip()])


def current_price_from_tags(tags: list[str], lexicon: dict | None = None) -> str | None:
    """列表 tags 的当前月租（NN元/月）；只认精确格式，缺失返回 None。"""
    for tag in tags or []:
        m = re.match(r"^(\d+(?:\.\d+)?)元/月$", str(tag).strip())
        if m:
            return m.group(1)
    return None


def term_fact_from_detail(body: str, current_price: str | None = None,
                          *, max_chars: int = 20, lexicon: dict | None = None) -> dict | None:
    """官方转录正文 -> 期限提示；只认两种变价句式，同价不算变价。"""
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
                          max_chars: int = 14, current_price: str | None = None,
                          lexicon: dict | None = None) -> list[dict]:
    """官方转录正文 -> 卡片关键信息；只取已有值，不推断、不编造。"""
    if lexicon is None:
        lexicon = load_lexicon(SCRIPTS.parent)
    if max_items < 1:
        return []
    term = term_fact_from_detail(body, current_price, lexicon=lexicon)
    facts = facts_from_detail_body(body, lexicon)
    out: list[dict] = []
    limit = max_items - 1 if term else max_items
    # keyFactOrder 是 runtime 数据契约（含 as_count 语义），词表里的同名字段顺序不同，
    # 不可用于替换；否则 contractPeriod 会被误当地区数、且排序会变。固定用代码常量。
    raw_order = [list(x) for x in _KEY_FACT_ORDER]
    for item in raw_order:
        if isinstance(item, list) and len(item) >= 3:
            key, label, as_count = item[0], item[1], bool(item[2])
        elif isinstance(item, dict):
            key, label, as_count = item.get("key"), item.get("label"), bool(item.get("asCount"))
        else:
            continue
        raw = str(facts.get(key) or "").strip()
        if not raw:
            continue
        if as_count:
            count = excluded_region_count(raw, lexicon)
            if not count:
                continue
            value = str((_lex(lexicon, "apiNav").get("keyFactCountValueTemplate")
                         or "禁发{count}地")).replace("{count}", str(count))
        else:
            value = raw if len(raw) <= max_chars else raw[:max_chars] + "…"
        out.append({"label": str(label), "value": value})
        if len(out) >= limit:
            break
    if term:
        index = next((i + 1 for i, fact in enumerate(out) if fact["label"] == "合约"), 0)
        out.insert(index, term)
    return out


def build_detail_text(payload: dict, lexicon: dict | None = None) -> str:
    """官方详情响应 -> 带字段标签的完整正文（不截断）。"""
    data = payload.get("data") or {}
    pack = data.get("pack") or {}
    pud = data.get("pud") or {}
    unit = str(data.get("priceUnit") or "")
    price = pud.get("nowPrice")
    if price not in (None, ""):
        price_text = f"{price}元/月" if unit == "月" else f"{price}{unit}"
    else:
        price_text = ""
    lines: list[str] = []
    for label, (group, key) in _SECTIONS:
        raw = (pack if group == "pack" else pud).get(key)
        value = html_to_text(raw)
        if value:
            lines.append(f"{label}：{value}")
    if price_text:
        lines.append(f"月租费用：{price_text}")
    return "\n".join(lines)


def parse_detail(response: dict) -> dict | None:
    """详情响应 -> payload；code != 0 或无 pack 显式失败。"""
    if int(response.get("code") or 0) != 0 or not (response.get("data") or {}).get("pack"):
        return None
    return response


def objective_intro(title: str, source_body: str, lexicon: dict | None = None) -> list[dict]:
    """无模型时的确定性结构化介绍：只拼接官方详情已有字段，不新增数值。"""
    text = str(source_body or "")
    lex = _lex(lexicon, "productDetail")

    def pick(label: str) -> str:
        match = re.search(rf"^{re.escape(label)}：(.+)$", text, re.M)
        return match.group(1).strip()[:60] if match else ""

    def label(key: str, fallback: str) -> str:
        return str(lex.get(key) or fallback)

    price = pick(label("priceLabel", "月租费用"))
    flow = pick(label("flowLabel", "通用流量"))
    talk = pick(label("talkLabel", "通话时长"))
    delivery = pick(label("deliveryLabel", "配送方式"))
    activation = pick(label("activationLabel", "激活方式"))
    age = pick(label("ageLabel", "年龄要求"))
    contract = pick(label("contractLabel", "合约期限"))
    area = pick(label("areaLabel", "禁发地区"))
    segments: list[dict] = []
    basics = [price, f"{flow}{label('flowSuffix', '通用流量')}" if flow else "",
              f"{talk}{label('talkSuffix', '通话')}" if talk and not talk.startswith("0") else ""]
    basics = [x for x in basics if x]
    if basics:
        segments.append({"title": label("sectionWhatIncluded", "套餐包含什么"),
                         "text": f"{title}：{'，'.join(basics)}。"})
    handling = [f"{delivery}{label('deliverySuffix', '配送')}" if delivery else "", activation]
    handling = [x for x in handling if x]
    if handling:
        segments.append({"title": label("sectionHowToApply", "怎么办理"),
                         "text": f"{label('templateHandling', '办理方式')}：{'，'.join(handling)}。"})
    conditions = [f"{label('agePrefix', '年龄')}{age}" if age else "",
                  f"{label('contractPrefix', '合约')}{contract}" if contract else ""]
    conditions = [x for x in conditions if x]
    if conditions:
        segments.append({"title": label("sectionWhoCanApply", "谁能办理"),
                         "text": f"{label('templateCondition', '办理条件')}：{'，'.join(conditions)}。"})
    if area:
        from ._common import normalize_region_intro, is_allow_region
        allow = is_allow_region(area)
        seg_title = label("allowAreas", "可发地区") if allow else label("sectionNoShipAreas", "禁发地区")
        tpl_key = "templateAllow" if allow else "templateNoShip"
        tpl_fallback = "可发地区" if allow else "以下地区不办理"
        segments.append({"title": seg_title,
                         "text": f"{label(tpl_key, tpl_fallback)}：{area}。"})
        # 双保险：生成源已按口径选文案，再过一遍归一函数确保不自相矛盾。
        segments = normalize_region_intro(segments, lexicon)
    if not segments:
        return []
    segments.append({"title": "", "text": label("templateDisclaimer",
                    "信息转录自官方详情，具体资费以官方实时页面为准。")})
    return segments


def enrich_nav_items(items: list[dict], details_pages: list[dict],
                     *, card_desc_max: int = 60, append_labels: bool = True,
                     lexicon: dict | None = None) -> dict:
    """把详情转录的客观字段补进 nav 卡片；只补已有值，不覆盖人工条目。"""
    by_nav = {}
    for page in details_pages or []:
        if isinstance(page, dict) and page.get("navId") and str(page.get("body") or "").strip():
            by_nav[str(page["navId"])] = str(page["body"])
    enriched = {"contractPeriod": 0, "noCitys": 0}
    for nav in items or []:
        # 所有来源统一派生标签（合约/禁发地区）；无对应字段时自然跳过，不伪造。
        if not isinstance(nav, dict) or not str(nav.get("navId") or ""):
            continue
        body = by_nav.get(str(nav["navId"]))
        if not body:
            continue
        facts = facts_from_detail_body(body, lexicon)
        tags = [str(t) for t in (nav.get("tags") or []) if str(t).strip()]
        added = []
        contract = facts.get("contractPeriod") or ""
        if contract and not any("合约" in t for t in tags):
            label = contract if "长期" in contract else f"{contract}合约"
            added.append(label[:20])
            enriched["contractPeriod"] += 1
        count = excluded_region_count(facts.get("noCitys") or "", lexicon)
        if count and not any("禁发" in t for t in tags):
            added.append(str((_lex(lexicon, "apiNav").get("noCitysTagTemplate") or "禁发{count}地")
                             ).replace("{count}", str(count)))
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


# ---------------------------------------------------------------- 编排入口（薄封装）

def run_list_sync(root: Path | str, *, http_fn: Callable | None = None,
                  sleep_fn: Callable | None = None, network: bool = False,
                  dry_run: bool = True) -> dict:
    """列表采集 → 映射去重 → 合并 navlinks；默认 dry-run 零写盘。"""
    root = Path(root)
    cfg = dict(DEFAULT_CONFIG, **(load_json(root / "config" / "api-nav.json", {}) or {}))
    if cfg.get("enabled") is False:
        return {"stage": "sync-api-nav", "skipped": True, "reason": "config enabled=false"}
    lexicon = load_lexicon(root)
    fetched = fetch_all(cfg, http_fn=http_fn, sleep_fn=sleep_fn,
                        network=network, lexicon=lexicon)
    deduped = dedupe_products(fetched["items"], cfg, lexicon)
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
        "refreshed": len(merged.get("refreshed") or []),
        "refreshedIds": merged.get("refreshed_ids") or [],
        "skipped": merged["skipped"],
        "total": len(merged["items"]),
        "degraded": bool(fetched["meta"]["errors"]) and fetched["meta"]["fetched"] == 0,
        "dryRun": dry_run,
    }
    if not dry_run and (merged["added"] or merged.get("refreshed")):
        next_doc = dict(current)
        next_doc["items"] = merged["items"]
        atomic_write_json(nav_path, next_doc)
        report["wrote"] = True
    else:
        report["wrote"] = False
    return report


def make_network_post() -> Callable:
    """真实 POST 工厂：仅显式 network=True 时由 CLI 构造。"""
    import urllib.request

    def post_fn(url: str, body: dict, timeout_ms: int = 15000) -> dict:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url, data=payload,
            headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json;charset=UTF-8"},
        )
        with urllib.request.urlopen(req, timeout=max(1, timeout_ms / 1000)) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    return post_fn


def run_detail_sync(root: Path | str, *, post_fn: Callable | None = None,
                    network: bool = False, dry_run: bool = True,
                    limit: int = 0, sleep_fn: Callable | None = None) -> dict:
    """详情转录 → nav-details.json；默认 dry-run 零写盘。"""
    root = Path(root)
    cfg = load_json(root / "config" / "api-nav.json", {}) or {}
    endpoint = str(cfg.get("detailEndpoint") or "")
    timeout = int((cfg.get("page") or {}).get("timeoutMs") or 15000)
    rate_ms = int(cfg.get("detailRateMs") or 0)
    if post_fn is None and not network:
        return {"stage": "sync-product-details", "skipped": True,
                "reason": "未注入 post_fn 且 network 未启用"}
    post = post_fn or make_network_post()
    sleep = sleep_fn or (lambda ms: time.sleep(ms / 1000))
    lexicon = load_lexicon(root)

    nav_doc = load_json(root / "data" / "navlinks.json", {}) or {}
    targets = []
    for n in (nav_doc.get("items") or []):
        _, pro = parse_promo_params(str(n.get("url") or ""))
        if pro:
            targets.append({**n, "productId": pro})
    if limit > 0:
        targets = targets[:limit]

    details_path = root / "data" / "nav-details.json"
    details_doc = load_json(details_path, {}) or {}
    pages = list(details_doc.get("pages") or [])
    by_nav = {str(p.get("navId") or ""): p for p in pages if isinstance(p, dict)}

    created = updated = unchanged = failed = linked = 0
    failures: list[dict] = []
    for nav in targets:
        nav_id = str(nav.get("navId") or "")
        tk, pro = parse_promo_params(str(nav.get("url") or ""))
        if not tk or not pro:
            failed += 1
            failures.append({"navId": nav_id, "reason": "推广链接缺 tk/pro 参数"})
            continue
        try:
            response = post(endpoint, {"userid": tk, "pudiD": pro}, timeout) or {}
        except Exception as exc:
            failed += 1
            failures.append({"navId": nav_id, "reason": f"请求失败：{type(exc).__name__}"})
            continue
        payload = parse_detail(response)
        if payload is None:
            failed += 1
            failures.append({"navId": nav_id, "reason": "接口未返回详情"})
            continue
        body = build_detail_text(payload, lexicon)
        if len(body) < 20:
            failed += 1
            failures.append({"navId": nav_id, "reason": "详情正文过短"})
            continue
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        title = str(nav.get("title") or "")
        intro = objective_intro(title, body, lexicon)
        existing = by_nav.get(nav_id)
        record = {
            "navId": nav_id, "title": title, "body": body, "intro": intro,
            "bodyHash": digest, "productId": nav.get("productId"),
            "source": "official-api-transcript",
        }
        if existing and existing.get("bodyHash") == digest:
            unchanged += 1
        elif existing:
            by_nav[nav_id] = record
            updated += 1
        else:
            by_nav[nav_id] = record
            created += 1
        if rate_ms > 0:
            sleep(rate_ms)

    pages = list(by_nav.values())
    report = {
        "stage": "sync-product-details", "endpoint": endpoint, "total": len(targets),
        "created": created, "updated": updated, "unchanged": unchanged,
        "failed": failed, "linked": linked, "dryRun": dry_run, "failures": failures[:20],
    }
    if not dry_run and (created or updated):
        next_doc = dict(details_doc)
        next_doc["pages"] = pages
        next_doc["schema"] = details_doc.get("schema") or "nav-details/v1"
        atomic_write_json(details_path, next_doc)
        report["wrote"] = True
        report["pages"] = len(pages)
    else:
        report["wrote"] = False
    return report


# ---------------------------------------------------------------- 适配器契约

class FlowcardSource(CatalogSource):
    """流量卡推广目录源：把上面纯函数装配成 CatalogSource 契约。"""

    name = "flowcard"

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        cfg = dict(DEFAULT_CONFIG, **self.config)
        self.config = cfg

    def build_list_url(self, cfg: dict, page: int) -> str:
        return build_url(cfg, page)

    def parse_list(self, raw: dict) -> tuple[list[dict], Any]:
        return parse_list(raw, load_lexicon(SCRIPTS.parent))

    def map_item(self, raw: dict, cfg: dict) -> dict | None:
        return map_product(raw, cfg, load_lexicon(SCRIPTS.parent))

    def build_detail_request(self, nav: dict, cfg: dict) -> tuple[str, dict, int] | None:
        tk, pro = parse_promo_params(str(nav.get("url") or ""))
        if not tk or not pro:
            return None
        timeout = int((cfg.get("page") or {}).get("timeoutMs") or 15000)
        return str(cfg.get("detailEndpoint") or ""), {"userid": tk, "pudiD": pro}, timeout

    def parse_detail(self, raw: dict) -> dict | None:
        return parse_detail(raw)

    def build_detail_body(self, payload: dict, cfg: dict) -> str:
        return build_detail_text(payload, load_lexicon(SCRIPTS.parent))

    def default_config(self) -> dict:
        return dict(DEFAULT_CONFIG)


SOURCE_CLASS = FlowcardSource


__all__ = [
    "SOURCE_CLASS", "FlowcardSource", "DEFAULT_CONFIG",
    "url_key", "product_id_from_url", "parse_promo_params", "html_to_text",
    "build_url", "parse_list", "fetch_all", "desc_from_product", "map_product",
    "dedupe_products", "merge_nav", "facts_from_detail_body",
    "excluded_region_count", "current_price_from_tags", "term_fact_from_detail",
    "key_facts_from_detail", "build_detail_text", "objective_intro",
    "enrich_nav_items", "run_list_sync", "run_detail_sync",
    "make_network_http", "make_network_post", "load_lexicon",
]
