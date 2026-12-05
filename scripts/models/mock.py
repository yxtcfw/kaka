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
    "body", "cardDesc",                         # 文章 strict schema 三字段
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


def article_sample() -> dict:
    """文章 strict schema 的确定性样稿：只用于跑通字段与 500 字门禁。"""
    body = "\n\n".join((
        "适用前提：这篇样稿只用于验证文章产线的字段与门禁，不代表任何具体卡片的真实资费。正式写作时，先看材料是否给出这张卡的月租、通用流量、通话分钟、首充要求、合约期与发货地区。材料没有给出的字段，不补、不猜，也不把别家卡的参数挪过来。",
        "参数核对：把月租和通用流量放在同一组看，再单独核对首充、合约期、年龄范围和禁发地区。大流量并不是唯一判断标准，首充门槛和合约限制会改变实际成本；禁发地区决定你能不能办，而不是办完以后再问。定向流量也要和通用流量分开，避免把专属额度当成随时可用的流量。",
        "哪些人别办：如果材料里写明首充要求高、合约期长，或者发货地区排除了你所在的省份，就不适合直接办理。年龄不满足、要求预存后才能保留优惠、办理入口无法核对页面来源的，也不建议下结论。反过来，材料齐全、地区可发、限制能逐条对上的，才进入下一步比较。",
        "反常识点：页面标题里的低价和大流量，多数情况下只覆盖月租与通用流量两项，真正影响判断的是写在说明里的附加条件。样稿这里不使用任何具体数字，因为 mock 没有事实层；真实模型必须把每个数字绑定到 nav 详情页或干净事实字段，做不到就写材料未提供。",
        "结论：这张卡是否值得办，取决于你能不能接受材料里列出的限制，而不是只看宣传语。适合能核对全部参数、地区可发、并能接受首充与合约条件的人；不适合只看到低月租就下单、又不愿逐项核对办理条件的人。办理前把首充、合约、禁发地区和通用流量再核对一遍，比记住一句推荐更可靠。",
    ))
    return {
        "title": "测评避坑结构样稿：先看限制，再谈值不值得办",
        "body": body,
        "cardDesc": "测评避坑结构样稿：先核对限制，再判断是否适合办理。",
    }


def _is_article_schema(schema) -> bool:
    if not isinstance(schema, dict):
        return False
    props = schema.get("properties")
    return isinstance(props, dict) and {"title", "body", "cardDesc"} <= set(props)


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
        # 文章产线要求 strict 三字段；默认 grow 样本没有 body，此时切到文章样稿。
        # 保留注入数据优先，便于测试构造特定文章样本。
        if _is_article_schema(schema) and not str(data.get("body") or "").strip():
            data = {k: copy.deepcopy(v) for k, v in article_sample().items()
                    if k in MODEL_FIELDS}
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
