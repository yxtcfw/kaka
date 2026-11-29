"""site-estimate provider：DDG `site:<domain>` 收录数保守下限估算。

红线：estimated=true、note 明确「非真实曝光/点击、不可用于裁剪」；无 key。
默认零网络：未注入 fetch_fn 时显式 degraded，不自行联网。
经 guard 限速（API 端点不走 robots，respectRobots=false）。
"""
from __future__ import annotations

from typing import Any, Callable, Optional

from .normalize import utc_today

STAGE = "site-estimate"
DDG_ENDPOINT = "https://html.duckduckgo.com/html/?q="


def _extract_count(text: str) -> int:
    """从文本里保守提取结果条数；只数 URL 行，取下限不伪造。"""
    from urllib.parse import unquote_plus

    decoded = unquote_plus(text)
    count = decoded.count("result__a")
    if count == 0:
        count = decoded.count("https://")
    return max(0, min(count, 1000))


def fetch_site_estimate(
    config: dict,
    *,
    env: Any = None,
    fetch_fn: Optional[Callable] = None,
    guard: Any = None,
    domain: str = "",
    today: str = "",
    limit: int = 100,
) -> dict:
    """site: 估算：需 fetch_fn 注入；缺 domain 或缺 fetch_fn 显式降级。"""
    day = today or utc_today()
    site = str(domain or "").strip()
    base: dict[str, Any] = {
        "degraded": False, "reason": "", "rows": [],
        "fingerprint": "none", "estimated": True, "guard": None,
        "note": "零 key 的 site: 收录数保守估算（实际返回条数下限），非 GSC 曝光/点击真值；不可用于内容裁剪。",
    }
    if not site:
        base.update(degraded=True, reason="domain/siteUrl 为空，无法做 site: 估算")
        return base
    if not callable(fetch_fn):
        base.update(degraded=True, reason="未注入 fetch_fn，默认拒绝联网（site-estimate 需显式网络）")
        return base

    query = f"site:{site}"
    url = DDG_ENDPOINT + query.replace(" ", "+")
    try:
        if guard is not None and hasattr(guard, "request"):
            resp = guard.request(url, {"headers": {"User-Agent": "autoskill-metrics/1.0"}})
        else:
            resp = fetch_fn(url, {"headers": {"User-Agent": "autoskill-metrics/1.0"}})
        status = int(getattr(resp, "status_code", 0) or (resp.get("status") if isinstance(resp, dict) else 0) or 0)
        if status and not (200 <= status < 300):
            base.update(degraded=True, reason=f"site: 估算 HTTP {status}")
            return base
        if hasattr(resp, "text"):
            text = str(resp.text or "")
        elif isinstance(resp, dict):
            text = str(resp.get("text") or resp.get("body") or "")
        else:
            text = str(resp or "")
        hits = _extract_count(text)
        base["rows"] = [{
            "page": query,
            "impressions": hits,
            "clicks": 0,
            "avgPosition": 0,
            "collectedAt": day,
        }]
        if guard is not None and hasattr(guard, "get_stats"):
            base["guard"] = guard.get_stats()
        return base
    except Exception as exc:
        from .normalize import redact_key
        base.update(degraded=True, reason=f"site: 估算失败: {redact_key(exc)}")
        return base


__all__ = ["STAGE", "DDG_ENDPOINT", "fetch_site_estimate"]
