"""真实网络工厂：仅显式启用时把 urllib+guard 包成 metrics provider 可用的 fetch_fn。

- 复用 collect.urllib_fetch（真实 HTTP，HTTPError 转响应）与 collectors.guard（限速/退避）。
- API 端点不走 robots：respectRobots=false、crawlDelayFallbackMs=0（避免 fallback 延迟干扰）。
- fetch_fn 签名 fn(url, opts) -> 响应对象（有 status_code/ok/text/json），对齐 bing.py/site_estimate.py。
"""
from __future__ import annotations

import json as _json
from typing import Any, Optional


class HttpResponse:
    """轻量响应包装：让 provider 用统一属性读 status/body。"""

    def __init__(self, raw: Any):
        if isinstance(raw, dict):
            self.status_code = int(raw.get("status") or 0)
            self.ok = bool(raw.get("ok", True)) and 200 <= self.status_code < 300 if self.status_code else bool(raw.get("ok", True))
            self.text = str(raw.get("text") or "")
            self.headers = raw.get("headers") or {}
        else:
            self.status_code = int(getattr(raw, "status_code", 0) or getattr(raw, "status", 0) or 0)
            self.text = str(getattr(raw, "text", "") or "")
            self.headers = getattr(raw, "headers", {}) or {}
            self.ok = bool(getattr(raw, "ok", False))
        self._payload = None

    def json(self):
        if self._payload is None:
            self._payload = _json.loads(self.text)
        return self._payload


def make_network_fetch(policy: Optional[dict] = None):
    """返回 (fetch_fn, guard)；未显式调用本工厂时 metrics 默认零网络。"""
    from collect import urllib_fetch
    from collectors import create_fetch_guard

    cfg = dict(policy or {})
    cfg["respectRobots"] = False
    cfg["crawlDelayFallbackMs"] = 0
    guard = create_fetch_guard(cfg, {"fetch_fn": urllib_fetch})

    def fetch_fn(url: str, opts: Any = None):
        resp = guard.request(url, opts or {})
        return HttpResponse(resp)

    return fetch_fn, guard


__all__ = ["HttpResponse", "make_network_fetch"]
