#!/usr/bin/env python3
"""地区语义解析与省级归一（纯函数，不写盘、不发网络）。

输入只有官方详情正文里的地区字段原文（字段名来自 config/lexicon.json），语义分三类：
- allowlist：白名单口径（「仅发 X」「仅限 X」）→ X 可办，其余省不办；
- denylist：逗号分隔的地区清单 → 排除点名地区即视为可发（用户确认口径）；
- unknown：模糊口径或词表缺失 → 不进任何地区页。

归一规则（config/regions.json，A 类可审）：
- 精确命中省名/简称/别名 → provinceWide=True（整省级）；
- 省名前缀 + 更细地名，或命中 cityToProvince → provinceWide=False（市级）。
市级限制只影响该市，不把整省判为不可用；省级页面统一注明以官方实时审核为准。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

def load_lexicon(root: Any) -> dict:
    """读领域词表 config/lexicon.json；缺失/非法返回空结构（调用方必须安全降级，不猜）。"""
    path = Path(root) / "config" / "lexicon.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _lex(lexicon: dict | None, section: str) -> dict:
    part = (lexicon or {}).get(section)
    return part if isinstance(part, dict) else {}


def _lex_list(lexicon: dict | None, section: str, key: str) -> list[str]:
    raw = _lex(lexicon, section).get(key)
    if not isinstance(raw, list):
        return []
    return [str(x) for x in raw if str(x).strip()]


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


def extract_region_fact(body: str, lexicon: dict | None = None) -> str:
    """从详情正文逐字取地区字段行的值；词表缺失或未命中返回空串，不推断。

    字段标签来自 config/lexicon.json 的 regions.factLabels —— 骨架不写死任何
    行业字段名；词表为空时返回空串，调用方按 unknown 处理（不进任何地区页）。
    """
    labels = _lex_list(lexicon, "regions", "factLabels")
    if not labels:
        return ""
    for line in str(body or "").splitlines():
        text = line.strip()
        for label in labels:
            if text.startswith(label):
                return text[len(label):].strip()
    return ""


def parse_region_statement(text: str, cfg: dict | None = None,
                           lexicon: dict | None = None) -> dict:
    """地区原文 → {kind, raw, tokens}；kind ∈ allowlist|denylist|unknown。

    词表优先级：config/regions.json 的 rules（实例仓可覆盖）→ config/lexicon.json。
    两者都为空时返回 unknown（reason=lexicon-missing）—— 绝不把无法识别的口径
    当成排除清单，否则会把「仅 X 可用」误判成「排除 X 之外全部不可用」。
    """
    raw = str(text or "").strip()
    rules = _rules(cfg or {})
    if not raw:
        return {"kind": "unknown", "raw": raw, "tokens": [], "reason": "empty"}

    unknown_kw = [str(x) for x in (rules.get("unknownKeywords") or
                                   _lex_list(lexicon, "regions", "unknownKeywords"))
                  if str(x).strip()]
    for kw in unknown_kw:
        if kw in raw:
            return {"kind": "unknown", "raw": raw, "tokens": [], "reason": kw}

    allow_kw = [str(x) for x in (rules.get("allowKeywords") or
                                 _lex_list(lexicon, "regions", "allowKeywords"))
                if str(x).strip()]
    if not unknown_kw and not allow_kw:
        return {"kind": "unknown", "raw": raw, "tokens": [], "reason": "lexicon-missing"}
    matched = [kw for kw in allow_kw if kw in raw]
    kind = "allowlist" if matched else "denylist"

    body = raw
    for kw in matched:
        body = body.replace(kw, "")
    # 句式里的动词后缀（如「仅限某地区可用」）不是地名的一部分；不剥掉会让
    # 「某地区可用」走前缀匹配，被误判成市级限制。
    for suffix in _lex_list(lexicon, "regions", "verbSuffixes"):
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

    # 1) 精确命中省级名称/简称/别名：整省级不可用/可用。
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


def title_region_codes(nav: dict | None, cfg: dict | None = None) -> list[str]:
    """从商品标题提取省级专属地区码；词表来自 regions.json，不写死地名。

    A 类开关 ``rules.titleExclusive`` 开启时生效（默认关闭，骨架仓空字典天然无效）。
    规则：
    - 先匹配省级名称/简称/别名（长度 >= 2，排除「全国/中国/地区」等泛词）→ 全部命中均返回；
    - 无省级命中时才用市级别名兜底，按标题出现顺序取第一个市的所属省
      （如「成都玉林卡」中「玉林」是成都片区，不得误判为广西）；
    - 标题无地区词 → 空列表，调用方按正文口径处理，不臆造专属。
    """
    if not (nav or {}).get("title"):
        return []
    cfg = cfg or {}
    if not _rules(cfg).get("titleExclusive"):
        return []
    title = str(nav.get("title") or "")
    generic = {"全国", "中国", "地区"}
    # 省级别名优先：全取（如「仅发河南广东」→ 河南 + 广东）。
    province_hits: list[tuple[int, str]] = []
    for prov in _provinces(cfg):
        code = str(prov["code"])
        aliases = [prov.get("name"), prov.get("short")]
        aliases.extend(prov.get("aliases") or [])
        for alias in aliases:
            a = str(alias or "").strip()
            if len(a) < 2 or a in generic:
                continue
            pos = title.find(a)
            if pos >= 0:
                province_hits.append((pos, code))
                break
    if province_hits:
        return sorted({code for _, code in province_hits},
                      key=lambda c: min(pos for pos, x in province_hits if x == c))
    # 市级别名兜底：只取出现最早的一个，避免一卡跨两省。
    city_hits: list[tuple[int, str]] = []
    provinces = {str(p["code"]): p for p in _provinces(cfg)}
    for alias, code in (cfg.get("cityToProvince") or {}).items():
        a = str(alias or "").strip()
        if len(a) < 2 or str(code) not in provinces:
            continue
        pos = title.find(a)
        if pos >= 0:
            city_hits.append((pos, str(code)))
    if not city_hits:
        return []
    city_hits.sort()
    return [city_hits[0][1]]


def _card_ref(nav: dict) -> str:
    """桶内只存 navId；卡片详情由全站统一的 nav-cards-runtime 按 id 查表。"""
    return str(nav.get("navId") or "")


def _card_ref_id(value) -> str:
    """兼容 v1 的完整卡与 v2 的 id 引用，便于旧数据平滑过渡。"""
    return str(value.get("navId") or "") if isinstance(value, dict) else str(value or "")


def split_concat_provinces(token: str, cfg: dict | None = None) -> list[dict]:
    """连写省名（如「新疆西藏云南」）拆为多个省级归一结果。

    只命中 1 个省名时返回空列表：保持「省名+更细地名」的市级逻辑不变。
    命中 ≥2 个不同省名时按原文出现顺序拆开、均按整省级处理（不猜市级）。
    省名/简称/别名只取 regions.json 的省级字典，不引入城市别名。
    """
    cfg = cfg or {}
    alias_to_prov: dict[str, dict] = {}
    for prov in _provinces(cfg):
        for alias in [prov.get("name"), prov.get("short")]:
            alias_to_prov.update({str(a).strip(): prov for a in (alias or [])
                                  if len(str(a).strip()) >= 2})
        for alias in (prov.get("aliases") or []):
            a = str(alias or "").strip()
            if len(a) >= 2:
                alias_to_prov[a] = prov
    text = str(token or "")
    hits: dict[str, tuple[int, dict]] = {}
    for alias, prov in alias_to_prov.items():
        pos = text.find(alias)
        if pos < 0:
            continue
        code = str(prov["code"])
        if code not in hits or pos < hits[code][0]:
            hits[code] = (pos, prov)
    if len(hits) < 2:
        return []
    return [_province_view(prov, province_wide=True, matched=str(prov.get("short") or ""))
            for _, (_, prov) in sorted(hits.items(), key=lambda kv: kv[1][0])]


def classify_nav(nav: dict, fact_text: str, cfg: dict,
                 lexicon: dict | None = None) -> dict:
    """单条商品 → {kind, allowCodes, denyCodes, partialCodes, unmatched}。"""
    parsed = parse_region_statement(fact_text, cfg, lexicon)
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
        # 连写省名（新疆西藏云南）先拆；单省名走原归一（省名+市名 → 市级限制）。
        split = split_concat_provinces(token, cfg)
        regions_hit = split if split else ([r] if (r := normalize_region(token, cfg)) else [])
        if not regions_hit:
            result["unmatched"].append(token)
            continue
        for region in regions_hit:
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
                       cfg: dict | None = None,
                       lexicon: dict | None = None) -> dict:
    """构建期产出 B 类地区运行时数据：每省 available/blocked 卡片与统计。

    - cards 为已富化的 nav 卡片（与榜单同源），details_pages 为官方转录详情。
    - unknown 商品不进任何省；市级限制只记 partial，不把整省判为不可用。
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
        fact = extract_region_fact(by_nav_body.get(nav_id, ""), lexicon)
        classifications.append(classify_nav(nav, fact, cfg, lexicon))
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
            title_codes = title_region_codes(nav, cfg)
            if title_codes and code not in title_codes:
                # 标题省名专属：其他省一律不出现（正文 sentence 不得推翻标题专属）。
                blocked.append(_card_ref(nav))
                continue
            item = class_by_id.get(str(nav.get("navId")))
            if item is None or item["kind"] == "unknown":
                if title_codes:
                    # 标题专属且正文无地区口径：只进标题省、全省可办（不臆造市级限制）。
                    available.append(_card_ref(nav))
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
    # 未归一的地区片段必须暴露给审计：静默忽略会让该卡在所有省都被算作可办。
    unmatched: dict[str, list[str]] = {}
    for item in classifications:
        for token in item.get("unmatched") or []:
            unmatched.setdefault(str(token), []).append(item["navId"])
    rules = _rules(cfg)
    return {
        "schema": "regions-runtime/v2",
        "summary": {
            "provinceCount": len(province_views),
            "itemCount": len(classifications),
            "classified": kind_count,
            "unclassified": unclassified,
            "unmatchedTokens": unmatched,
            "disclaimer": str(rules.get("disclaimer") or
                              "地区口径依据官方详情整理，最终以官方实时审核为准。"),
        },
        "provinces": province_views,
    }
