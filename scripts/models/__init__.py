"""模型调用模块（仅 Python3 标准库）。

复刻生产仓 kit.models 已验证纪律：
- 插件协议单方法 complete(messages, schema=None, max_tokens=None) -> (data, meta)；
  注册表 + 统一入口，新增供应商写一个模块并 register_model 即可，无 if provider == 分支。
- 默认 mock（零 key、零网络、确定性可复现）；真实 provider 只从 os.environ 读 key
  （云端 secrets 注入 / 本地 env var，一套路径），密钥永不进 git。
- 报告/状态只露 8 位指纹、错误脱敏；keypad 三档降级不静默伪造。

本批 M1 只落地底座；M2 再加 prompts/adapter 接入 grow 的 suggest_fn。
"""
from __future__ import annotations

from .adapter import ALLOWED_NODE, ALLOWED_TOP, FORBIDDEN, make_suggest_fn, normalize_suggestion
from .base import (MODEL_PROTOCOL, ModelError, fingerprint, missing_methods,
                   parse_json_content, redact)
from .dashscope import DashScopeModel
from .deepseek import DeepSeekModel
from .keypad import (COOLDOWN_SEC, Keypad, classify_error, empty_state, generate,
                     load_keys, load_state, save_state, state_path_for)
from .mock import MODEL_FIELDS, FORBIDDEN_FIELDS, MockModel, default_bundle
from .openai_compat import OpenAICompatModel
from .prompts import SYSTEM_PROMPT, build_grow_prompt
from .openrouter import OpenRouterModel

REGISTRY = {
    "mock": MockModel,
    "openrouter": OpenRouterModel,
    "deepseek": DeepSeekModel,
    "dashscope": DashScopeModel,
}


def register_model(name: str, factory) -> None:
    """登记/覆盖一个供应商工厂（工厂签名与类构造一致：**kwargs）。"""
    REGISTRY[str(name)] = factory


def available() -> list[str]:
    return sorted(REGISTRY)


def get_model(name: str, **kwargs):
    if name not in REGISTRY:
        raise KeyError(f"未登记的模型供应商: {name!r}（可用: {', '.join(available())}）")
    return REGISTRY[name](**kwargs)


def llm_status(provider="mock", env=None) -> dict:
    """只读 env 汇总可用 key 与指纹；绝不回显明文。mock 恒 available。"""
    import os
    env = os.environ if env is None else env
    if provider == "mock":
        return {"provider": provider, "available": True, "keys": 1, "fingerprint": ["mock"]}
    names = {
        "openrouter": ("OPENROUTER_API_KEYS", "OPENROUTER_API_KEY"),
        "deepseek": ("DEEPSEEK_API_KEYS", "DEEPSEEK_API_KEY"),
        "dashscope": ("DASHSCOPE_API_KEYS", "DASHSCOPE_API_KEY"),
    }.get(provider, ())
    keys = []
    for n in names:
        keys.extend(load_keys(n, env=env))
    return {"provider": provider, "available": bool(keys), "keys": len(keys),
            "fingerprint": [fingerprint(k) for k in keys]}


__all__ = [
    "MODEL_PROTOCOL", "ALLOWED_NODE", "ALLOWED_TOP", "FORBIDDEN",
    "FORBIDDEN_FIELDS", "MODEL_FIELDS", "REGISTRY", "COOLDOWN_SEC", "SYSTEM_PROMPT",
    "ModelError", "OpenAICompatModel", "MockModel", "OpenRouterModel",
    "DeepSeekModel", "DashScopeModel", "Keypad",
    "available", "build_grow_prompt", "classify_error", "default_bundle", "empty_state",
    "fingerprint", "generate", "get_model", "llm_status", "load_keys", "load_state",
    "make_suggest_fn", "missing_methods", "normalize_suggestion", "parse_json_content",
    "redact", "register_model", "save_state", "state_path_for",
]
