"""87haoka 分销店铺源：GET /api/shop/goodsList?promoCode=...。

接口实测：返回 {"code":0,"data":{"list":[…]}}；详情图在 details[]。
零网络可注入；只转录接口真实字段，不推断。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from catalog import _common as C  # noqa: E402
from catalog.base import CatalogSource  # noqa: E402
from tree.store import load_json  # noqa: E402

DEFAULT_CONFIG = {
    "schema": "catalog-source/v1", "enabled": True,
    "endpoint": "https://lingqu.87haoka.cn/api/shop/goodsList",
    "promoCode": "", "detailBase": "https://lingqu.87haoka.cn/shop/#/pages/goods/index",
    "maxItems": 0, "cardDescMax": 60,
    "page": {"start": 1, "maxPages": 4, "timeoutMs": 15000},
}

SOURCE_NAME = "haoka87"


def build_url(cfg: dict, page: int) -> str:
    from urllib.parse import urlencode
    q = {"promoCode": str(cfg.get("promoCode") or ""), "page": page}
    q.update(cfg.get("query") or {})
    return str(cfg.get("endpoint") or "") + "?" + urlencode(q)


def parse_list(raw: dict) -> tuple[list[dict], Any]:
    doc = raw if isinstance(raw, dict) else {}
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    items = data.get("list") if isinstance(data.get("list"), list) else []
    return items, data.get("total") or data.get("last_page")


def map_item(raw: dict, cfg: dict | None = None) -> dict | None:
    cfg = cfg or {}
    item = raw if isinstance(raw, dict) else {}
    gid = item.get("id")
    if gid is None:
        return None
    promo = str(cfg.get("promoCode") or item.get("promoCode") or "")
    base = str(cfg.get("detailBase") or DEFAULT_CONFIG["detailBase"]).rstrip("/")
    url = f"{base}?goodsId={gid}" + (f"&promoCode={promo}" if promo else "")
    images = item.get("details") or []
    tags = [SOURCE_NAME]
    if item.get("name"):
        tags.append(str(item["name"]))
    if images and isinstance(images, list):
        tags.append("有图")
    age = ""
    for tag in item.get("tagsSelect") or []:
        label = str(tag.get("label") or "") if isinstance(tag, dict) else ""
        if "岁" in label:
            age = label
            break
    nav = C.make_nav(
        nav_id=f"{SOURCE_NAME}-{gid}",
        title=C.normalize_title(item.get("name") or ""),
        summary=C.clamp(item.get("des") or item.get("tips") or "", int(cfg.get("cardDescMax") or 60)),
        url=url, tags=tags, source=SOURCE_NAME,
    )
    nav["spec"] = C.spec(
        monthlyFee=item.get("favourMonthFee") or item.get("monthFee"),
        generalFlow=item.get("commonFlow"),
        directionalFlow=item.get("fixedFlow"),
        voiceMinutes=item.get("callDuration"),
        ageRange=age,
        contractTerm=item.get("contractTerm"),
        delivery=item.get("shipping"),
    )
    return nav


def detail_lines(raw: dict) -> list[str]:
    """列表接口里可转录的客观字段，按出现顺序拼接，不编造。"""
    item = raw if isinstance(raw, dict) else {}
    lines: list[str] = []
    for key in ("des", "tips", "detailTips", "detail"):
        value = C.html_to_text(item.get(key) or "")
        if value and value not in lines:
            lines.append(value)
    for key, label in (("monthFee", "月租"), ("favourMonthFee", "优惠月租"),
                       ("commonFlow", "通用流量"), ("callDuration", "通话"),
                       ("contractTerm", "合约期"), ("shipping", "配送")):
        value = C.html_to_text(item.get(key) or "")
        if value:
            lines.append(f"{label}：{value}")
    return lines


def build_detail_body(raw: dict, cfg: dict | None = None) -> str:
    """详情图不以正文形式编造；只转录接口里已有的描述字段。"""
    return "\n".join(detail_lines(raw))


def detail_from_list(raw: dict, nav: dict, cfg: dict | None = None) -> dict | None:
    body = build_detail_body(raw, cfg)
    if len(body) < 20:
        return None
    return {"navId": str(nav.get("navId") or ""), "title": str(nav.get("title") or ""),
            "body": body, "intro": [], "productId": raw.get("id") if isinstance(raw, dict) else None}


def image_from_list(raw: dict, nav: dict, cfg: dict | None = None) -> str:
    item = raw if isinstance(raw, dict) else {}
    return C.first_image_url(item.get("details") or item.get("image") or "")


class Haoka87Source(CatalogSource):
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
        # 列表接口已含名称/描述/详情图，无需二次详情请求。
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


SOURCE_CLASS = Haoka87Source

__all__ = ["SOURCE_CLASS", "Haoka87Source", "DEFAULT_CONFIG", "build_url",
           "parse_list", "map_item", "build_detail_body"]
