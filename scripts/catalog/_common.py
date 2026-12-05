"""分销店铺数据源的共享工具：nav 卡片映射、去重与合并。

设计纪律：
- 只转录平台接口真实返回的字段，不推断、不编造、不补默认值。
- 归因/追踪参数不进 navId 与判重键（沿用 catalog.flowcard.url_key 的口径）。
- 幂等合并：已存在的 URL 不覆盖；source 字段标注来源平台便于审计。
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit, parse_qsl, urlencode, urlunsplit

_TRACKING = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "gbraid", "wbraid", "msclkid", "spm", "share_token",
}
# 平台身份参数不参与判重（同一商品在不同推广身份下应视为同一条）
_IDENTITY = {"token", "promoCode", "agent_id", "agentId", "mall_id", "from",
             "viewRole", "tk", "userid", "pudiD"}


def url_key(raw: str) -> str:
    """归一化 URL 判重键：去归因/身份参数，保路径与业务参数（含 hash 路由内的商品 ID）。

    hash 路由 SPA 的商品 ID 藏在 fragment 里（如 /#/pages/detail/index?goods_id=6409
    &promoCode=xxx）。旧实现整体丢弃 fragment，导致同域不同商品归一成同一个键。
    现在把 fragment 内的 query 也纳入同一套过滤：goods_id 等业务参数保留，
    token/promoCode/agent_id 等身份参数继续剔除。无 fragment 的普通 URL 行为不变。
    """
    try:
        parts = urlsplit(str(raw or "").strip())
    except ValueError:
        return str(raw or "").strip()
    q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
         if k not in _TRACKING and k not in _IDENTITY]
    frag = str(parts.fragment or "")
    if "?" in frag:
        frag_query = frag.split("?", 1)[1]
        q.extend((k, v) for k, v in parse_qsl(frag_query, keep_blank_values=True)
                 if k not in _TRACKING and k not in _IDENTITY)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(),
                       parts.path.rstrip("/"), urlencode(sorted(q)), ""))


def html_to_text(html: Any) -> str:
    """接口返回的富文本正文转纯文本（只做标签剥离与实体还原）。"""
    import html as html_mod
    text = re.sub(r"<br\s*/?>|</p>|</div>", "\n", str(html or ""), flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return html_mod.unescape(text).strip()


def text_value(value: Any) -> str:
    """接口字段转纯文本：列表/JSON 数组按顿号连接，不把 Python repr 泄漏进正文。"""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "、".join(p for p in (text_value(v) for v in value) if p)
    if isinstance(value, dict):
        return "、".join(p for p in (text_value(v) for v in value.values()) if p)
    text = str(value).strip()
    if text.startswith("[") and text.endswith("]"):
        parsed = None
        try:
            import json
            parsed = json.loads(text)
        except (ValueError, TypeError):
            try:
                import ast
                parsed = ast.literal_eval(text)
            except (ValueError, SyntaxError, TypeError):
                parsed = None
        if isinstance(parsed, list):
            return "、".join(p for p in (text_value(v) for v in parsed) if p)
    return html_to_text(text)


def clamp(text: Any, limit: int) -> str:
    s = html_to_text(text)
    return s if len(s) <= limit else s[:limit].rstrip() + "…"


# v5 契约：spec 只允许这些键，与 schemas/navlinks-v5.json 保持一致。
SPEC_KEYS = (
    "monthlyFee", "generalFlow", "directionalFlow", "voiceMinutes",
    "ageRange", "contractTerm", "delivery", "prepay", "restrictedAreas",
)


def spec(**values: Any) -> dict:
    """构造 v5 spec：只保留原文已有值，空值/零值直接省略整个键，不推断单位。"""
    out: dict[str, Any] = {}
    for key, value in values.items():
        if key not in SPEC_KEYS or value is None:
            continue
        if isinstance(value, (list, tuple)):
            cleaned = [p for p in (text_value(v) for v in value) if p]
            if cleaned:
                out[key] = cleaned
            continue
        text = text_value(value)
        if text and text not in {"0", "0.0"}:
            out[key] = text
    return out


# ---------------------------------------------------------------- 展示口径归一（纯函数，零网络）
# 根因：平台把「仅发/仅限/发货区域」这类白名单原文也塞进「禁发地区」字段，
# 下游一旦按「以下地区不办理：{原文}」渲染，语义就完全反了。统一在此纠偏，
# 生成源（objective_intro）与展示层（vertical 渲染前）共用同一套判定，避免漂移。

_ALLOW_MARKERS = ("仅发", "仅限", "仅支持", "仅可", "可办理",
                  "发货地区", "发货范围", "发货区域", "可发地区")


def is_allow_region(text: Any) -> bool:
    """地区原文是否为白名单口径（可发），而非真禁发清单。"""
    raw = text_value(text)
    return bool(raw) and any(marker in raw for marker in _ALLOW_MARKERS)


def normalize_region_intro(intro: Any, lexicon: dict | None = None) -> list[dict]:
    """纠偏 intro 分段：白名单口径不进「禁发地区」段，改正向「可发地区」。

    只改 title 含「禁发」且正文判为白名单的分段；其余原样保留（幂等）。
    lexicon 可覆盖标题文案，缺省用中文常量。
    """
    segs = intro if isinstance(intro, list) else []
    lex_pd = (lexicon or {}).get("productDetail") or {}
    titles = lex_pd.get("sectionTitles") or {}
    no_ship = str(titles.get("noShipAreas") or "禁发地区")
    allow_title = str(titles.get("allowAreas") or "可发地区")
    templates = lex_pd.get("templates") or {}
    # 词表模板形如「以下地区不办理：{value}」；取冒号前部分作为正文前缀，
    # 不能拿整串去 startswith（含 {value} 占位符永远匹配不上）。
    no_ship_tpl = str(templates.get("noShipLine") or "以下地区不办理：{value}").split("：", 1)[0]
    allow_tpl = str(templates.get("allowLine") or "可发地区：{value}").split("：", 1)[0]
    out: list[dict] = []
    for seg in segs:
        if not isinstance(seg, dict):
            out.append(seg)
            continue
        title = str(seg.get("title") or "")
        text = str(seg.get("text") or "")
        if no_ship in title and text.startswith(f"{no_ship_tpl}："):
            raw = text[len(no_ship_tpl) + 1:].rstrip("。").strip()
            if is_allow_region(raw):
                out.append({"title": allow_title, "text": f"{allow_tpl}：{raw}。"})
                continue
        out.append(seg)
    return out


def normalize_title(title: Any) -> str:
    """清洗标题尾部孤立的 ·/- 等分隔符（前端拼站点名会产生双间隔）。"""
    text = text_value(title).rstrip()
    while text and text[-1] in "·-–—、，, ":
        text = text[:-1].rstrip()
    return text


_MINUTE_RATE_RE = re.compile(r"\+(\d+(?:\.\d+)?)分钟")


def normalize_voice_text(text: Any) -> tuple[str, bool]:
    """把宣传语里「+0.19分钟」（单价漏写元）纠为「+0.19元/分钟」。

    返回 (清洗后文本, 是否发生改写)。只处理小于 1 的分钟数——包内通话分钟
    不会是小数，≥1 的如「+200分钟」是真实分钟数，原样保留。
    """
    raw = text_value(text)

    def repl(match: re.Match) -> str:
        number = float(match.group(1))
        return f"{match.group(1)}元/分钟" if 0 < number < 1 else match.group(0)

    cleaned = _MINUTE_RATE_RE.sub(repl, raw)
    return cleaned, cleaned != raw


_OPERATORS = ("移动", "联通", "电信", "广电")


def derive_operator(tags: list[str] | None = None, title: str = "",
                    summary: str = "") -> str:
    """从信源派生运营商（移动/联通/电信/广电）；判定不了返回空串（进未分类）。

    优先级：tags 中的显式运营商标签 > 标题 > 摘要。只认完整运营商词，不从
    平台名/域名推断，不编造。带「中国」前缀或「XX套餐」形态均能命中。
    """
    def find(text: str) -> str:
        s = str(text or "")
        for op in _OPERATORS:
            if op in s:
                return op
        return ""

    for tag in (tags or []):
        op = find(tag)
        if op:
            return op
    op = find(title)
    if op:
        return op
    return find(summary)


def make_nav(nav_id: str, title: str, summary: str, url: str,
             tags: list[str], source: str) -> dict:
    """统一 nav 卡片形状；字段缺失时空字符串，不编造。

    operator 由 derive_operator 从 tags/标题/摘要派生，判不出留空（未分类）。
    """
    clean_tags = [str(t) for t in (tags or []) if str(t).strip()]
    return {
        "navId": str(nav_id or ""),
        "title": str(title or "").strip(),
        "summary": str(summary or "").strip(),
        "url": str(url or "").strip(),
        "source": str(source or ""),
        "operator": derive_operator(clean_tags, title, summary),
        "tags": clean_tags,
    }


def dedupe(items: list[dict]) -> dict:
    """按归一化 URL 判重；无 URL 的条目剔除。"""
    seen: set[str] = set()
    kept: list[dict] = []
    duplicates = 0
    for item in items or []:
        url = str(item.get("url") or "").strip()
        if not url:
            duplicates += 1
            continue
        key = url_key(url)
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        kept.append(item)
    return {"items": kept, "duplicates": duplicates}


def merge_nav(existing: list[dict], fresh: list[dict],
              *, refresh_fields: tuple[str, ...] = ("url",)) -> dict:
    """幂等合并：同 navId 的存量条目按白名单字段刷新；fresh 内部仍按 URL 判重。

    办理链接等字段可能因信源修正而变化（如 haomifi 从后台 edit 路径换成 copy
    官方办理页）。若只按 URL 判重，旧条目不会被更新、新链接反而被当成新条目。
    这里先按 navId 回写 refresh_fields 中声明的字段，再对剩余条目做 URL 判重；
    navId 已存在的 fresh 条目一律跳过，不重复入库。
    """
    items = [dict(i) for i in (existing or [])]
    fresh_items = [dict(i) for i in (fresh or [])]
    existing_ids = {str(i.get("navId") or "") for i in items}
    fresh_by_id = {str(i.get("navId") or ""): i for i in fresh_items
                   if str(i.get("navId") or "")}
    refreshed: list[dict] = []
    refreshed_ids: set[str] = set()
    for item in items:
        nav_id = str(item.get("navId") or "")
        incoming = fresh_by_id.get(nav_id)
        if not incoming:
            continue
        changed = False
        for key in refresh_fields:
            if key in incoming and incoming.get(key) != item.get(key):
                item[key] = incoming[key]
                changed = True
        if changed:
            refreshed.append({"navId": nav_id,
                              **{k: item.get(k) for k in refresh_fields if k != "navId"}})
            refreshed_ids.add(nav_id)
    seen = {url_key(str(i.get("url") or "")) for i in items}
    added: list[dict] = []
    skipped = {"duplicate": 0, "noUrl": 0}
    for item in fresh_items:
        if str(item.get("navId") or "") in existing_ids:
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            skipped["noUrl"] += 1
            continue
        key = url_key(url)
        if key in seen:
            skipped["duplicate"] += 1
            continue
        seen.add(key)
        added.append(item)
    return {"items": items + added, "added": added, "refreshed": refreshed,
            "refreshed_ids": sorted(refreshed_ids), "skipped": skipped}


def list_sync_report(root, cfg: dict, *, source: str, fetched: dict,
                     deduped: dict, merged: dict, dry_run: bool,
                     nav_path=None) -> dict:
    """统一列表同步报告 + 原子写盘（仅 apply 且有新增时）。"""
    from pathlib import Path

    from tree.store import atomic_write_json, load_json

    root = Path(root)
    nav_path = Path(nav_path) if nav_path else root / "data" / "navlinks.json"
    report = {
        "stage": "sync-catalog",
        "source": source,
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
        "dryRun": bool(dry_run),
    }
    if not dry_run and (merged["added"] or merged.get("refreshed")):
        current = load_json(nav_path, {}) or {}
        doc = dict(current)
        doc["items"] = merged["items"]
        atomic_write_json(nav_path, doc)
        report["wrote"] = True
    else:
        report["wrote"] = False
    return report


def upsert_detail_pages(root, records: list[dict], *, source: str,
                        dry_run: bool = True) -> dict:
    """把列表接口转录的正文幂等写入 nav-details.json。

    - 只接受有 navId + 非空 body 的记录，正文逐字转录、不编造；
    - bodyHash 相同视为未变，避免重复写盘；
    - 不覆盖人工条目（source=manual / human 等保留原样）；
    - 默认 dry-run 零写盘。
    """
    import hashlib
    from pathlib import Path

    from tree.store import atomic_write_json, load_json

    root = Path(root)
    path = root / "data" / "nav-details.json"
    doc = load_json(path, {}) or {}
    pages = list(doc.get("pages") or [])
    by_nav = {str(p.get("navId") or ""): p for p in pages if isinstance(p, dict)}

    created = updated = unchanged = refused = 0
    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        nav_id = str(rec.get("navId") or "").strip()
        body = str(rec.get("body") or "").strip()
        if not nav_id or not body:
            refused += 1
            continue
        existing = by_nav.get(nav_id)
        if existing and str(existing.get("source") or "") in {"manual", "human"}:
            refused += 1
            continue
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        if existing and existing.get("bodyHash") == digest:
            unchanged += 1
            continue
        record = {
            "navId": nav_id,
            "title": str(rec.get("title") or ""),
            "body": body,
            "intro": rec.get("intro") or [],
            "bodyHash": digest,
            "productId": rec.get("productId"),
            "source": f"{source}-list-transcript",
        }
        if existing:
            by_nav[nav_id] = record
            updated += 1
        else:
            by_nav[nav_id] = record
            created += 1

    report = {
        "stage": "sync-catalog-detail", "source": source,
        "created": created, "updated": updated, "unchanged": unchanged,
        "refused": refused, "dryRun": bool(dry_run),
    }
    if not dry_run and (created or updated):
        next_doc = dict(doc)
        next_doc["pages"] = list(by_nav.values())
        next_doc["schema"] = doc.get("schema") or "nav-details/v1"
        atomic_write_json(path, next_doc)
        report["wrote"] = True
    else:
        report["wrote"] = False
    return report


def upsert_images(root, items: list[dict], *, sources: list[str] | None = None,
                  dry_run: bool = True) -> dict:
    """把各源列表接口转录的图片 URL 幂等合并进 nav-images.json。

    - 只接受有 navId + http(s) 图片 URL 的记录，不下载、不本地化；
    - 已存在的 navId 不覆盖（人工/原 nav 图优先）；
    - 默认 dry-run 零写盘。
    """
    from pathlib import Path

    from tree.store import atomic_write_json, load_json

    root = Path(root)
    path = root / "data" / "nav-images.json"
    doc = load_json(path, {}) or {}
    existing = list(doc.get("items") or [])
    seen = {str(i.get("navId") or "") for i in existing if isinstance(i, dict)}
    added: list[dict] = []
    refused = 0
    for item in items or []:
        if not isinstance(item, dict):
            continue
        nav_id = str(item.get("navId") or "").strip()
        image = str(item.get("image") or "").strip()
        if not nav_id or not image.startswith(("http://", "https://")):
            refused += 1
            continue
        if nav_id in seen:
            continue
        seen.add(nav_id)
        added.append({"navId": nav_id, "image": image})
    report = {
        "stage": "sync-images", "sources": sources or [],
        "added": len(added), "refused": refused, "total": len(existing) + len(added),
        "dryRun": bool(dry_run),
    }
    if not dry_run and added:
        next_doc = dict(doc)
        next_doc["items"] = existing + added
        next_doc["schema"] = doc.get("schema") or "nav-images/v1"
        atomic_write_json(path, next_doc)
        report["wrote"] = True
    else:
        report["wrote"] = False
    return report


def first_image_url(value: Any) -> str:
    """从字符串/列表/HTML 里取第一个 http(s) 图片 URL；无则空串，不编造。"""
    import re
    from html import unescape

    candidates: list[str] = []
    if isinstance(value, str):
        candidates.append(value)
    elif isinstance(value, (list, tuple)):
        candidates.extend(str(v) for v in value if v)
    elif isinstance(value, dict):
        candidates.extend(str(v) for v in value.values() if isinstance(v, str))
    url_re = re.compile(r"https?://[^\s'\"<>)]+\.(?:jpg|jpeg|png|webp)(?:\?[^\s'\"<>]*)?", re.I)
    for candidate in candidates:
        text = unescape(str(candidate))
        match = url_re.search(text)
        if match:
            return match.group(0)
    return ""
