"""采集防风控封装（Python3 标准库，同步版）。

设计纪律（对齐生产仓 fetch-guard.js）：
- 所有 I/O 通过依赖注入；未注入 fetch_fn 时硬拒绝联网。
- 默认虚拟时钟：sleep_fn 只推进计数，now_fn 返回虚拟毫秒 → 零网络可自测。
- mock 链路不经过 guard；真实 provider 必须经 guard 发请求。
- 任何拒绝/超时/失败都抛带 reason 的异常，由上层 collect 写 meta.degraded。

注入契约：
  fetch_fn(url, *, headers, timeout, method) -> str | dict
  sleep_fn(ms) -> None；now_fn() -> ms；random_fn() -> float[0,1)
  robots_txt_fn(origin) -> str
"""
from __future__ import annotations

import math
import random as _random
from email.utils import parsedate_to_datetime
from typing import Callable, Optional
from urllib.parse import urlparse

DEFAULT_POLICY = {
    "schema": "rules/collect-policy/v1",
    "enabled": True,
    "userAgent": "autoskill-collector/2.0 (+bot)",
    "userAgentToken": "autoskill-collector",
    "timeoutMs": 10000,
    "rpm": 60,
    "minIntervalMs": 300,
    "jitterMs": 150,
    "maxRetries": 1,
    "backoffBaseMs": 1000,
    "backoffMaxMs": 10000,
    "concurrency": 2,
    "respectRobots": True,
    "crawlDelayFallbackMs": 300,
    "retryStatuses": [429, 500, 502, 503, 504],
}


class GuardDenied(RuntimeError):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"fetch guard denied: {reason}{(' (' + detail + ')') if detail else ''}")
        self.reason = reason
        self.detail = detail


class GuardTimeout(RuntimeError):
    def __init__(self, detail: str = ""):
        super().__init__(f"fetch guard timeout: {detail}")
        self.reason = "timeout"
        self.detail = detail


class GuardError(RuntimeError):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"fetch guard error: {reason}{(' (' + detail + ')') if detail else ''}")
        self.reason = reason
        self.detail = detail


def _num(value, fallback, low, high):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(number):
        return fallback
    return min(high, max(low, number))


def _header_of(headers, name):
    if not headers:
        return None
    if hasattr(headers, "get"):
        target = name.lower()
        for key in headers.keys():
            if str(key).lower() == target:
                return headers[key]
        return None
    return None


def normalize_response(resp) -> dict:
    """把注入的 fetch_fn 返回值统一成 {status, text, headers}。"""
    if isinstance(resp, str):
        return {"status": 200, "text": resp, "headers": {}}
    if isinstance(resp, dict):
        status = int(resp.get("status") or 0)
        text = resp.get("text")
        if text is None:
            text = resp.get("body") or ""
        return {
            "status": status,
            "text": str(text),
            "headers": resp.get("headers") or {},
        }
    if hasattr(resp, "status"):
        return {
            "status": int(getattr(resp, "status", 0) or 0),
            "text": str(getattr(resp, "text", "") or ""),
            "headers": getattr(resp, "headers", {}) or {},
        }
    raise GuardError("bad-response", type(resp).__name__)


# ---- robots.txt 解析与判定（具体 UA 优先；Allow/Disallow 最长前缀胜出）----
def parse_robots(text) -> dict:
    groups = []
    current = None
    for raw in str(text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip()
        if key == "user-agent":
            ua = value.lower()
            group = next((g for g in groups if ua in g["userAgents"]), None)
            if group is None:
                group = {
                    "userAgents": [], "allow": [],
                    "disallow": [], "crawlDelayMs": None,
                }
                groups.append(group)
            group["userAgents"].append(ua)
            current = group
        elif current is None:
            continue
        elif key == "allow":
            current["allow"].append(value)
        elif key == "disallow":
            if value:
                current["disallow"].append(value)
        elif key == "crawl-delay":
            try:
                current["crawlDelayMs"] = max(0.0, float(value) * 1000)
            except (TypeError, ValueError):
                pass
    return {"groups": groups}


def _match_group(groups, ua):
    lower = str(ua or "").lower()
    token = lower.split("/")[0].split()[0] if lower.strip() else ""
    best = None
    best_len = -1
    for group in groups:
        for agent in group["userAgents"]:
            if agent == "*":
                if best is None:
                    best = group
                continue
            if agent in lower or agent in token or token in agent:
                if len(agent) > best_len:
                    best = group
                    best_len = len(agent)
    return best


def _path_allowed(group, pathname):
    best_len = -1
    allowed = True
    for rule in group["disallow"]:
        if pathname.startswith(rule) and len(rule) > best_len:
            best_len = len(rule)
            allowed = False
    for rule in group["allow"]:
        if pathname.startswith(rule) and len(rule) > best_len:
            best_len = len(rule)
            allowed = True
    return allowed


def robots_allowed(text, url, ua) -> dict:
    if not text:
        return {"allowed": True, "crawlDelayMs": 0, "matched": None, "checked": False}
    groups = parse_robots(text)["groups"]
    group = _match_group(groups, ua)
    if group is None:
        return {"allowed": True, "crawlDelayMs": 0, "matched": None, "checked": True}
    try:
        pathname = urlparse(url).path or "/"
    except (ValueError, TypeError):
        pathname = "/"
    return {
        "allowed": _path_allowed(group, pathname),
        "crawlDelayMs": group["crawlDelayMs"] or 0,
        "matched": list(group["userAgents"]),
        "checked": True,
    }


class FetchGuard:
    def __init__(self, policy=None, deps=None):
        deps = deps or {}
        cfg = dict(DEFAULT_POLICY)
        cfg.update(policy or {})
        cfg["enabled"] = cfg.get("enabled") is not False
        cfg["timeoutMs"] = _num(cfg.get("timeoutMs"), 10000, 1, 120000)
        cfg["rpm"] = _num(cfg.get("rpm"), 12, 1, 600)
        cfg["minIntervalMs"] = _num(cfg.get("minIntervalMs"), 1000, 0, 600000)
        cfg["jitterMs"] = _num(cfg.get("jitterMs"), 500, 0, 60000)
        cfg["maxRetries"] = int(_num(cfg.get("maxRetries"), 2, 0, 5))
        cfg["backoffBaseMs"] = _num(cfg.get("backoffBaseMs"), 1000, 0, 600000)
        cfg["backoffMaxMs"] = _num(cfg.get("backoffMaxMs"), 10000, 0, 600000)
        cfg["concurrency"] = int(_num(cfg.get("concurrency"), 2, 1, 16))
        cfg["crawlDelayFallbackMs"] = _num(cfg.get("crawlDelayFallbackMs"), 0, 0, 600000)
        statuses = cfg.get("retryStatuses")
        cfg["retryStatuses"] = (
            [int(x) for x in statuses]
            if isinstance(statuses, list)
            else list(DEFAULT_POLICY["retryStatuses"])
        )
        self.config = cfg

        self._fetch_fn = deps.get("fetch_fn") if callable(deps.get("fetch_fn")) else None
        self._random_fn = deps.get("random_fn") if callable(deps.get("random_fn")) else _random.random
        self._robots_txt_fn = deps.get("robots_txt_fn") if callable(deps.get("robots_txt_fn")) else None
        self._fixed_robots = deps.get("robots_txt") if isinstance(deps.get("robots_txt"), str) else None

        self._clock = {"t": 0.0}
        self._now_fn = deps.get("now_fn") if callable(deps.get("now_fn")) else (lambda: self._clock["t"])
        self._sleep_fn = (
            deps.get("sleep_fn")
            if callable(deps.get("sleep_fn"))
            else (lambda ms: self._clock.__setitem__("t", self._clock["t"] + float(ms)))
        )

        self.stats = {
            "requests": 0, "retries": 0, "waitsMs": 0, "denied": 0,
            "timeouts": 0, "robotsChecked": 0, "concurrencyPeak": 1,
            "errors": 0, "externalCalls": 0,
        }
        self._window = []
        self._last_at = None
        self._robots_cache = {}

    def get_stats(self) -> dict:
        return dict(self.stats)

    def reset_stats(self) -> None:
        for key in self.stats:
            self.stats[key] = 0
        self.stats["concurrencyPeak"] = 1

    def _throttle(self, extra_ms=0.0):
        extra = float(extra_ms)
        if self._last_at is not None:
            extra += math.floor(self._random_fn() * self.config["jitterMs"])
        for _ in range(10):
            now = float(self._now_fn())
            self._window = [x for x in self._window if now - x < 60000]
            wait = 0.0
            if len(self._window) >= self.config["rpm"]:
                wait = max(wait, 60000 - (now - self._window[0]))
            if self._last_at is not None:
                wait = max(wait, self.config["minIntervalMs"] - (now - self._last_at))
            wait = max(wait, extra)
            if wait <= 0:
                self._window.append(now)
                self._last_at = now
                return
            self._sleep_fn(wait)
            self.stats["waitsMs"] += wait
            extra = 0.0
        raise GuardError("throttle-loop", "限速等待未收敛")

    def _backoff(self, attempt, resp):
        retry_after = _header_of((resp or {}).get("headers"), "retry-after")
        ms = None
        if retry_after not in (None, ""):
            try:
                ms = float(retry_after) * 1000
            except (TypeError, ValueError):
                try:
                    parsed = parsedate_to_datetime(str(retry_after)).timestamp() * 1000
                    ms = max(0.0, parsed - float(self._now_fn()))
                except (TypeError, ValueError, OverflowError):
                    ms = None
        if ms is None:
            ms = min(
                self.config["backoffBaseMs"] * (2 ** attempt),
                self.config["backoffMaxMs"],
            )
        ms = max(0.0, ms + math.floor(self._random_fn() * self.config["jitterMs"]))
        if ms > 0:
            self._sleep_fn(ms)
            self.stats["waitsMs"] += ms

    def _robots_for(self, url):
        if not self.config["respectRobots"]:
            return {
                "allowed": True,
                "crawlDelayMs": self.config["crawlDelayFallbackMs"],
                "matched": None,
                "checked": False,
            }
        text = self._fixed_robots
        if text is None and self._robots_txt_fn:
            origin = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
            if origin not in self._robots_cache:
                try:
                    self._robots_cache[origin] = self._robots_txt_fn(origin) or ""
                except Exception:
                    self._robots_cache[origin] = ""
            text = self._robots_cache[origin]
        verdict = robots_allowed(
            text, url, self.config["userAgentToken"] or self.config["userAgent"]
        )
        self.stats["robotsChecked"] += 1 if verdict["checked"] else 0
        verdict["crawlDelayMs"] = (
            verdict["crawlDelayMs"] or self.config["crawlDelayFallbackMs"] or 0
        )
        return verdict

    def _core(self, url, opts, skip_robots=False):
        if not self.config["enabled"]:
            raise GuardDenied("disabled", "collect-policy.enabled=false")
        if self._fetch_fn is None:
            raise GuardError("no-fetchFn", "guard refuses real network by default")
        opts = opts or {}
        verdict = (
            {"allowed": True, "crawlDelayMs": 0, "checked": False}
            if skip_robots else self._robots_for(url)
        )
        if not verdict["allowed"]:
            self.stats["denied"] += 1
            raise GuardDenied("robots", url)
        self._throttle(verdict["crawlDelayMs"])

        last_error = None
        for attempt in range(self.config["maxRetries"] + 1):
            headers = {"User-Agent": self.config["userAgent"]}
            headers.update(opts.get("headers") or {})
            try:
                raw = self._fetch_fn(
                    url,
                    headers=headers,
                    timeout=opts.get("timeout") or self.config["timeoutMs"] / 1000,
                    method=opts.get("method") or "GET",
                )
            except Exception as exc:
                message = str(exc)
                timed_out = (
                    type(exc).__name__ in ("TimeoutError", "socket.timeout")
                    or "timeout" in message.lower()
                    or "abort" in message.lower()
                )
                last_error = GuardTimeout(url) if timed_out else GuardError("network", message[:160])
                if timed_out:
                    self.stats["timeouts"] += 1
                if attempt < self.config["maxRetries"]:
                    self.stats["retries"] += 1
                    self._backoff(attempt, None)
                    continue
                self.stats["errors"] += 1
                raise last_error

            resp = normalize_response(raw)
            self.stats["requests"] += 1
            if (
                resp["status"] in self.config["retryStatuses"]
                and attempt < self.config["maxRetries"]
            ):
                self.stats["retries"] += 1
                self._backoff(attempt, resp)
                continue
            if resp["status"] >= 400:
                self.stats["errors"] += 1
                raise GuardError(f"http-{resp['status']}", url)
            return {
                "ok": True,
                "status": resp["status"],
                "url": url,
                "text": resp["text"],
                "headers": resp["headers"],
                "attempts": attempt + 1,
                "robots": verdict,
            }
        self.stats["errors"] += 1
        raise last_error or GuardError("exhausted", url)

    def request(self, url, opts=None):
        return self._core(url, opts or {}, False)

    def raw_request(self, url, opts=None):
        """取 robots.txt 自身：遵守限速但不查 robots，避免递归。"""
        return self._core(url, opts or {}, True)

    def throttle_only(self):
        if not self.config["enabled"]:
            raise GuardDenied("disabled", "collect-policy.enabled=false")
        self._throttle(0)
        self.stats["externalCalls"] += 1


def create_fetch_guard(policy=None, deps=None) -> FetchGuard:
    return FetchGuard(policy, deps)


__all__ = [
    "DEFAULT_POLICY", "FetchGuard", "GuardDenied", "GuardTimeout", "GuardError",
    "create_fetch_guard", "normalize_response", "parse_robots", "robots_allowed",
]
