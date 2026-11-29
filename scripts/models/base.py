"""models.base —— 模型插件公共契约（仅 Python3 标准库）。

复刻生产仓 kit.models.base 已验证纪律：
- 插件协议单方法 complete(messages, schema=None, max_tokens=None) -> (data, meta)；
  任何实现该方法的对象都能注册，生产代码不出现 if provider == ... 分支。
- 密钥指纹 sha256 前 8 位，日志/状态只允许出现指纹，绝不落明文。
- parse_json_content 容忍 ```json 围栏与前后说明文字；解析失败显式 ModelError。
- ModelError.kind 决定 keypad 轮换策略：key（鉴权/额度/限流）/ model（模型/网络）/ unknown。

本模块零网络、零写盘，可被单测安全导入。
"""
from __future__ import annotations

import hashlib
import json
import re

# 插件协议：一个方法即可，避免过度设计
MODEL_PROTOCOL = ("complete",)


class ModelError(Exception):
    """provider 调用失败。

    kind 决定轮换策略：
      - "key"    ：当前 key 不可用（鉴权/额度/限流）→ 冷却后换同供应商下一条 key
      - "model"  ：模型/网络不可用 → 换同供应商下一个模型，再换供应商
      - "unknown"：无法判定，按 model 级处理（换路径，避免死循环）
    kind 为空时由 keypad.classify_error 依据 status/body/code 推断。
    """

    def __init__(self, message="", status=None, code=None, body="", kind=None):
        super().__init__(message or code or body or "model error")
        self.status = status
        self.code = code or (f"http_{status}" if status else "unknown")
        self.body = (body or "")[:800]
        self.kind = kind

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "code": self.code,
            "kind": self.kind,
            "body": self.body[:200],
        }


def fingerprint(value: str | None) -> str | None:
    """密钥指纹：sha256 前 8 位。日志与状态文件只允许出现这个值。"""
    if not value:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def redact(value: str | None) -> str:
    """对外展示用的安全标识：绝不回显明文。"""
    return fingerprint(value) or "none"


def parse_json_content(content) -> dict:
    """从模型回复里抽出 JSON 对象：容忍 ```json 围栏与前后解释文字。"""
    if isinstance(content, dict):
        return content
    text = (content or "").strip()
    if not text:
        raise ModelError("empty model content", code="empty_content", kind="model")
    fence = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ModelError(f"model content is not JSON: {exc}",
                             code="bad_json", kind="model") from exc
    raise ModelError("model content has no JSON object", code="bad_json", kind="model")


def missing_methods(plugin) -> list[str]:
    """返回插件缺少的协议方法（空列表表示合规）。"""
    return [m for m in MODEL_PROTOCOL if not callable(getattr(plugin, m, None))]


__all__ = [
    "MODEL_PROTOCOL", "ModelError", "fingerprint", "redact",
    "parse_json_content", "missing_methods",
]
