"""provider 抽象：统一取数契约 + 主/兜底链编排。

纪律：
- key 只从 os.environ 读（云端 secrets 注入 / 本地 env var），不落文件、不进 git。
- 默认零网络：未注入 fetch_fn 时主 provider 不得联网；site-estimate 也需 fetch_fn。
- 主 provider 失败或缺 key → 自动降级 site-estimate；两者皆败 → degraded=true, rows=0。
- 降级不写 latest.json，只写脱敏摘要（由 store 层按 write_latest 控制）。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Optional

from . import site_estimate
from .normalize import fingerprint, make_metrics_doc, make_summary, redact_key, utc_today

STAGE = "fetch-metrics"
ENV_BING_KEY = "BING_API_KEY"
ENV_GSC_ACCOUNT = "GSC_SERVICE_ACCOUNT"

# 每个 provider 的实现函数签名统一：(config, *, env, fetch_fn, guard, domain, today, limit) -> dict
# 返回 {degraded, reason, rows, fingerprint, note, guard}
_PROVIDERS: dict[str, Callable[..., dict]] = {}


def register_provider(name: str, fn: Callable[..., dict]) -> None:
    _PROVIDERS[str(name)] = fn


def get_provider(name: str) -> Optional[Callable[..., dict]]:
    return _PROVIDERS.get(str(name))


def read_env(env: Any = None, *, key: str) -> str:
    """统一读环境变量；env 可注入（测试），默认 os.environ。"""
    source = env if env is not None else os.environ
    try:
        return str(source.get(key, "") or "").strip()
    except (AttributeError, TypeError):
        return ""


def _call_provider(
    name: str,
    config: dict,
    *,
    env: Any,
    fetch_fn: Optional[Callable],
    guard: Any,
    domain: str,
    today: str,
    limit: int,
) -> dict:
    fn = get_provider(name)
    if fn is None:
        return {
            "degraded": True,
            "reason": f"未知 provider: {name}",
            "rows": [],
            "fingerprint": "none",
            "note": "",
            "guard": None,
            "skipped": True,
        }
    try:
        result = fn(
            config,
            env=env,
            fetch_fn=fetch_fn,
            guard=guard,
            domain=domain,
            today=today,
            limit=limit,
        )
    except Exception as exc:  # 不泄漏异常里的 key；统一脱敏
        return {
            "degraded": True,
            "reason": f"provider {name} 异常: {redact_key(exc)}",
            "rows": [],
            "fingerprint": "none",
            "note": "",
            "guard": None,
        }
    if not isinstance(result, dict):
        return {
            "degraded": True,
            "reason": f"provider {name} 返回非对象",
            "rows": [], "fingerprint": "none", "note": "", "guard": None,
        }
    return result


def run_fetch_metrics(
    root: Any,
    *,
    config_doc: Optional[dict] = None,
    manifest_doc: Optional[dict] = None,
    env: Any = None,
    fetch_fn: Optional[Callable] = None,
    guard: Any = None,
    now_fn: Optional[Callable[[], str]] = None,
    dry_run: bool = False,
) -> dict:
    """执行回流取数：主 provider → 失败降级 site-estimate → 落盘。

    返回统一报告；doc/summary 附在报告的 doc / summary 字段供 store 层写盘。
    """
    from .store import write_metrics  # 延迟导入避免循环

    base = Path(root)
    config = config_doc if config_doc is not None else _load_json(base / "config" / "metrics.json", {})
    manifest = manifest_doc if manifest_doc is not None else _load_json(base / "config" / "manifest.json", {})
    if not isinstance(config, dict):
        config = {}
    if not isinstance(manifest, dict):
        manifest = {}

    provider = str(config.get("provider") or "site-estimate")
    fallback = str(config.get("fallbackProvider") or "site-estimate")
    domain = str(config.get("siteUrl") or manifest.get("domain") or "").strip()
    limit = int(config.get("limit") or 100)
    today = (now_fn or utc_today)()

    primary = _call_provider(
        provider, config,
        env=env, fetch_fn=fetch_fn, guard=guard,
        domain=domain, today=today, limit=limit,
    )
    used = provider
    degraded = bool(primary.get("degraded"))
    reason = str(primary.get("reason") or "")
    chain: list[dict] = [{"provider": provider, "degraded": degraded, "reason": reason}]

    result = primary
    if degraded and provider != fallback:
        fallback_result = _call_provider(
            fallback, config,
            env=env, fetch_fn=fetch_fn, guard=guard,
            domain=domain, today=today, limit=limit,
        )
        chain.append({
            "provider": fallback,
            "degraded": bool(fallback_result.get("degraded")),
            "reason": str(fallback_result.get("reason") or ""),
        })
        if not fallback_result.get("degraded"):
            used = fallback
            result = fallback_result
            reason = f"主 provider {provider} 失败，已降级 {fallback}：" + reason
        else:
            used = fallback
            result = fallback_result
            degraded = True
            reason = f"主 {provider} 与兜底 {fallback} 均失败：" + reason + " / " + str(fallback_result.get("reason") or "")

    degraded = bool(result.get("degraded"))
    rows = result.get("rows") if isinstance(result.get("rows"), list) else []
    estimated = bool(result.get("estimated", used == fallback))
    fp = str(result.get("fingerprint") or "none")
    note = str(result.get("note") or "")
    guard_stats = result.get("guard")

    doc = make_metrics_doc(
        used, rows, estimated=estimated, note=note,
        domain=domain, today=today,
    )
    summary = make_summary(
        STAGE, used,
        rows=len(rows), estimated=estimated, degraded=degraded,
        reason=reason, key_fingerprint=fp, guard=guard_stats,
    )
    summary["fallbackChain"] = chain

    # 零结果不覆盖历史明细：请求成功但 rows=0 时仍写摘要报告，但不写 latest.json，
    # 避免一次「站点未验证/未收录」把此前真实明细抹成空。
    written = write_metrics(
        base, doc, summary, dry_run=dry_run,
        write_latest=not degraded and len(rows) > 0,
    )

    return {
        "stage": STAGE,
        "provider": used,
        "rows": len(rows),
        "estimated": estimated,
        "degraded": degraded,
        "reason": reason,
        "keyFingerprint": fp,
        "fallbackChain": chain,
        "doc": doc,
        "summary": summary,
        "written": written,
        "skipped": False,
    }


def _load_json(path: Any, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return default


__all__ = [
    "STAGE", "ENV_BING_KEY", "ENV_GSC_ACCOUNT",
    "register_provider", "get_provider", "read_env", "run_fetch_metrics",
]
