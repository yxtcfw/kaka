#!/usr/bin/env python3
"""商品目录同步编排：列表采集 → 详情转录（纯编排层，零业务逻辑）。

复用现成纯函数，不重写采集/转录规则：
- api_nav.run_sync：列表 API → 映射去重 → 合并 navlinks.json
- product_detail.run_sync：详情 API → 转录 nav-details.json

纪律：
- 默认 dry-run 零写盘、零网络；显式 network + apply 才真实请求并落盘。
- 幂等：api_nav 按 pro/url 去重，product_detail 按 bodyHash 判断变更。
- 失败显式记录（接口异常/正文过短）；单步失败不阻断另一步，但 ok=false。
- 注入 http_fn/post_fn 时零网络，便于单测。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

SCRIPTS = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _skipped(report: dict) -> bool:
    """只有布尔 True 才算「阶段跳过」；api_nav 的 skipped 是去重统计字典，不是跳过标记。"""
    return isinstance(report, dict) and report.get("skipped") is True


def _ok(report: dict) -> bool:
    if not isinstance(report, dict):
        return False
    if _skipped(report):
        return True
    if report.get("degraded") or not report.get("ok", True):
        return False
    # api_nav 用 degraded，product_detail 用 failed 计失败条数。
    return int(report.get("failed") or 0) == 0


def run_catalog_sync(
    root: Path | str,
    *,
    http_fn: Callable | None = None,
    post_fn: Callable | None = None,
    sleep_fn: Callable | None = None,
    network: bool = False,
    dry_run: bool = True,
    limit: int = 0,
) -> dict:
    """跑列表+详情同步，返回合并报告。默认 dry-run 零写盘。"""
    import api_nav
    import product_detail

    base = Path(root)
    nav_report = api_nav.run_sync(
        base, http_fn=http_fn, sleep_fn=sleep_fn, network=network, dry_run=dry_run,
    )
    detail_report = product_detail.run_sync(
        base, post_fn=post_fn, network=network, dry_run=dry_run, limit=limit,
    )
    ok = _ok(nav_report) and _ok(detail_report)
    skipped = _skipped(nav_report) and _skipped(detail_report)
    return {
        "stage": "sync-catalog",
        "ok": ok,
        "skipped": skipped,
        "dryRun": bool(dry_run),
        "network": bool(network),
        "catalog": nav_report,
        "details": detail_report,
        "wrote": bool(nav_report.get("wrote")) or bool(detail_report.get("wrote")),
        "failed": int(detail_report.get("failed") or 0) + int(nav_report.get("degraded") or 0),
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(description="商品目录同步：列表采集 + 详情转录（默认 dry-run）")
    parser.add_argument("--root", default=str(REPO_ROOT), help="实例仓根目录")
    parser.add_argument("--apply", action="store_true", help="实际写盘（默认只报告不写）")
    parser.add_argument("--network", action="store_true", help="启用真实请求（默认零网络）")
    parser.add_argument("--limit", type=int, default=0, help="详情最多处理多少条（0=全部）")
    args = parser.parse_args(argv)
    report = run_catalog_sync(
        args.root, network=args.network, dry_run=not args.apply, limit=args.limit,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
