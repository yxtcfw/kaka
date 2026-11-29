"""搜索引擎数据回流模块（仅 Python3 标准库）。

2026-11-29 规则：运营数据可进 git/云端；key 云端走 secrets、本地走环境变量，
代码统一读 os.environ；主 provider 失败自动降级 site-estimate（estimated=true）。

入口：run_fetch_metrics(root, ...) → 报告（doc/summary 供 store 写盘）。
"""
from __future__ import annotations

from . import bing, gsc, net, normalize, provider, site_estimate, static, store
from .normalize import (
    METRICS_SCHEMA,
    bing_date,
    fingerprint,
    make_metrics_doc,
    make_summary,
    normalize_page,
    normalize_rows,
    redact_key,
    validate_metrics_doc,
)
from .provider import (
    ENV_BING_KEY,
    ENV_GSC_ACCOUNT,
    get_provider,
    read_env,
    register_provider,
    run_fetch_metrics,
)

# 注册内建 provider（延迟到包导入时，避免循环导入）
register_provider("static", static.fetch_static)
register_provider("site-estimate", site_estimate.fetch_site_estimate)
register_provider("bing", bing.fetch_bing)
register_provider("gsc", gsc.fetch_gsc)

__all__ = [
    "METRICS_SCHEMA", "ENV_BING_KEY", "ENV_GSC_ACCOUNT",
    "bing", "gsc", "net", "normalize", "provider", "site_estimate", "static", "store",
    "bing_date", "fingerprint", "make_metrics_doc", "make_summary",
    "normalize_page", "normalize_rows", "redact_key", "validate_metrics_doc",
    "get_provider", "read_env", "register_provider", "run_fetch_metrics",
]
