"""推广商品 API 采集（Python 移植自旧仓 api-nav.js）。

纪律：I/O 全注入（http_fn / sleep），默认零真实网络；营销话术 words/keywords 隔离、
永不落盘；翻页失败显式记 errors 并返回已抓部分，绝不伪造数据。
输出 nav 条目按 productID/url 幂等去重，人工条目（无 productId）永不覆盖。
"""
from __future__ import annotations

import json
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
    """客观参数 → cardDesc；words/keywords 营销话术绝不入内。"""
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
    base = " ".join(parts) + ("，" + "·".join(detail) if detail else "")
    return _clamp_desc(base or "运营商产品目录参数页", max_chars)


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
    return {
        "navId": f"api-{pid if pid is not None else len(share_url)}",
        "productId": pid,
        "isp": isp or None,
        "title": title,
        "url": share_url,
        "promoUrl": share_url,
        "category": category,
        "description": f"API 同步：{isp or '运营商'}产品目录客观参数（非营销话术）",
        "cardDesc": desc_from_product(product, int(cfg.get("cardDescMax") or 60)),
        "specs": specs,
        "hasContent": cfg.get("hasContent") is True,
        "sourceIds": [],
        "rel": cfg.get("rel") or "sponsored nofollow noopener",
        "_marketing": {"words": product.get("words") or "", "keywords": product.get("keywords") or []},
    }


def dedupe_products(raw_items: list[dict], cfg: dict | None = None) -> dict:
    """按 productID（缺失退化 urlKey）去重，并剔除 _marketing 营销话术。"""
    cfg = cfg or {}
    by = cfg.get("dedupeBy") or "productID"
    seen: set[str] = set()
    items: list[dict] = []
    duplicates = 0
    for product in raw_items or []:
        mapped = map_product(product, cfg)
        if not mapped:
            duplicates += 1
            continue
        key = (f"pid:{mapped['productId']}" if by == "productID" and mapped["productId"] is not None
               else f"url:{url_key(mapped['url'])}")
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        clean = {k: v for k, v in mapped.items() if k != "_marketing"}
        items.append(clean)
    return {"items": items, "duplicates": duplicates}


def merge_nav(existing: list[dict], fresh: list[dict]) -> dict:
    """幂等合并：按 productId / url 判重，已存在的不覆盖。"""
    seen_pid: set[str] = set()
    seen_url: set[str] = set()
    for item in existing:
        if item.get("productId") is not None:
            seen_pid.add(str(item["productId"]))
        seen_url.add(url_key(str(item.get("url") or "")))
    added: list[dict] = []
    skipped = {"duplicate": 0, "noUrl": 0}
    for item in fresh:
        url = str(item.get("url") or "")
        if not url:
            skipped["noUrl"] += 1
            continue
        pid = str(item["productId"]) if item.get("productId") is not None else None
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
