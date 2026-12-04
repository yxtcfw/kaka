"""haomifi 微店源：POST /v11/micro_store_list/page_goods（form 表单）。

实测返回 {"total":N,"per_page":…,"data":[…]}；字段 config.current/directional/
telephone/original_monthly 等，URL 由 edit 字段给出。
host 在前端是轮换列表，这里用固定 api 域名（实测可用），可在配置覆盖。
"""
from __future__ import annotations

import re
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
    "endpoint": "https://hyapi.haomifi.com/v11/micro_store_list/page_goods",
    "agentId": "", "siteBase": "https://ec.haomifi.com/#",
    "maxItems": 0, "cardDescMax": 60,
    "page": {"start": 1, "maxPages": 4, "timeoutMs": 15000},
}
SOURCE_NAME = "haomifi"


def build_url(cfg: dict, page: int) -> str:
    return str(cfg.get("endpoint") or "")


def build_list_request(cfg: dict, page: int) -> dict:
    payload = {"page": page, "agent_id": str(cfg.get("agentId") or ""),
               "active": 999, "is_hot": 3}
    payload.update(cfg.get("query") or {})
    return {"method": "POST", "body": payload, "headers": {
        "RecommendAgentId": str(cfg.get("agentId") or ""),
    }, "form": True}


def parse_list(raw: dict) -> tuple[list[dict], Any]:
    doc = raw if isinstance(raw, dict) else {}
    items = doc.get("data") if isinstance(doc.get("data"), list) else []
    return items, doc.get("total")


def _absolute_url(value: Any, base: str) -> str:
    """站内相对路径补店铺域名；已经是 http(s) 的链接逐字保留。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if text.startswith("http://") or text.startswith("https://"):
        return text
    return base.rstrip("/") + "/" + text.lstrip("/")


def map_item(raw: dict, cfg: dict | None = None) -> dict | None:
    cfg = cfg or {}
    item = raw if isinstance(raw, dict) else {}
    base = str(cfg.get("siteBase") or DEFAULT_CONFIG["siteBase"]).rstrip("/")
    # 接口给三类路径：copy=用户侧分享/办理页（稳定展示 goods_id + share_id），
    # template=商品详情模板，edit=后台编辑路径（64 位动态加密 goods_id）。
    # 办理链接只取前两者，edit 仅作最后兜底。
    edit = str(item.get("edit") or "").strip()
    if not edit and not (item.get("copy") or item.get("template")):
        return None
    url = (_absolute_url(item.get("copy"), base)
           or _absolute_url(item.get("template"), base)
           or _absolute_url(edit, base))
    cfgmap = item.get("config") if isinstance(item.get("config"), dict) else {}
    tags = [SOURCE_NAME]
    for key in ("current", "directional", "telephone", "original_monthly"):
        if cfgmap.get(key):
            tags.append(f"{key}:{cfgmap[key]}")
    # 实测字段：标题在 p_goods_name，摘要在 config.charge_description / goods_subtitle。
    # navId 后缀用接口返回的 8 位展示 goods_id：实测两轮抓取展示 id 稳定且唯一。
    # copy 链接里的 64 位加密 goods_id 后半段是动态的（同商品每次抓取不同），不可做 navId，
    # 否则同一商品会反复被当成新条目。展示 id 虽不在 url 中，但它是信源的稳定唯一标识；
    # 办理链接取 copy/template 官方页面，navId 只作标识不参与链接拼接。
    ident = str(item.get("goods_id") or item.get("parent_goods_id") or "").strip()
    if not ident:
        ident = C.url_key(url)[-24:]
    title = str(item.get("p_goods_name") or item.get("name") or item.get("goods_name") or "")
    desc = (cfgmap.get("charge_description") or cfgmap.get("goods_subtitle")
            or item.get("desc") or item.get("content") or "")
    nav = C.make_nav(
        nav_id=f"{SOURCE_NAME}-{ident}",
        title=title,
        summary=C.clamp(desc, int(cfg.get("cardDescMax") or 60)),
        url=url, tags=tags, source=SOURCE_NAME,
    )
    age_min, age_max = item.get("age_min"), item.get("age_max")
    age_range = f"{age_min}-{age_max}" if age_min not in (None, "") and age_max not in (None, "") else ""
    nav["spec"] = C.spec(
        monthlyFee=cfgmap.get("current_monthly"),
        generalFlow=cfgmap.get("current"),
        directionalFlow=cfgmap.get("directional"),
        voiceMinutes=cfgmap.get("telephone"),
        ageRange=age_range,
        prepay=cfgmap.get("charge_description"),
    )
    return nav


def detail_lines(raw: dict) -> list[str]:
    item = raw if isinstance(raw, dict) else {}
    cfgmap = item.get("config") if isinstance(item.get("config"), dict) else {}
    lines: list[str] = []
    # settle_accounts_msg 等字段接口返回数组（有时是 JSON 字符串），
    # 统一走 text_value 转成顿号连接的纯文本，避免 '[' 字面量泄漏到正文。
    for key in ("charge_description", "goods_subtitle", "bottom_namec_msg"):
        value = C.text_value(cfgmap.get(key))
        if value and value not in lines:
            lines.append(value)
    for key in ("desc", "content", "settle_accounts_msg", "settle_accounts_msg2"):
        value = C.text_value(item.get(key))
        if value and value not in lines:
            lines.append(value)
    for key, label in (("original_monthly", "原月租"), ("current_monthly", "月租"),
                       ("current", "通用流量"), ("directional", "定向流量"),
                       ("telephone", "通话")):
        value = C.text_value(cfgmap.get(key))
        if value:
            lines.append(f"{label}：{value}")
    for key, label in (("category_name", "类型"), ("place", "归属地")):
        value = C.text_value(item.get(key))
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
            "body": body, "intro": [], "productId": raw.get("goods_id") if isinstance(raw, dict) else None}


def image_from_list(raw: dict, nav: dict, cfg: dict | None = None) -> str:
    item = raw if isinstance(raw, dict) else {}
    return C.first_image_url(item.get("p_goods_image") or item.get("title_picture") or "")


class HaomifiSource(CatalogSource):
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
        return raw if isinstance(raw, dict) and raw.get("edit") else None

    def build_detail_body(self, payload: dict, cfg: dict) -> str:
        return build_detail_body(payload, cfg)

    def detail_from_list(self, raw: dict, nav: dict, cfg: dict) -> dict | None:
        return detail_from_list(raw, nav, cfg)

    def image_from_list(self, raw: dict, nav: dict, cfg: dict) -> str:
        return image_from_list(raw, nav, cfg)

    def default_config(self) -> dict:
        return dict(DEFAULT_CONFIG)


SOURCE_CLASS = HaomifiSource

__all__ = ["SOURCE_CLASS", "HaomifiSource", "DEFAULT_CONFIG", "build_url",
           "build_list_request", "parse_list", "map_item", "build_detail_body"]
