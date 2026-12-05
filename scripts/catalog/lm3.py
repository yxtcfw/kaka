"""lm3 短链店铺源：POST /api/product/productListH5，请求/响应均做位移编码。

前端 JS 里的编码：key='mySecretKey123'，offset=len(key)=14
  encode(payload) = ''.join(chr((ord(c)+14)%256) for c in escape(encodeURIComponent(json)))
  decode(resp)    = json.loads(unquote(unquote(''.join(chr((ord(c)-14+256)%256)...))))
这是公开前端可见的编码（非鉴权），只为让静态抓取复现同样的数据视图。
"""
from __future__ import annotations

import json
import re
import sys
import urllib.parse
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from catalog import _common as C  # noqa: E402
from catalog.base import CatalogSource  # noqa: E402

DEFAULT_CONFIG = {
    "schema": "catalog-source/v1", "enabled": True,
    "endpoint": "https://server.gantanhao.com/api/product/productListH5",
    "detailBase": "https://lm3.cn/about",
    # /about 强制要求 from + codeNumber 双参数；from 是推广店铺标识（解码为 UUID），
    # codeNumber 决定商品，两者独立。固定用官方样例的 from 串（URL 编码形态，保留 %40/%3E/%3F）。
    "fromParam": "3%40C%40%40roqropCr%3BrtCA%3BBBDC%3BoDD%3E%3BtAFGqort%3FBs%3F3%40C%40%40",
    "secret": "mySecretKey123", "maxItems": 0, "cardDescMax": 60,
    "page": {"start": 1, "maxPages": 4, "timeoutMs": 15000, "pageSize": 30},
}
SOURCE_NAME = "lm3"


def encode_payload(payload: dict, secret: str) -> str:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # JS escape(encodeURIComponent(text)) 对非 ASCII 先转 %XX，escape 保留 % 与 ASCII
    encoded = urllib.parse.quote(text, safe="~!*'()")
    off = len(secret)
    return "".join(chr((ord(c) + off) % 256) for c in encoded)


def decode_response(text: str, secret: str) -> dict:
    off = len(secret)
    shifted = "".join(chr((ord(c) - off + 256) % 256) for c in text)
    return json.loads(urllib.parse.unquote(urllib.parse.unquote(shifted)))


def build_url(cfg: dict, page: int) -> str:
    return str(cfg.get("endpoint") or "")


def build_list_request(cfg: dict, page: int) -> dict:
    payload = {"page": page, "pageSize": int((cfg.get("page") or {}).get("pageSize") or 30),
               "type": "", "isSelectNumber": None, "name": "", "codeNumber": "",
               "location": "", "isOnSale": 1, "isProvince": None, "rebateType": None,
               "isRecommend": "", "shiceaddress": "", "shiceage": "", "nowDayChecked": ""}
    payload.update(cfg.get("query") or {})
    secret = str(cfg.get("secret") or "")
    return {"method": "POST", "body": {"jiamei": encode_payload(payload, secret)},
            "headers": None, "form": False}


def decode_list_text(text: str, cfg: dict | None = None) -> dict:
    cfg = cfg or {}
    try:
        outer = json.loads(text)
    except (ValueError, TypeError):
        outer = text
    return decode_response(str(outer), str(cfg.get("secret") or ""))


def parse_list(raw: dict) -> tuple[list[dict], Any]:
    doc = raw if isinstance(raw, dict) else {}
    result = doc.get("result") if isinstance(doc.get("result"), dict) else {}
    items = result.get("data") if isinstance(result.get("data"), list) else []
    return items, result.get("total")


def extract_monthly_fee(item: dict) -> str | None:
    """从 subName/name 宣传语提取月租数字（纯数字字符串，与其他平台口径一致）。

    lm3 详情接口无结构化月租字段；月租只在 subName 文本里，形如
    "全国锦程卡39元包150G+200分钟" / "山东黑桃卡38元包190G+300分钟"。
    按官方原文提取，不推断单位、不补零；提取不到返回 None（不编造）。
    """
    text = str(item.get("subName") or item.get("name") or "")
    m = re.search(r"(\d+(?:\.\d+)?)元", text)
    return m.group(1) if m else None


def extract_general_flow(item: dict) -> str | None:
    """从 subName 宣传语的「包XG」提取通用流量数值（纯数字字符串）。

    lm3 无结构化流量字段，且原文只有一个流量数（如「39元包150G+200分钟」），
    按官方原文提取，不推断单位、不补零；提取不到返回 None。
    """
    text = str(item.get("subName") or item.get("name") or "")
    m = re.search(r"包(\d+(?:\.\d+)?)G", text)
    return m.group(1) if m else None


def extract_voice_minutes(item: dict) -> str | None:
    """从 subName 宣传语的「+X分钟」提取包内通话分钟数（纯数字字符串）。

    「+0.19元/分钟」是按量单价，不是包内分钟数；正则要求数字紧跟「分钟」，
    因此单价型自然不命中，不编造、不做单位换算。
    """
    text = str(item.get("subName") or item.get("name") or "")
    m = re.search(r"\+(\d+(?:\.\d+)?)分钟", text)
    if not m:
        return None
    # 单价漏写「元」的「+0.19分钟」不是包内分钟数；归一后原串已带「元/分钟」，
    # 不再命中本正则，自然返回 None，不把单价当分钟数落库。
    if C.normalize_voice_text(m.group(0))[1]:
        return None
    return m.group(1)


_AREA_ALLOW_MARKERS = (
    "仅发", "仅限", "仅支持", "仅可", "可发地区", "发货地区",
    "发货范围", "发货区域", "可办理",
)
def area_scope(item: dict) -> tuple[str, str]:
    """把 forbiddenArea 原文分成「可发（地区专属）」与「禁发」两种口径。

    lm3 把「仅发湖北」这类白名单也写进 forbiddenArea 字段；若原样塞进
    spec.restrictedAreas，下游会把地区专属卡当成禁发清单。这里只按原文标记
    分流：命中「仅发/发货区域」等白名单标记 → exclusive；其余一律 restricted
    （含无标记的地区清单），不推断、不编造。
    """
    text = C.text_value(item.get("forbiddenArea") or "")
    if not text:
        return "restricted", ""
    if any(marker in text for marker in _AREA_ALLOW_MARKERS):
        # 保留原文标记（如「发货区域：」）：下游地区解析靠它判定 allowlist，
        # 去掉前缀会让同一段地区清单被误判成 denylist。
        return "exclusive", text.strip()
    return "restricted", text


def map_item(raw: dict, cfg: dict | None = None) -> dict | None:
    cfg = cfg or {}
    item = raw if isinstance(raw, dict) else {}
    gid = item.get("id")
    if gid is None:
        return None
    base = str(cfg.get("detailBase") or DEFAULT_CONFIG["detailBase"]).rstrip("/")
    # /about 组件强制 codeNumber && from 同时在，缺 from 会 window.location=后台。
    # from 用固定官方店铺串，codeNumber 用接口真实字段（缺失回退 id），两者独立。
    from_param = str(cfg.get("fromParam") or DEFAULT_CONFIG["fromParam"])
    code = item.get("codeNumber") or gid
    url = f"{base}?from={from_param}&codeNumber={code}"
    tags = [SOURCE_NAME]
    if item.get("type"):
        tags.append(str(item["type"]))
    scope, area_text = area_scope(item)
    if area_text:
        tags.append(f"{'可发' if scope == 'exclusive' else '禁发'}:{area_text}")
    if item.get("ageLimit"):
        tags.append(str(item["ageLimit"]))
    title = C.normalize_title(item.get("name") or item.get("subName") or "")
    summary_raw, _ = C.normalize_voice_text(item.get("subName") or item.get("otherRemarks") or "")
    nav = C.make_nav(
        nav_id=f"{SOURCE_NAME}-{gid}",
        title=title,
        summary=C.clamp(summary_raw, int(cfg.get("cardDescMax") or 60)),
        url=url, tags=tags, source=SOURCE_NAME,
    )
    nav["spec"] = C.spec(
        monthlyFee=extract_monthly_fee(item),
        generalFlow=extract_general_flow(item),
        voiceMinutes=extract_voice_minutes(item),
        ageRange=item.get("ageLimit"),
        contractTerm=item.get("packageContract"),
        delivery=item.get("deliveryMethod"),
        prepay=item.get("firstChargeChannel"),
        restrictedAreas=[area_text] if area_text and scope == "restricted" else [],
    )
    return nav


def detail_lines(raw: dict) -> list[str]:
    item = raw if isinstance(raw, dict) else {}
    lines: list[str] = []
    value = C.html_to_text(item.get("otherRemarks") or item.get("desc") or "")
    if value:
        lines.append(value)
    scope, area_text = area_scope(item)
    if area_text:
        label = "可发地区" if scope == "exclusive" else "禁发地区"
        lines.append(f"{label}：{area_text}")
    for key, label in (("packageContract", "合约期"), ("firstChargeChannel", "首充渠道"),
                       ("location", "归属地"), ("deliveryMethod", "配送方式"),
                       ("openCardMethod", "激活方式"), ("ageLimit", "年龄")):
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
    return C.first_image_url(item.get("img") or item.get("descImg") or item.get("activationImg") or "")


class Lm3Source(CatalogSource):
    name = SOURCE_NAME

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        self.config = dict(DEFAULT_CONFIG, **self.config)

    def build_list_url(self, cfg: dict, page: int) -> str:
        return build_url(cfg, page)

    def build_list_request(self, cfg: dict, page: int) -> dict:
        return build_list_request(cfg, page)

    def decode_list_text(self, text: str) -> Any:
        return decode_list_text(text, self.config)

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


SOURCE_CLASS = Lm3Source

__all__ = ["SOURCE_CLASS", "Lm3Source", "DEFAULT_CONFIG", "encode_payload",
           "decode_response", "build_url", "build_list_request", "decode_list_text",
           "parse_list", "extract_monthly_fee", "extract_general_flow",
           "extract_voice_minutes", "area_scope", "map_item", "build_detail_body"]
