"""GSC provider 接口位：预留 secret 读取与显式跳过，不实现真调用。

Google Search Console API 需要 OAuth2 service account 授权与分页，本批只留接口位：
- 读 os.environ["GSC_SERVICE_ACCOUNT"]（云端 secrets / 本地 env var）判有无。
- 无授权 → skipped + degraded，走兜底；有授权也显式说明「未接入真调用」不伪造数据。
"""
from __future__ import annotations

from typing import Any, Callable, Optional

from .normalize import fingerprint, redact_key, utc_today
from .provider import ENV_GSC_ACCOUNT, read_env

STAGE = "gsc"


def fetch_gsc(
    config: dict,
    *,
    env: Any = None,
    fetch_fn: Optional[Callable] = None,
    guard: Any = None,
    domain: str = "",
    today: str = "",
    limit: int = 100,
) -> dict:
    """接口位：缺授权显式跳过；有授权也不伪造，返回未接入原因。"""
    day = today or utc_today()
    account = read_env(env, key=ENV_GSC_ACCOUNT)
    fp = fingerprint(account)
    base: dict[str, Any] = {
        "degraded": True, "reason": "", "rows": [],
        "fingerprint": fp, "estimated": False, "guard": None, "skipped": True,
        "note": "GSC provider 为接口位，尚未实现真调用；不伪造数据。",
    }
    if not account:
        base["reason"] = f"缺少 {ENV_GSC_ACCOUNT} 环境变量，跳过 GSC 回流"
    else:
        base["reason"] = "GSC 真调用未接入（接口位），本批不伪造数据"
    return base


__all__ = ["STAGE", "fetch_gsc"]
