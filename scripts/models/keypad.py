"""models.keypad —— 多 key 轮换 + 指纹冷却 + 跨供应商降级。

策略（复刻生产仓已验证纪律）：
  1. 同供应商按顺序用 key；401/402/403/429 或额度/限流关键词 → 该 key 冷却
     （429 只 45s，其余按 cooldownSec 默认 5min），立刻切同供应商下一条 key；
  2. 模型/链路级失败（404/5xx/超时/模型不存在）→ 换同供应商下一个模型；
  3. 该供应商模型与 key 全不可用 → 跨到下一个供应商；
  4. 全部不可用 → 返回 model_unavailable，由调用方判 degraded，不伪造。

冷却预检（AK1）：调用前先判 key 是否冷却中，命中只计入 meta.skippedCooling，
不再写入 attempts —— attempts 只保留真实调用记录，避免统计被预检噪音淹没
（历史数据里 cooling 跳过曾占 53%，导致成功率失真）。

key 统一从 os.environ 读（云端 GitHub Actions secrets 注入 / 本地 shell env var），
一套路径覆盖两处；状态 data/model_state.json 只存指纹/冷却/attempts，任何路径不写明文 key。

骨架纪律：所有路径由 root 派生；dry_run=True 或 persist_state=False 零写盘；
fetch_fn / extra_models / clock / env 可注入，单测零网络、不碰真实仓库。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from tree.store import atomic_write_json, load_json

from .base import ModelError, fingerprint

COOLDOWN_SEC = 300
# 限流是短时故障，不该让单 key 整轮连坐；鉴权/额度按 cooldownSec（默认 5min）。
RATE_LIMIT_CODES = {"http_429", "rate_limit", "ratelimit"}
RATE_LIMIT_COOLDOWN_SEC = 45
MAX_ATTEMPTS = 100
TZ8 = timezone(timedelta(hours=8))

# 判 key 失效的 HTTP 状态（额度/鉴权/限流）
KEY_STATUS = {401, 402, 403, 429}
# 判模型/链路失效的 HTTP 状态
MODEL_STATUS = {404, 408, 500, 502, 503, 504}
KEY_HINTS = (
    "quota", "rate limit", "rate_limit", "ratelimit", "insufficient",
    "credit", "balance", "exceeded", "额度", "余额", "限流", "欠费", "超限",
)
MODEL_HINTS = (
    "model not found", "no such model", "model_not_found", "does not exist",
    "context length", "unsupported model", "模型不存在", "模型不可用",
)

STATE_REL = "data/model_state.json"


# ---------------------------------------------------------------------------
# 时间与状态
# ---------------------------------------------------------------------------
def now_iso(clock=None) -> str:
    moment = clock() if callable(clock) else datetime.now(TZ8)
    return moment.isoformat(timespec="seconds")


def _parse_iso(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def empty_state() -> dict:
    return {"schemaVersion": "model.state/v1", "updatedAt": None,
            "keys": {}, "attempts": []}


def state_path_for(root: Any, state_path=None) -> Optional[Path]:
    """路径由 root 派生；未给 root 且未给 state_path 时返回 None（调用方据此不落盘）。"""
    if state_path is not None:
        return Path(state_path)
    if root is not None:
        return Path(root) / STATE_REL
    return None


def load_state(path=None) -> dict:
    if path is None:
        return empty_state()
    p = Path(path)
    if not p.exists():
        return empty_state()
    doc = load_json(p, None)
    if not isinstance(doc, dict):
        return empty_state()
    doc.setdefault("schemaVersion", "model.state/v1")
    doc.setdefault("keys", {})
    doc.setdefault("attempts", [])
    return doc


def save_state(doc: dict, path=None) -> bool:
    """原子写状态；path 为 None 时不写。返回是否实际写入。"""
    if path is None:
        return False
    p = Path(path)
    doc["updatedAt"] = now_iso()
    doc["attempts"] = (doc.get("attempts") or [])[-MAX_ATTEMPTS:]
    atomic_write_json(p, doc)
    return True


# ---------------------------------------------------------------------------
# 密钥解析（只读 env，明文不落盘）
# ---------------------------------------------------------------------------
def load_keys(env_name, env=None) -> list[str]:
    """从 env 读多条 key：支持 JSON 数组、逗号/换行/分号分隔；兼容单数变量名。"""
    env = os.environ if env is None else env
    raw = (env.get(env_name) or "").strip()
    if not raw and env_name.endswith("S"):
        raw = (env.get(env_name[:-1]) or "").strip()  # *_API_KEYS -> *_API_KEY
    if not raw:
        return []

    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
            candidates = parsed if isinstance(parsed, list) else [parsed]
        except json.JSONDecodeError:
            candidates = re.split(r"[,\n;]+", raw)
    else:
        candidates = re.split(r"[,\n;]+", raw)

    keys: list[str] = []
    for item in candidates:
        value = str(item).strip().strip('"').strip("'")
        if value and value not in keys:
            keys.append(value)
    return keys


# ---------------------------------------------------------------------------
# 错误分级
# ---------------------------------------------------------------------------
def classify_error(status=None, body="", code="") -> str:
    """返回 "key" / "model"。未知一律按 model 处理，避免在同一 key 上死循环。"""
    text = f"{code or ''} {body or ''}".lower()
    if any(h in text for h in MODEL_HINTS):
        return "model"
    if status in KEY_STATUS or any(h in text for h in KEY_HINTS):
        return "key"
    if status in MODEL_STATUS:
        return "model"
    if (code or "") in ("timeout", "network", "bad_provider_response"):
        return "model"
    return "model"


# ---------------------------------------------------------------------------
# 冷却表
# ---------------------------------------------------------------------------
class Keypad:
    def __init__(self, state=None, path=None, cooldown_sec=COOLDOWN_SEC,
                 clock=None, persist=True):
        self.state = state if state is not None else empty_state()
        self.path = Path(path) if path else None
        self.cooldown_sec = int(cooldown_sec or COOLDOWN_SEC)
        self.clock = clock
        self.persist = persist

    def _now(self) -> datetime:
        return self.clock() if callable(self.clock) else datetime.now(TZ8)

    def _entry(self, fp):
        return (self.state.get("keys") or {}).get(fp) or {}

    def cooling(self, fp) -> bool:
        if not fp:
            return False
        until = _parse_iso(self._entry(fp).get("cooldownUntil"))
        if not until:
            return False
        now = self._now()
        if until.tzinfo is None:
            until = until.replace(tzinfo=now.tzinfo)
        return now < until

    def pick(self, keys) -> list[str]:
        """按原顺序返回当前可用 key（跳过冷却中的）。"""
        return [k for k in (keys or []) if k and not self.cooling(fingerprint(k))]

    def cool(self, key, provider, code="unknown") -> str:
        """把 key 指纹写入冷却表；429 只冷却 45s，其余仍按配置（默认 15min），不落明文。"""
        fp = fingerprint(key)
        if not fp:
            return ""
        seconds = RATE_LIMIT_COOLDOWN_SEC if str(code) in RATE_LIMIT_CODES else self.cooldown_sec
        entry = dict(self._entry(fp))
        entry["provider"] = provider
        entry["cooldownUntil"] = (self._now() + timedelta(seconds=seconds)).isoformat(timespec="seconds")
        entry["lastErrorCode"] = code
        entry["failCount"] = int(entry.get("failCount") or 0) + 1
        self.state.setdefault("keys", {})[fp] = entry
        return fp

    def mark_ok(self, key, provider) -> str:
        fp = fingerprint(key)
        if not fp:
            return ""
        entry = dict(self._entry(fp))
        entry.update({"provider": provider, "cooldownUntil": None,
                      "lastErrorCode": None, "lastUsedAt": now_iso(self.clock)})
        self.state.setdefault("keys", {})[fp] = entry
        return fp

    def record(self, provider, model, fp, outcome, code=None) -> dict:
        rec = {"at": now_iso(self.clock), "provider": provider, "model": model,
               "keyFingerprint": fp, "outcome": outcome, "code": code}
        self.state.setdefault("attempts", []).append(rec)
        return rec

    def save(self) -> bool:
        return save_state(self.state, self.path) if self.persist else False

    def summary(self) -> dict:
        """不含明文的当前冷却概览，供日志/CLI 展示。"""
        return {
            "cooling": sorted(fp for fp in (self.state.get("keys") or {}) if self.cooling(fp)),
            "knownKeys": sorted((self.state.get("keys") or {}).keys()),
        }


# ---------------------------------------------------------------------------
# 主入口：带轮换的生成调用
# ---------------------------------------------------------------------------
def _provider_order(config, forced=None) -> list[dict]:
    providers = [p for p in (config.get("providers") or []) if p.get("enabled", True)]
    if forced:
        for p in providers:
            if p.get("id") == forced:
                return [p]
        # 未登记在配置里的供应商（如 mock / 测试桩）：构造最小运行配置
        return [{"id": forced, "models": [forced], "requiresKey": forced != "mock",
                 "keysEnv": f"{forced.upper()}_API_KEYS",
                 "timeoutSec": 120, "maxTokens": 4000}]
    default = config.get("defaultProvider")
    providers.sort(key=lambda p: 0 if p.get("id") == default else 1)
    return providers


def generate(
    messages,
    config,
    schema=None,
    max_tokens=None,
    forced_provider=None,
    *,
    root=None,
    state_path=None,
    persist_state=True,
    dry_run=False,
    clock=None,
    env=None,
    fetch_fn=None,
    extra_models=None,
) -> dict:
    """按供应商顺序调用模型，必要时轮换 key / 模型 / 供应商。

    extra_models: {provider_id: factory}，供单测注入假 provider，不污染全局注册表。
    dry_run=True 零写盘；状态路径由 root 派生（或显式 state_path），无路径则不落盘。
    返回 {"ok": True, "data":..., "meta": {...}} 或
         {"ok": False, "error": "model_unavailable", "attempts": [...], "meta": {...}}。
    """
    from . import get_model  # 延迟导入，避免包初始化环

    path = state_path_for(root, state_path)
    if dry_run:
        path = None  # dry-run 零写盘
    keypad = Keypad(load_state(path), path=path,
                    cooldown_sec=(config or {}).get("cooldownSec", COOLDOWN_SEC),
                    clock=clock, persist=persist_state and path is not None)
    attempts: list[dict] = []
    skipped_cooling: list[dict] = []
    order = _provider_order(config or {}, forced_provider)
    extra_models = extra_models or {}

    if not order:
        return {"ok": False, "error": "model_unavailable",
                "reason": f"供应商 {forced_provider!r} 未配置或未启用",
                "attempts": attempts, "meta": {}}

    for pcfg in order:
        pid = pcfg.get("id")
        models = list(pcfg.get("models") or [pcfg.get("model") or "default"])
        requires_key = bool(pcfg.get("requiresKey", True))
        keys = load_keys(pcfg.get("keysEnv") or "", env=env) if requires_key else [None]
        if not keys:
            rec = keypad.record(pid, models[0], None, "skipped", "no_key")
            attempts.append(rec)
            continue

        for model_name in models:
            for key in keys:
                fp = fingerprint(key)
                if fp and keypad.cooling(fp):
                    # 预检跳过：只记 meta，不写 attempts（避免预检噪音淹没真实调用统计）。
                    skipped_cooling.append({"provider": pid, "model": model_name,
                                            "keyFingerprint": fp})
                    continue
                try:
                    factory = extra_models.get(pid)
                    plugin = (factory(model=model_name, api_key=key, config=pcfg, fetch_fn=fetch_fn)
                              if factory else
                              get_model(pid, model=model_name, api_key=key, config=pcfg,
                                        fetch_fn=fetch_fn))
                except Exception as exc:  # 插件实例化失败 = 该供应商不可用
                    attempts.append(keypad.record(pid, model_name, fp, "error",
                                                  f"init_failed:{type(exc).__name__}"))
                    break

                try:
                    data, meta = plugin.complete(messages, schema=schema, max_tokens=max_tokens)
                except ModelError as exc:
                    kind = exc.kind or classify_error(exc.status, exc.body, exc.code)
                    attempts.append(keypad.record(pid, model_name, fp, "error",
                                                  f"{exc.code}:{kind}"))
                    if key is not None and kind == "key":
                        keypad.cool(key, pid, exc.code)
                        continue        # 同供应商下一条 key
                    break               # 模型级：换同供应商下一个模型
                except Exception as exc:  # 未知异常按模型级，不静默吞掉
                    attempts.append(keypad.record(pid, model_name, fp, "error",
                                                  f"unexpected:{type(exc).__name__}"))
                    break

                keypad.mark_ok(key, pid)
                keypad.record(pid, model_name, fp, "success", None)
                keypad.save()
                merged = dict(meta or {})
                merged.update({
                    "provider": (meta or {}).get("provider") or pid,
                    "model": (meta or {}).get("model") or model_name,
                    "usedKeyFingerprint": fp,
                    "attempts": attempts,
                    "attemptCount": len(attempts) + 1,
                    "skippedCooling": skipped_cooling,
                })
                return {"ok": True, "data": data, "meta": merged}

    keypad.save()
    return {"ok": False, "error": "model_unavailable",
            "reason": "全部供应商/密钥/模型均不可用",
            "attempts": attempts,
            "meta": {"attemptCount": len(attempts), "skippedCooling": skipped_cooling,
                     "keypad": keypad.summary()}}


__all__ = [
    "COOLDOWN_SEC", "RATE_LIMIT_CODES", "RATE_LIMIT_COOLDOWN_SEC",
    "KEY_STATUS", "MODEL_STATUS", "STATE_REL",
    "Keypad", "classify_error", "empty_state", "generate", "load_keys",
    "load_state", "now_iso", "save_state", "state_path_for",
]
