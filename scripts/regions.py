#!/usr/bin/env python3
"""地区语义解析与省级归一（纯函数，不写盘、不发网络）。

输入只有官方详情正文里的『禁发地区：』原文，语义分三类：
- allowlist：「仅发 X」「仅限 X」→ X 可办，其余省不办；
- denylist：逗号分隔的地区清单 → 排除点名地区即视为可发（用户确认口径）；
- unknown：「以运营商审核为准」等 → 不进任何地区页。

归一规则（config/regions.json，A 类可审）：
- 精确命中省名/简称/别名 → provinceWide=True（整省级）；
- 省名前缀 + 更细地名，或命中 cityToProvince → provinceWide=False（市级）。
市级限制只影响该市，不把整省判为禁发；省级页面统一注明以官方实时审核为准。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

REGION_FACT_LABELS = ("禁发地区：", "禁发地区:")


def load_region_config(root: Any) -> dict:
    """读 A 类地区字典；文件缺失/非法时返回空结构（不伪造地区）。"""
    path = Path(root) / "config" / "regions.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema": "regions-config/v1", "rules": {}, "provinces": [], "cityToProvince": {}}
    if not isinstance(doc, dict):
        return {"schema": "regions-config/v1", "rules": {}, "provinces": [], "cityToProvince": {}}
    return doc


def _rules(cfg: dict) -> dict:
    rules = (cfg or {}).get("rules")
    return rules if isinstance(rules, dict) else {}


def _provinces(cfg: dict) -> list[dict]:
    items = (cfg or {}).get("provinces")
    return [p for p in (items or []) if isinstance(p, dict) and p.get("code")]


def extract_region_fact(body: str) -> str:
    """从详情正文逐字取『禁发地区：』行的值；缺失返回空串，不推断。"""
    for line in str(body or "").splitlines():
        text = line.strip()
        for label in REGION_FACT_LABELS:
            if text.startswith(label):
                return text[len(label):].strip()
    return ""


def parse_region_statement(text: str, cfg: dict | None = None) -> dict:
    """地区原文 → {kind, raw, tokens}；kind ∈ allowlist|denylist|unknown。"""
    raw = str(text or "").strip()
    rules = _rules(cfg or {})
    if not raw:
        return {"kind": "unknown", "raw": raw, "tokens": [], "reason": "empty"}

    unknown_kw = [str(x) for x in (rules.get("unknownKeywords") or
                                   ["以运营商审核为准", "以实际审核为准", "以审核为准"])
                  if str(x).strip()]
    for kw in unknown_kw:
        if kw in raw:
            return {"kind": "unknown", "raw": raw, "tokens": [], "reason": kw}

    # 「发货地区:郑州」这类把发货范围写在禁发字段里的官方转录按白名单处理；
    # 骨架 config 的 allowKeywords 为空，靠这组内置默认值保持同一解析能力。
    allow_kw = [str(x) for x in (rules.get("allowKeywords") or
                                 ["仅发", "仅限", "仅支持", "仅可", "可办理",
                                  "发货地区", "发货范围", "发货区域", "可发地区"])
                if str(x).strip()]
    matched = [kw for kw in allow_kw if kw in raw]
    kind = "allowlist" if matched else "denylist"

    body = raw
    for kw in matched:
        body = body.replace(kw, "")
    # 「仅限江西地区办理」「仅限重庆地区可办理」这类句式里的「办理/可办理」是动词后缀，
    # 不是地名的一部分；不剥掉会让「江西地区办理」走前缀匹配，被误判成市级限制。
    for suffix in ("可办理", "办理"):
        body = body.replace(suffix, "")
    seps = [str(x) for x in (rules.get("separators") or []) if str(x).strip()]
    if not seps:
        # 冒号用于切「发货地区:郑州市区」这类字段名嵌套写法。
        seps = [",", "，", "、", ";", "；", ":", "：", " ", "\t"]
    # 先按显式分隔符切分，再兜底按空白切分（如「仅发河南 广东」）。
    for sep in seps:
        body = body.replace(sep, "|")
    tokens = []
    for token in re.split(r"[|\s]+", body):
        token = token.strip("| \t，,、;；。")
        if token and token not in tokens:
            tokens.append(token)
    result = {"kind": kind, "raw": raw, "tokens": tokens}
    if matched:
        result["reason"] = matched[0]
    return result


def normalize_region(name: str, cfg: dict | None = None) -> dict | None:
    """单个地区片段 → 省级归一结果；无法归一时返回 None（不猜省）。"""
    token = str(name or "").strip()
    if not token:
        return None
    cfg = cfg or {}
    provinces = _provinces(cfg)
    aliases: dict[str, dict] = {}
    for prov in provinces:
        code = str(prov["code"])
        alias_list = [prov.get("name"), prov.get("short")]
        alias_list.extend(prov.get("aliases") or [])
        for alias in alias_list:
            a = str(alias or "").strip()
            if a:
                aliases[a] = prov

    # 1) 精确命中省级名称/简称/别名：整省级禁发/可发。
    if token in aliases:
        prov = aliases[token]
        return _province_view(prov, province_wide=True, matched=token)

    # 2) 精确命中地市：市级限制，不判整省。
    cities = cfg.get("cityToProvince") or {}
    if token in cities:
        code = str(cities[token])
        prov = next((p for p in provinces if str(p["code"]) == code), None)
        if prov:
            return _province_view(prov, province_wide=False, matched=token)

    # 3) 省名前缀 + 更细地名（如「河北省承德市」「新疆维吾尔自治区和田地区」）。
    for alias in sorted(aliases, key=len, reverse=True):
        if token.startswith(alias) and len(token) > len(alias):
            prov = aliases[alias]
            return _province_view(prov, province_wide=False, matched=alias)

    # 4) token 中含明确市名（如「黑龙江省哈尔滨」「福建省泉州市」）。
    for city in sorted(cities, key=len, reverse=True):
        if city and city in token:
            code = str(cities[city])
            prov = next((p for p in provinces if str(p["code"]) == code), None)
            if prov:
                return _province_view(prov, province_wide=False, matched=city)
    return None


def _province_view(prov: dict, *, province_wide: bool, matched: str) -> dict:
    return {
        "code": str(prov["code"]),
        "name": str(prov.get("name") or ""),
        "short": str(prov.get("short") or prov.get("name") or ""),
        "slug": str(prov.get("slug") or ""),
        "provinceWide": province_wide,
        "matched": matched,
    }


def _card_ref(nav: dict) -> str:
    """桶内只存 navId；卡片详情由全站统一的 nav-cards-runtime 按 id 查表。"""
    return str(nav.get("navId") or "")


def _card_ref_id(value) -> str:
    """兼容 v1 的完整卡与 v2 的 id 引用，便于旧数据平滑过渡。"""
    return str(value.get("navId") or "") if isinstance(value, dict) else str(value or "")


def classify_nav(nav: dict, fact_text: str, cfg: dict) -> dict:
    """单条商品 → {kind, allowCodes, denyCodes, partialCodes, unmatched}。"""
    parsed = parse_region_statement(fact_text, cfg)
    result = {
        "navId": str(nav.get("navId") or ""),
        "kind": parsed["kind"],
        "raw": parsed["raw"],
        "allowCodes": [], "denyCodes": [], "partialCodes": [], "unmatched": [],
        # 每个地区片段的归一明细，供省级页标注具体城市（原文片段，不伪造）。
        "scopeDetails": [], "cityOnly": False,
    }
    if parsed["kind"] == "unknown":
        return result
    for token in parsed["tokens"]:
        region = normalize_region(token, cfg)
        if region is None:
            result["unmatched"].append(token)
            continue
        code = region["code"]
        detail = {
            "token": token,
            "code": code,
            "provinceWide": bool(region["provinceWide"]),
            "inAllow": parsed["kind"] == "allowlist",
        }
        result["scopeDetails"].append(detail)
        if parsed["kind"] == "allowlist":
            if code not in result["allowCodes"]:
                result["allowCodes"].append(code)
            if not region["provinceWide"]:
                result["cityOnly"] = True
                if code not in result["partialCodes"]:
                    result["partialCodes"].append(code)
        else:
            if region["provinceWide"]:
                if code not in result["denyCodes"]:
                    result["denyCodes"].append(code)
            else:
                result["cityOnly"] = True
                if code not in result["partialCodes"]:
                    result["partialCodes"].append(code)
    return result


def build_region_views(cards: list[dict], details_pages: list[dict],
                       cfg: dict | None = None) -> dict:
    """构建期产出 B 类地区运行时数据：每省 available/blocked 卡片与统计。

    - cards 为已富化的 nav 卡片（与榜单同源），details_pages 为官方转录详情。
    - unknown 商品不进任何省；市级限制只记 partial，不把整省判为禁发。
    """
    cfg = cfg or {}
    provinces = _provinces(cfg)
    by_nav_body: dict[str, str] = {}
    for page in details_pages or []:
        if not isinstance(page, dict) or not page.get("navId"):
            continue
        by_nav_body[str(page["navId"])] = str(page.get("body") or "")

    valid_cards = [c for c in (cards or []) if isinstance(c, dict) and c.get("navId")]
    classifications: list[dict] = []
    for nav in valid_cards:
        nav_id = str(nav["navId"])
        fact = extract_region_fact(by_nav_body.get(nav_id, ""))
        classifications.append(classify_nav(nav, fact, cfg))
    class_by_id = {item["navId"]: item for item in classifications}

    kind_count = {"allowlist": 0, "denylist": 0, "unknown": 0}
    for item in classifications:
        kind_count[item["kind"]] = kind_count.get(item["kind"], 0) + 1

    def _city_tokens(item: dict, code: str, *, in_allow: bool) -> list[str]:
        """取该省内、同语义的市级原文片段（省宽片段不算具体城市）。"""
        out: list[str] = []
        for d in item.get("scopeDetails") or []:
            if (str(d.get("code")) == code and not d.get("provinceWide")
                    and bool(d.get("inAllow")) == in_allow):
                tok = str(d.get("token") or "")
                if tok and tok not in out:
                    out.append(tok)
        return out

    def _scoped_card(nav: dict, scope_text: str, scope_kind: str) -> dict:
        # 市级限制的范围文案必须随省保存；卡片详情仍按 id 查统一 runtime。
        return {
            "navId": _card_ref(nav),
            "scopeText": scope_text,
            "scopeKind": scope_kind,  # cityAllow=仅这些城市可办 / cityDeny=除这些城市外可办
        }

    province_views = []
    for prov in provinces:
        code = str(prov["code"])
        available: list[dict] = []
        city_limited: list[dict] = []
        blocked: list[dict] = []
        partial: list[str] = []
        for nav in valid_cards:
            item = class_by_id.get(str(nav.get("navId")))
            if item is None or item["kind"] == "unknown":
                continue
            in_code_partial = code in item["partialCodes"]
            if item["kind"] == "allowlist":
                if code not in item["allowCodes"]:
                    blocked.append(_card_ref(nav))
                elif in_code_partial:
                    cities = _city_tokens(item, code, in_allow=True)
                    scope = "仅" + "、".join(cities) + "可办" if cities else "仅部分城市可办"
                    city_limited.append(_scoped_card(nav, scope, "cityAllow"))
                else:
                    available.append(_card_ref(nav))
            else:  # denylist
                if code in item["denyCodes"]:
                    blocked.append(_card_ref(nav))
                elif in_code_partial:
                    cities = _city_tokens(item, code, in_allow=False)
                    scope = "除" + "、".join(cities) + "外可办" if cities else "除部分城市外可办"
                    city_limited.append(_scoped_card(nav, scope, "cityDeny"))
                else:
                    available.append(_card_ref(nav))
            if in_code_partial:
                partial.append(item["navId"])
        province_views.append({
            "code": code,
            "name": str(prov.get("name") or ""),
            "short": str(prov.get("short") or prov.get("name") or ""),
            "slug": str(prov.get("slug") or ""),
            "available": available,
            "cityLimited": city_limited,
            "blocked": blocked,
            "partial": partial,
            "availableCount": len(available),
            "cityLimitedCount": len(city_limited),
            "blockedCount": len(blocked),
        })

    unclassified = [item["navId"] for item in classifications if item["kind"] == "unknown"]
    rules = _rules(cfg)
    return {
        "schema": "regions-runtime/v2",
        "summary": {
            "provinceCount": len(province_views),
            "itemCount": len(classifications),
            "classified": kind_count,
            "unclassified": unclassified,
            "disclaimer": str(rules.get("disclaimer") or
                              "地区口径依据官方详情整理，最终以官方实时审核为准。"),
        },
        "provinces": province_views,
    }
