"""models.mock —— 确定性假模型（零网络、零 key、可幂等复现）。

用途：零网络跑通「门禁 → 模型 → 提案」全链，并为坏样本提供可复现输入。

纪律（复刻生产仓 mock.py 已验证行为）：
- 只返回模型该产出的字段白名单；脚本注入字段（id/questionId/author/byline/origin/url）
  一律丢弃，保证「模型不得自创署名/id/URL」在结构上成立。
- 骨架只保留脚本不保留数据内容：默认样本由内置确定性对象提供，
  也可通过 data 注入外部样本（测试用）。
"""
from __future__ import annotations

import copy

from .base import fingerprint

# 模型允许产出的字段白名单（脚本字段一律丢弃）。
# grow 提案场景实际使用 grouped/newNodes/note；其余为通用内容字段，供后续文章产线复用。
MODEL_FIELDS = (
    "grouped", "newNodes", "note",              # grow 提案
    "title", "summary", "contentMd", "tags", "citations", "bodyMd", "keyFacts",  # 文章/nav 短文
)
# 永不由模型产出：这些是脚本注入或人工决策字段。
FORBIDDEN_FIELDS = ("id", "questionId", "author", "byline", "origin", "url", "href")


def default_bundle() -> dict:
    """内置确定性样本：产一条最小 grow 提案，零外部数据文件依赖。"""
    return {
        "grouped": {},
        "newNodes": [{"label": "示例节点", "parent": "n0", "keywords": ["示例词"]}],
        "note": "mock 确定性样本（零网络、零 key）",
        # 以下脚本字段用于验证白名单丢弃
        "id": "should-be-dropped",
        "author": "should-be-dropped",
        "url": "https://should-be-dropped.example",
    }


class MockModel:
    """确定性模型：返回固定 JSON，不发网络请求、不读密钥。"""

    provider = "mock"

    def __init__(self, model="mock-deterministic", data=None, config=None, **_kwargs):
        self.model = model or "mock-deterministic"
        self._data = copy.deepcopy(data) if data is not None else None

    def _load(self) -> dict:
        return copy.deepcopy(self._data) if self._data is not None else default_bundle()

    def complete(self, messages, schema=None, max_tokens=None):
        payload = self._load()
        data = {k: copy.deepcopy(payload[k]) for k in MODEL_FIELDS if k in payload}
        if not data:
            raise ValueError("mock 样本无任何允许的字段")
        meta = {
            "provider": self.provider,
            "model": self.model,
            "usedKeyFingerprint": None,   # mock 无 key，指纹恒 None
            "keyFingerprint": fingerprint(None),
            "usage": None,
            "mock": True,
        }
        return data, meta


__all__ = ["MockModel", "MODEL_FIELDS", "FORBIDDEN_FIELDS", "default_bundle"]
