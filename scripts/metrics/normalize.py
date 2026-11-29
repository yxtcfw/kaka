"""metrics/v1 契约：页面键归一化、Bing 日期解析、key 脱敏与指纹。

纯标准库、无副作用。对齐生产仓 fetch-metrics.js / prune.js 已验证语义：
- normalize_page：完整 URL → /blog/xxx.html、/nav/xxx.html；站外 URL 只取 pathname。
- bing_date：/Date(ticks±0000)/ → YYYY-MM-DD；兼容裸 YYYY-MM-DD。
- redact_key / fingerprint：报告只露 8 位指纹，错误文本 key 一律替换为 ***。
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import urlsplit

METRICS_SCHEMA = "metrics/v1"
_PAGE_MAX = 300
_DATE_RE = re.compile(r"/Date\((-?\d+)(?:[+-]\d{4})?\)/")
_BARE_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def utc_today(now_fn=None) -> str:
    """当前 UTC 日期 YYYY-MM-DD；可注入时钟。"""
    if callable(now_fn):
        return str(now_fn())[:10]
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def normalize_page(value: Any, domain: Optional[str] = None) -> str:
    """把任意 URL/路径归一到站内页面键。

    对齐生产仓 normalizeBingPage：站内域名保留 path+去 query，站外只取 pathname；
    非 URL 字符串按站内路径处理；统一去尾斜杠、截断 300。
    """
    text = str(value or "").strip()
    if not text:
        return "/"
    if re.match(r"^https?://", text, flags=re.I):
        try:
            parts = urlsplit(text)
            host = (parts.hostname or "").lower()
            site_host = str(domain or "").strip().lower().lstrip(".")
            if site_host.startswith("www."):
                site_host = site_host[4:]
            if host.startswith("www."):
                host = host[4:]
            if site_host and host == site_host:
                text = parts.path or "/"
            else:
                text = parts.path or "/"
        except ValueError:
            text = "/"
    if not text.startswith("/"):
        text = "/" + text
    text = text.split("?", 1)[0].split("#", 1)[0]
    if len(text) > 1:
        text = text.rstrip("/") or "/"
    return text[:_PAGE_MAX] or "/"


def bing_date(value: Any, today: Optional[str] = None) -> str:
    """解析 Bing /Date(ticks)/ 或裸日期；失败回退 today。"""
    raw = str(value or "")
    match = _DATE_RE.search(raw)
    if match:
        try:
            return datetime.fromtimestamp(
                int(match.group(1)) / 1000, tz=timezone.utc
            ).strftime("%Y-%m-%d")
        except (ValueError, OSError, OverflowError):
            return today or utc_today()
    bare = _BARE_DATE_RE.match(raw)
    if bare:
        return bare.group(0)
    return today or utc_today()


def fingerprint(key: Any) -> str:
    """8 位 SHA256 指纹；空 key 返回 none。"""
    text = str(key or "").strip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8] if text else "none"


def redact_key(text: Any, key: Any = None) -> str:
    """错误文本脱敏：key 本体与 apikey= 查询值替换为 ***。"""
    out = str(text or "")[:500]
    raw = str(key or "").strip()
    if raw:
        out = "***".join(out.split(raw))
    return re.sub(r"([?&]apikey=)[^&\s\"']+", r"\1***", out, flags=re.I)


def normalize_rows(rows: Any, *, domain: Optional[str] = None, today: Optional[str] = None) -> list[dict]:
    """归一化回流行：过滤零数据、校验字段、页面键归一、去重（同页取较大曝光）。"""
    if not isinstance(rows, list):
        return []
    day = today or utc_today()
    merged: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        impressions = _number(row.get("impressions"))
        clicks = _number(row.get("clicks"))
        if impressions <= 0 and clicks <= 0:
            continue
        page = normalize_page(row.get("page") or row.get("Url") or row.get("Query") or "/", domain)
        position = _number(row.get("avgPosition"))
        collected = str(row.get("collectedAt") or day)[:10]
        candidate = {
            "page": page,
            "impressions": impressions,
            "clicks": clicks,
            "avgPosition": round(position, 1),
            "collectedAt": collected,
        }
        existing = merged.get(page)
        if existing is None or candidate["impressions"] > existing["impressions"]:
            merged[page] = candidate
    return [merged[key] for key in sorted(merged)]


def _number(value: Any) -> float:
    try:
        number = float(value or 0)
        return number if number == number and abs(number) != float("inf") else 0.0
    except (TypeError, ValueError):
        return 0.0


def make_metrics_doc(
    provider: str,
    rows: list,
    *,
    estimated: bool = False,
    note: str = "",
    domain: Optional[str] = None,
    today: Optional[str] = None,
) -> dict:
    """构造 metrics/v1 文档；行统一经 normalize_rows 过滤。"""
    return {
        "schema": METRICS_SCHEMA,
        "provider": str(provider or ""),
        "estimated": bool(estimated),
        "note": str(note or ""),
        "rows": normalize_rows(rows, domain=domain, today=today),
    }


def make_summary(
    stage: str,
    provider: str,
    *,
    rows: int,
    estimated: bool = False,
    degraded: bool = False,
    reason: str = "",
    key_fingerprint: str = "none",
    guard: Any = None,
) -> dict:
    """构造可进 git 的脱敏摘要：无明细、无 key、无 URL 查询串。"""
    summary: dict[str, Any] = {
        "stage": stage,
        "provider": str(provider or ""),
        "rows": int(rows),
        "estimated": bool(estimated),
        "degraded": bool(degraded),
        "reason": redact_key(reason),
        "keyFingerprint": str(key_fingerprint or "none"),
    }
    if guard is not None:
        summary["guard"] = guard
    return summary


def validate_metrics_doc(doc: Any) -> list[str]:
    """返回契约错误列表；空列表表示合法。"""
    errors: list[str] = []
    if not isinstance(doc, dict):
        return ["doc-not-object"]
    if doc.get("schema") != METRICS_SCHEMA:
        errors.append("bad-schema")
    if not isinstance(doc.get("rows"), list):
        errors.append("rows-not-list")
    else:
        for index, row in enumerate(doc["rows"]):
            if not isinstance(row, dict):
                errors.append(f"row-{index}-not-object")
                continue
            for field in ("page", "impressions", "clicks", "avgPosition", "collectedAt"):
                if field not in row:
                    errors.append(f"row-{index}-missing-{field}")
    return errors


__all__ = [
    "METRICS_SCHEMA", "normalize_page", "bing_date", "fingerprint", "redact_key",
    "normalize_rows", "make_metrics_doc", "make_summary", "validate_metrics_doc", "utc_today",
]
