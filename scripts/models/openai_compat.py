"""models.openai_compat —— OpenAI 兼容 /chat/completions 通用实现。

OpenRouter / DeepSeek / DashScope 兼容模式都走这套协议，差异只在 base_url。
只用标准库 urllib，无第三方依赖。

安全约定（复刻生产仓已验证纪律）：
- key 只从构造参数（由 keypad 从 os.environ 读取后传入）来，绝不写入任何文件；
- 网络请求经注入的 fetch_fn（默认 urllib.request.urlopen），单测零网络；
- 异常信息只保留 status/code 与截断 body，脱敏后便于诊断，不落明文 key。
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request

from .base import ModelError, parse_json_content


class OpenAICompatModel:
    provider = "openai-compat"
    default_base_url = ""

    def __init__(self, model=None, api_key=None, base_url=None, timeout=120,
                 max_tokens=4000, temperature=0.4, config=None, fetch_fn=None, **_kwargs):
        cfg = config or {}
        models = cfg.get("models") or []
        self.model = model or (models[0] if models else "default")
        self.api_key = api_key
        self.base_url = (base_url or cfg.get("baseUrl") or self.default_base_url).rstrip("/")
        self.timeout = int(cfg.get("timeoutSec") or timeout or 120)
        self.max_tokens = int(cfg.get("maxTokens") or max_tokens or 4000)
        self.temperature = float(cfg.get("temperature", temperature if temperature is not None else 0.4))
        self.json_mode = bool(cfg.get("jsonMode", True))
        self.structured_outputs = bool(cfg.get("structuredOutputs", False))
        self.schema_name = str(cfg.get("schemaName") or "structured_response")
        self.fetch_fn = fetch_fn or urllib.request.urlopen

    # -- HTTP ---------------------------------------------------------------
    def endpoint(self) -> str:
        return f"{self.base_url}/chat/completions"

    def headers(self) -> dict:
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        # OpenRouter 建议带来源标识（可选，不影响鉴权）
        if self.provider == "openrouter":
            h["HTTP-Referer"] = "https://yxtcfw.cn/autoskill/"
            h["X-Title"] = "autoskill-content-factory"
        return h

    def payload(self, messages, schema=None, max_tokens=None) -> dict:
        body = {
            "model": self.model,
            "messages": list(messages or []),
            "temperature": self.temperature,
            "max_tokens": int(max_tokens or self.max_tokens),
        }
        if schema is not None and self.structured_outputs:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": self.schema_name, "strict": True, "schema": schema},
            }
            # 只路由到支持 response_format 的端点，避免 strict schema 被当成提示词。
            body["provider"] = {"require_parameters": True}
        elif schema is not None and self.json_mode:
            body["response_format"] = {"type": "json_object"}
        return body

    def _post(self, body: dict) -> dict:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.endpoint(), data=data,
                                     headers=self.headers(), method="POST")
        try:
            with self.fetch_fn(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            raise ModelError(f"HTTP {exc.code}", status=exc.code,
                             code=f"http_{exc.code}", body=detail) from exc
        except (socket.timeout, TimeoutError) as exc:
            raise ModelError(f"timeout after {self.timeout}s", code="timeout",
                             kind="model") from exc
        except urllib.error.URLError as exc:
            reason = str(getattr(exc, "reason", exc))
            code = "timeout" if "timed out" in reason.lower() else "network"
            raise ModelError(f"network error: {reason}", code=code, kind="model") from exc
        except OSError as exc:
            raise ModelError(f"network error: {exc}", code="network", kind="model") from exc

        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ModelError("provider returned non-JSON body", code="bad_provider_json",
                             body=raw[:400], kind="model") from exc
        if isinstance(parsed, dict) and parsed.get("error"):
            err = parsed["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise ModelError(f"provider error: {msg}", status=200,
                             code="provider_error", body=json.dumps(err, ensure_ascii=False))
        return parsed

    # -- 协议 ---------------------------------------------------------------
    def complete(self, messages, schema=None, max_tokens=None):
        body = self._post(self.payload(messages, schema=schema, max_tokens=max_tokens))
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelError("provider response missing choices[0].message.content",
                             code="bad_provider_response",
                             body=json.dumps(body, ensure_ascii=False)[:400],
                             kind="model") from exc
        data = parse_json_content(content)
        meta = {
            "provider": self.provider,
            "model": body.get("model") or self.model,
            "usage": body.get("usage"),
        }
        return data, meta


__all__ = ["OpenAICompatModel"]
