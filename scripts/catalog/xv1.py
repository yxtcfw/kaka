"""xvliwgc 分销店铺源：GET /open/shop/goods?mall_id=...。

实测返回 {"success":true,"code":200,"data":{"items":[…]}}；
字段 name/jieshao/zhutu/yys/ltime/link。沿用接口自带的 link 作为 URL。
"""
from __future__ import annotations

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
    "endpoint": "https://api.haokavip.com/open/shop/goods",
    "mallId": "", "maxItems": 0, "cardDescMax": 60,
    "page": {"start": 1, "maxPages": 4, "timeoutMs": 15000},
}
SOURCE_NAME = "xv1"


def build_url(cfg: dict, page: int) -> str:
    from urllib.parse import urlencode
    q = {"mall_id": str(cfg.get("mallId") or ""), "page": page}
    q.update(cfg.get("query") or {})
    return str(cfg.get("endpoint") or "") + "?" + urlencode(q)


def parse_list(raw: dict) -> tuple[list[dict], Any]:
    doc = raw if isinstance(raw, dict) else {}
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    items = data.get("items") if isinstance(data.get("items"), list) else []
    return items, data.get("total") or data.get("last_page")


def map_item(raw: dict, cfg: dict | None = None) -> dict | None:
    cfg = cfg or {}
    item = raw if isinstance(raw, dict) else {}
    gid = item.get("id")
    link = str(item.get("link") or "").strip()
    if gid is None or not link:
        return None
    tags = [SOURCE_NAME]
    if item.get("yys"):
        tags.append(str(item["yys"]))
    if item.get("ltime"):
        tags.append(f"期限{item['ltime']}")
    nav = C.make_nav(
        nav_id=f"{SOURCE_NAME}-{gid}",
        title=str(item.get("name") or ""),
        summary=C.clamp(item.get("jieshao") or "", int(cfg.get("cardDescMax") or 60)),
        url=link, tags=tags, source=SOURCE_NAME,
    )
    # not_deliver_goods 是接口原文明确写出的不发货地区文本，逐字保留为单元素列表；
    # 不自行拆分/补全省市，也不从地名推断。
    nav["spec"] = C.spec(
        monthlyFee=item.get("current_monthly"),
        generalFlow=item.get("current"),
        directionalFlow=item.get("directional"),
        voiceMinutes=item.get("telephone"),
        ageRange=item.get("age") or item.get("setage"),
        delivery=item.get("baoyou"),
        prepay=item.get("charge_description"),
        restrictedAreas=[item.get("not_deliver_goods")] if item.get("not_deliver_goods") else [],
    )
    return nav


def detail_lines(raw: dict) -> list[str]:
    item = raw if isinstance(raw, dict) else {}
    lines: list[str] = []
    for key in ("jieshao", "charge_description", "other", "subtitle"):
        value = C.html_to_text(item.get(key) or "")
        if value and value not in lines:
            lines.append(value)
    for key, label in (("current_monthly", "月租"), ("original_monthly", "原月租"),
                       ("directional", "定向流量"), ("telephone", "通话"),
                       ("yys", "运营商"), ("age", "年龄")):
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
    return C.first_image_url(item.get("zhutu") or item.get("img") or "")


class Xv1Source(CatalogSource):
    name = SOURCE_NAME

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        self.config = dict(DEFAULT_CONFIG, **self.config)

    def build_list_url(self, cfg: dict, page: int) -> str:
        return build_url(cfg, page)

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


SOURCE_CLASS = Xv1Source

__all__ = ["SOURCE_CLASS", "Xv1Source", "DEFAULT_CONFIG", "build_url",
           "parse_list", "map_item", "build_detail_body"]
