"""商品目录数据源适配器基类（catalog source）。仅 Python3 标准库。

对标 collectors/base.py 的联想词平台适配器：把一个「品类 + 平台」的数据接入
封装成一个 CatalogSource 子类，编排层（sync_catalog）只认基类契约，不认具体平台。

换品类/换平台 = 新增一个子类 + 在 config/catalog-sources.json 注册一行，
不改动 sync_catalog / build_site / 任何流水线代码。

契约：
- list：build_list_url(cfg, page) + parse_list(raw) -> list[dict]
- detail：build_detail_request(nav, cfg) -> (url, body, timeout)
          parse_detail(raw) -> payload | None（None 表示失败，不伪造）
          build_detail_body(payload, cfg) -> str（客观正文，不编造）
- 语义：map_item(raw, cfg) -> nav 卡片（可选覆盖）
- I/O 全部由调用方注入（http_fn / post_fn / sleep_fn），基类自身零网络、零写盘。
"""
from __future__ import annotations

import abc
from typing import Any, Callable, Optional

HttpFn = Callable[..., dict]
PostFn = Callable[..., dict]
SleepFn = Callable[[int], None]


class CatalogError(RuntimeError):
    """数据源无法识别/契约不满足，显式抛错，不静默降级。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class CatalogSource(abc.ABC):
    """商品目录源基类。子类实现 4 个必需方法即可接入编排层。"""

    name: str = ""
    schema: str = "catalog-source/v1"

    def __init__(self, config: Optional[dict] = None):
        cfg = dict(config or {})
        self.config = cfg
        self.enabled = bool(cfg.get("enabled", True))

    @abc.abstractmethod
    def build_list_url(self, cfg: dict, page: int) -> str:
        """列表接口 URL：由 cfg 的 endpoint/id/query/page 拼出。"""
        raise NotImplementedError

    @abc.abstractmethod
    def parse_list(self, raw: dict) -> tuple[list[dict], Any]:
        """列表响应 -> (商品列表, count)。失败返回空列表，由 meta.errors 留痕。"""
        raise NotImplementedError

    @abc.abstractmethod
    def build_detail_request(self, nav: dict, cfg: dict) -> tuple[str, dict, int] | None:
        """详情请求 -> (url, body, timeoutMs)；导航条目不可请求时返回 None。"""
        raise NotImplementedError

    @abc.abstractmethod
    def parse_detail(self, raw: dict) -> dict | None:
        """详情响应 -> 可转录 payload；无有效数据时返回 None（不伪造）。"""
        raise NotImplementedError

    @abc.abstractmethod
    def build_detail_body(self, payload: dict, cfg: dict) -> str:
        """payload -> 客观正文（逐字转录，不截断、不编造）。"""
        raise NotImplementedError

    def map_item(self, raw: dict, cfg: dict) -> dict | None:
        """单条商品 -> nav 卡片；默认原样返回，品类可覆盖。"""
        return dict(raw)

    def build_list_request(self, cfg: dict, page: int) -> dict:
        """列表请求描述；默认 GET，向下兼容既有源。

        返回 {"method": "GET"|"POST", "body": dict|None,
              "headers": dict|None, "form": bool}。
        POST 源覆盖本方法；注入的 http_fn 需接受 (url, timeout_ms, **kwargs)。
        """
        return {"method": "GET", "body": None, "headers": None, "form": False}

    def decode_list_text(self, text: str) -> Any:
        """响应文本 -> 可解析对象；默认 JSON。编码型源覆盖本方法。"""
        import json
        return json.loads(text)

    def default_config(self) -> dict:
        """该源的默认配置；实例仓 config 覆盖同名字段。"""
        return {"schema": self.schema, "enabled": True}

    def detail_from_list(self, raw: dict, nav: dict, cfg: dict) -> dict | None:
        """列表接口自带详情字段时，从单条原始商品转录正文记录。

        返回 {"navId","title","body","intro","productId"} 或 None（无正文不编造）。
        默认返回 None；列表已含详情的平台覆盖本钩子（不触发二次详情请求）。
        """
        return None

    def image_from_list(self, raw: dict, nav: dict, cfg: dict) -> str:
        """列表接口自带的图片 URL；默认空串，平台覆盖本钩子。"""
        return ""

    def run_list_sync(self, root, *, http_fn: HttpFn | None = None,
                      sleep_fn: SleepFn | None = None, network: bool = False,
                      dry_run: bool = True) -> dict:
        """通用列表同步：拉取 → map_item → 去重 → 合并 navlinks（默认零写盘）。

        子类若需定制（如 flowcard 的历史逻辑）可覆盖本方法。
        列表自带详情的平台通过 detail_from_list 同步转录正文到 nav-details.json。
        """
        from pathlib import Path

        from catalog import _common as C
        from tree.store import load_json

        root = Path(root)
        # 注册表 get_source() 已把实例的 configFile 内容注入 self.config；
        # 这里只补默认配置，实例值优先。
        cfg = dict(self.default_config(), **self.config)
        if cfg.get("enabled") is False:
            return {"stage": "sync-catalog", "source": self.name,
                    "skipped": True, "reason": "config enabled=false"}
        fetched = self.fetch_list(cfg, http_fn=http_fn, sleep_fn=sleep_fn, network=network)
        pairs = [(raw, mapped) for raw in fetched["items"]
                 if (mapped := self.map_item(raw, cfg)) is not None]
        mapped_items = [m for _, m in pairs]
        deduped = C.dedupe(mapped_items)
        nav_path = root / "data" / "navlinks.json"
        current = load_json(nav_path, {}) or {}
        merged = C.merge_nav(list(current.get("items") or []), deduped["items"],
                             refresh_fields=("url", "spec"))
        report = C.list_sync_report(root, cfg, source=self.name, fetched=fetched,
                                    deduped=deduped, merged=merged, dry_run=dry_run,
                                    nav_path=nav_path)
        # 正文转录：新增条目 + 本次按 navId 刷新字段的条目；
        # upsert 以 bodyHash 幂等，正文未变不会重写。
        added_ids = {str(i.get("navId") or "") for i in merged["added"]}
        added_ids |= set(merged.get("refreshed_ids") or [])
        detail_records = []
        if added_ids:
            by_id = {str(i.get("navId") or ""): i for i in mapped_items}
            for raw, nav in pairs:
                nav_id = str(nav.get("navId") or "")
                if nav_id not in added_ids:
                    continue
                rec = self.detail_from_list(raw, nav, cfg)
                if rec:
                    detail_records.append(rec)
        if detail_records:
            report["detailTranscript"] = C.upsert_detail_pages(
                root, detail_records, source=self.name, dry_run=dry_run)
        return report

    def run_detail_sync(self, root, *, post_fn: Callable | None = None,
                        network: bool = False, dry_run: bool = True,
                        limit: int = 0, sleep_fn: SleepFn | None = None) -> dict:
        """新分销源列表接口已含全部可转录字段，详情阶段默认免做。"""
        return {"stage": "sync-catalog-detail", "source": self.name,
                "ok": True, "skipped": True, "reason": "列表接口已含详情字段，无需二次请求",
                "failed": 0, "wrote": False, "dryRun": bool(dry_run)}

    def fetch_list(self, cfg: dict, *, http_fn: HttpFn | None = None,
                   sleep_fn: SleepFn | None = None, network: bool = False) -> dict:
        """翻页拉取列表：通用分页循环，I/O 全注入；默认零网络。"""
        if http_fn is None and not network:
            return {"items": [], "meta": {"count": None, "fetched": 0, "pages": 0,
                                          "errors": ["未注入 http_fn 且 network 未启用"]}}
        http = http_fn or _network_http()
        sleep = sleep_fn or (lambda ms: None)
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
                req = self.build_list_request(cfg, page)
                url = self.build_list_url(cfg, page)
                method = str(req.get("method") or "GET").upper()
                if method == "GET":
                    res = http(url, timeout) or {}
                else:
                    kwargs = {"method": method, "body": req.get("body"),
                              "headers": req.get("headers"), "form": bool(req.get("form"))}
                    try:
                        res = http(url, timeout, **kwargs) or {}
                    except TypeError:
                        # 注入的旧 http_fn 只接受 (url, timeout)：POST 源必须显式失败，
                        # 绝不退化成 GET（否则会静默抓错数据）。
                        errors.append(f"page={page} httpFn 不支持 POST 注入")
                        continue
                status = int(res.get("status") or 0)
                text = str(res.get("text") or "")
            except Exception as exc:
                errors.append(f"page={page} {type(exc).__name__}")
                continue
            if status != 200 or not text:
                errors.append(f"page={page} status={status} empty={not text}")
                continue
            try:
                doc = self.decode_list_text(text)
            except (ValueError, TypeError):
                errors.append(f"page={page} 响应解析失败")
                continue
            batch, page_count = self.parse_list(doc)
            if count is None and page_count is not None:
                count = page_count
            if not isinstance(batch, list) or not batch:
                break
            for raw in batch:
                items.append(raw)
                if max_items > 0 and len(items) >= max_items:
                    break
            if max_items > 0 and len(items) >= max_items:
                break
        return {"items": items, "meta": {"count": count, "fetched": len(items),
                                         "pages": max_pages, "errors": errors}}


def _network_http() -> HttpFn:
    """真实 HTTP 工厂：仅在显式 network=True 时由编排层构造。GET/POST 均支持。"""
    import json
    import urllib.parse
    import urllib.request

    def http_fn(url: str, timeout_ms: int = 15000, *, method: str = "GET",
                body: Any = None, headers: dict | None = None,
                form: bool = False) -> dict:
        hdrs = {"User-Agent": "Mozilla/5.0"}
        hdrs.update(headers or {})
        data = None
        if method.upper() != "GET" and body is not None:
            if form:
                data = urllib.parse.urlencode(body).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
            else:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json;charset=UTF-8")
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
        with urllib.request.urlopen(req, timeout=max(1, timeout_ms / 1000)) as resp:
            return {"status": resp.status, "text": resp.read().decode("utf-8", "replace")}

    return http_fn
