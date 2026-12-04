"""kakatx 分享店铺源：GET /haoka/index/goods?token=...（token 同时作请求头）。

实测返回 {"total":N,"rows":[…]}；字段 goodsName/flowsA/flowsB/price/summary。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from catalog import _common as C  # noqa: E402
from catalog.base import CatalogSource  # noqa: E402

DEFAULT_CONFIG = {
    "schema": "catalog-source/v1", "enabled": True,
    "endpoint": "https://haoka.kakatx.com/haoka/index/goods",
    "token": "", "detailBase": "https://haoka.kakatx.com/web/#/pages/detail/index1",
    "maxItems": 0, "cardDescMax": 60,
    "page": {"start": 1, "maxPages": 4, "timeoutMs": 15000},
}
SOURCE_NAME = "kakatx"


def build_url(cfg: dict, page: int) -> str:
    from urllib.parse import urlencode
    q = {"token": str(cfg.get("token") or ""), "page": page}
    q.update(cfg.get("query") or {})
    return str(cfg.get("endpoint") or "") + "?" + urlencode(q)


def build_list_request(cfg: dict, page: int) -> dict:
    return {"method": "GET", "body": None,
            "headers": {"token": str(cfg.get("token") or "")}, "form": False}


def parse_list(raw: dict) -> tuple[list[dict], Any]:
    doc = raw if isinstance(raw, dict) else {}
    items = doc.get("rows") if isinstance(doc.get("rows"), list) else []
    return items, doc.get("total")


def map_item(raw: dict, cfg: dict | None = None) -> dict | None:
    cfg = cfg or {}
    item = raw if isinstance(raw, dict) else {}
    gid = item.get("id")
    if gid is None:
        return None
    base = str(cfg.get("detailBase") or DEFAULT_CONFIG["detailBase"]).rstrip("/")
    url = f"{base}?goods_id={gid}"
    tags = [SOURCE_NAME]
    for key in ("belonging", "operatorRedirectLink", "flowsA", "flowsB", "callDuration"):
        if item.get(key):
            tags.append(str(item[key]))
    nav = C.make_nav(
        nav_id=f"{SOURCE_NAME}-{gid}",
        title=str(item.get("goodsName") or ""),
        summary=C.clamp(item.get("summary") or "", int(cfg.get("cardDescMax") or 60)),
        url=url, tags=tags, source=SOURCE_NAME,
    )
    more = item.get("more")
    if isinstance(more, str):
        try:
            more = json.loads(more)
        except (ValueError, TypeError):
            more = {}
    if not isinstance(more, dict):
        more = {}
    nav["spec"] = C.spec(
        monthlyFee=item.get("price"),
        generalFlow=item.get("flowsA"),
        directionalFlow=item.get("flowsB"),
        voiceMinutes=item.get("callDuration"),
        ageRange=item.get("age"),
        delivery=more.get("express"),
        prepay=more.get("pay_url"),
    )
    return nav


def detail_lines(raw: dict) -> list[str]:
    item = raw if isinstance(raw, dict) else {}
    lines: list[str] = []
    for key in ("content", "summary", "suppleDesc", "originalPackage", "tcxq", "goodsRemark"):
        value = C.html_to_text(item.get(key) or "")
        if value and value not in lines:
            lines.append(value)
    for key, label in (("regionText", "发货地区"), ("flowsA", "通用流量"),
                       ("flowsB", "定向流量"), ("callDuration", "通话"),
                       ("age", "年龄"), ("price", "价格")):
        value = C.html_to_text(item.get(key) or "")
        if value:
            lines.append(f"{label}：{value}")
    return lines


def build_detail_body(raw: dict, cfg: dict | None = None) -> str:
    return "\n".join(detail_lines(raw))


def detail_from_list(raw: dict, nav: dict, cfg: dict | None = None) -> dict | None:
    body = build_detail_body(raw, cfg)
    if len(body) < 20:
        return None
    return {"navId": str(nav.get("navId") or ""), "title": str(nav.get("title") or ""),
            "body": body, "intro": [], "productId": raw.get("id") if isinstance(raw, dict) else None}


def image_from_list(raw: dict, nav: dict, cfg: dict | None = None) -> str:
    item = raw if isinstance(raw, dict) else {}
    return C.first_image_url(item.get("imageUrl") or item.get("content") or "")


class KakatxSource(CatalogSource):
    name = SOURCE_NAME

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        self.config = dict(DEFAULT_CONFIG, **self.config)

    def build_list_url(self, cfg: dict, page: int) -> str:
        return build_url(cfg, page)

    def build_list_request(self, cfg: dict, page: int) -> dict:
        return build_list_request(cfg, page)

    def parse_list(self, raw: dict) -> tuple[list[dict], Any]:
        return parse_list(raw)

    def map_item(self, raw: dict, cfg: dict) -> dict | None:
        return map_item(raw, cfg)

    def build_detail_request(self, nav: dict, cfg: dict) -> tuple[str, dict, int] | None:
        return None

    def parse_detail(self, raw: dict) -> dict | None:
        return raw if isinstance(raw, dict) and raw.get("id") is not None else None

    def build_detail_body(self, payload: dict, cfg: dict) -> str:
        return build_detail_body(payload, cfg)

    def detail_from_list(self, raw: dict, nav: dict, cfg: dict) -> dict | None:
        return detail_from_list(raw, nav, cfg)

    def image_from_list(self, raw: dict, nav: dict, cfg: dict) -> str:
        return image_from_list(raw, nav, cfg)

    def default_config(self) -> dict:
        return dict(DEFAULT_CONFIG)


SOURCE_CLASS = KakatxSource

__all__ = ["SOURCE_CLASS", "KakatxSource", "DEFAULT_CONFIG", "build_url",
           "build_list_request", "parse_list", "map_item", "build_detail_body"]
