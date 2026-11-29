"""采集器抽象基类与统一数据结构。仅 Python3 标准库。

契约：fetch_fn(url, *, headers=None, timeout=None) -> str（响应文本）。
默认注入的 fetch_fn 决定是否发真实网络请求；本模块自身不发起任何网络调用。
"""
from __future__ import annotations

import abc
from typing import Callable, Dict, List, Optional

FetchFn = Callable[..., str]

DEFAULT_HEADERS = {
    "Accept": "*/*",
    "User-Agent": "autoskill-collector/2.0 (+bot)",
}


class CollectError(RuntimeError):
    """采集/解析失败，携带简短原因（用于降级留痕，不静默吞掉）。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class BaseCollector(abc.ABC):
    """平台适配器基类。子类实现 build_url / parse 即可接入流水线。"""

    name: str = ""
    source: str = ""
    endpoint: str = ""

    def __init__(self, config: Optional[dict] = None):
        cfg = dict(config or {})
        self.config = cfg
        self.endpoint = str(cfg.get("endpoint") or self.endpoint)
        self.enabled = bool(cfg.get("enabled", True))
        self.timeout = float(cfg.get("timeoutSec", 10) or 10)

    @abc.abstractmethod
    def build_url(self, query: str) -> str:
        """根据查询词构造请求 URL。"""
        raise NotImplementedError

    @abc.abstractmethod
    def parse(self, raw: str) -> List[str]:
        """从响应文本解析词条列表；失败抛 CollectError。"""
        raise NotImplementedError

    def headers(self) -> Dict[str, str]:
        headers = dict(DEFAULT_HEADERS)
        headers.update(self.config.get("headers") or {})
        return headers

    def fetch(self, query: str, fetch_fn: FetchFn) -> str:
        url = self.build_url(query)
        raw = fetch_fn(url, headers=self.headers(), timeout=self.timeout)
        if raw is None:
            raise CollectError("fetch_fn 返回空响应")
        return raw

    def collect(self, query: str, fetch_fn: FetchFn, collected_at: str) -> List[dict]:
        """采集单条查询，返回统一 item（term/source/query/collectedAt）。"""
        raw = self.fetch(query, fetch_fn)
        terms = self.parse(raw)
        return [
            {
                "term": str(term).strip(),
                "source": self.source or self.name,
                "query": query,
                "collectedAt": collected_at,
            }
            for term in terms
            if str(term).strip()
        ]
