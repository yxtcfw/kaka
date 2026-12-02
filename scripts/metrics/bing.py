"""Bing Webmaster provider：JSON/REST GetPageStats 真实曝光/点击回流。

- 端点 https://ssl.bing.com/webmaster/api.svc/json/GetPageStats（SOAP/POX 已退役）。
- key 只从 os.environ["BING_API_KEY"] 读（云端 secrets 注入 / 本地 env var）；缺 key 零网络降级。
- 报告只露 8 位指纹；错误文本中 key 与 apikey= 值一律脱敏为 ***。
- 解析 d[] 包装、/Date(ticks±0000)/ 日期、PageURL/Query 字段。
"""
from __future__ import annotations

from typing import Any, Callable, Optional
from urllib.parse import urlencode

from .normalize import bing_date, fingerprint, normalize_page, redact_key, utc_today
from .provider import ENV_BING_KEY, read_env

STAGE = "bing"
BING_ENDPOINT = "https://ssl.bing.com/webmaster/api.svc/json/GetPageStats"


def build_url(api_key: str, site_url: str) -> str:
    query = urlencode({"apikey": api_key, "siteUrl": site_url})
    return f"{BING_ENDPOINT}?{query}"


def parse_rows(raw_rows: Any, *, domain: str, today: str, limit: int = 100) -> list[dict]:
    """解析 Bing d[]；零数据行过滤；页面键归一；最多 limit 行。"""
    if not isinstance(raw_rows, list):
        return []
    rows: list[dict] = []
    for item in raw_rows:
        if not isinstance(item, dict):
            continue
        impressions = _num(item.get("Impressions"))
        clicks = _num(item.get("Clicks"))
        if impressions <= 0 and clicks <= 0:
            continue
        position = item.get("AvgClickPosition")
        if position in (None, ""):
            position = item.get("AvgImpressionPosition")
        rows.append({
            "page": normalize_page(
                item.get("PageURL") or item.get("Url") or item.get("Query") or "/",
                domain,
            ),
            "impressions": impressions,
            "clicks": clicks,
            "avgPosition": _num(position),
            "collectedAt": bing_date(item.get("Date"), today),
        })
        if len(rows) >= limit:
            break
    return rows


def _num(value: Any) -> float:
    try:
        number = float(value or 0)
        return number if number == number and abs(number) != float("inf") else 0.0
    except (TypeError, ValueError):
        return 0.0


def fetch_bing(
    config: dict,
    *,
    env: Any = None,
    fetch_fn: Optional[Callable] = None,
    guard: Any = None,
    domain: str = "",
    today: str = "",
    limit: int = 100,
) -> dict:
    """真实 Bing 回流；缺 key 或缺 fetch_fn 显式降级，零网络。"""
    day = today or utc_today()
    key = read_env(env, key=ENV_BING_KEY)
    fp = fingerprint(key)
    base: dict[str, Any] = {
        "degraded": False, "reason": "", "rows": [],
        "fingerprint": fp, "estimated": False, "guard": None,
        "note": "Bing Webmaster 真实回流；estimated=false；站点须已在 Bing Webmaster Tools 验证。",
    }
    if not key:
        base.update(degraded=True, reason=f"缺少 {ENV_BING_KEY} 环境变量，跳过 Bing 真实回流")
        return base
    if not domain:
        base.update(degraded=True, reason="siteUrl/domain 为空，无法构造 siteUrl")
        return base
    if not callable(fetch_fn):
        base.update(degraded=True, reason="未注入 fetch_fn，默认拒绝联网（Bing 需显式网络）")
        return base

    url = build_url(key, domain)
    try:
        if guard is not None and hasattr(guard, "request"):
            resp = guard.request(url, {"headers": {"Content-Type": "application/json; charset=utf-8"}})
        else:
            resp = fetch_fn(url, {"headers": {"Content-Type": "application/json; charset=utf-8"}})
        status = int(getattr(resp, "status_code", 0) or (resp.get("status") if isinstance(resp, dict) else 0) or 0)
        ok = bool(getattr(resp, "ok", False) or (resp.get("ok") if isinstance(resp, dict) else False))
        if (status and not (200 <= status < 300)) or (status and not ok):
            err_text = getattr(resp, "text", "") if not isinstance(resp, dict) else resp.get("text", "")
            base.update(degraded=True, reason=f"Bing API HTTP {status}: {redact_key(err_text, key)}")
            return base
        if hasattr(resp, "json") and callable(resp.json):
            payload = resp.json()
        elif isinstance(resp, dict):
            payload = resp.get("json") or resp
        else:
            import json
            payload = json.loads(str(resp))
        if isinstance(payload, dict) and payload.get("ErrorCode"):
            base.update(degraded=True, reason=f"Bing API {payload.get('ErrorCode')}: {redact_key(payload.get('Message'), key)}")
            return base
        raw = payload.get("d") if isinstance(payload, dict) else None
        rows = parse_rows(raw, domain=domain, today=day, limit=limit)
        base["rows"] = rows
        if not rows:
            # 请求成功但零行：不算协议降级，但必须留痕，否则状态报告看不出
            # 「站点未验证/未收录」。是否置 degraded 由 provider 层按策略决定。
            base["reason"] = "Bing 返回 0 行：站点可能未验证/未收录"
        if guard is not None and hasattr(guard, "get_stats"):
            base["guard"] = guard.get_stats()
        else:
            base["guard"] = {"provider": "bing", "keyFingerprint": fp}
        return base
    except Exception as exc:
        base.update(degraded=True, reason=f"Bing API 请求失败: {redact_key(exc, key)}")
        return base


__all__ = ["STAGE", "BING_ENDPOINT", "build_url", "parse_rows", "fetch_bing"]
