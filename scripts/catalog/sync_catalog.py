#!/usr/bin/env python3
"""商品目录同步编排：列表采集 → 详情转录（纯编排层，零业务逻辑）。

数据源由 config/catalog-sources.json 注册（catalog 适配器），编排层只认契约：
- source.run_list_sync：列表 API → 映射去重 → 合并 navlinks.json
- source.run_detail_sync：详情 API → 转录 nav-details.json
旧 api_nav/product_detail 保留为薄兼容层（同一实现），供旧调用方使用。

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


def _module_entry(source: Any, name: str) -> Callable:
    """从源实例所属模块取编排入口（兼容旧模块级 run_sync 的源实现）。"""
    entry = getattr(type(source).__module__ and __import__(type(source).__module__,
                    fromlist=[name]), name, None)
    if not callable(entry):
        raise RuntimeError(f"数据源 {type(source).__name__} 缺 {name} 入口")
    return entry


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
    source: str | None = None,
    sources: list[str] | None = None,
) -> dict:
    """跑列表+详情同步，返回合并报告。默认 dry-run 零写盘。

    sources 显式列表时逐源跑（单源失败不阻断其他源）；否则 source 或
    config/catalog-sources.json 的 default；三者都缺时显式跳过（不猜源）。
    """
    import catalog

    base = Path(root)
    if sources is not None:
        names = [str(s) for s in sources if str(s).strip()]
    else:
        names = [source or catalog.default_source(base)]
    names = [n for n in names if n]
    if not names:
        return {"stage": "sync-catalog", "ok": False, "skipped": True,
                "reason": "未配置数据源：请填 config/catalog-sources.json 的 default 或传 --sources",
                "source": "", "sources": []}

    if len(names) == 1:
        return _run_one(base, names[0], http_fn=http_fn, post_fn=post_fn,
                        sleep_fn=sleep_fn, network=network, dry_run=dry_run, limit=limit)

    per_source = []
    for name in names:
        try:
            rep = _run_one(base, name, http_fn=http_fn, post_fn=post_fn,
                           sleep_fn=sleep_fn, network=network, dry_run=dry_run, limit=limit)
        except Exception as exc:
            rep = {"stage": "sync-catalog", "source": name, "ok": False,
                   "error": f"{type(exc).__name__}", "failed": 1, "wrote": False}
        per_source.append(rep)
    ok = all(bool(r.get("ok")) for r in per_source)
    skipped = all(bool(r.get("skipped")) for r in per_source)
    return {
        "stage": "sync-catalog", "ok": ok, "skipped": skipped,
        "dryRun": bool(dry_run), "network": bool(network),
        "sources": names, "perSource": per_source,
        "wrote": any(bool(r.get("wrote")) for r in per_source),
        "failed": sum(int(r.get("failed") or 0) for r in per_source),
    }


def _run_one(base: Path, name: str, *, http_fn, post_fn, sleep_fn,
             network: bool, dry_run: bool, limit: int) -> dict:
    """单源同步（内部）；保留既有报告结构与 ok 语义。"""
    import catalog

    source_obj = catalog.get_source(name, base)
    # 模块级入口优先：flowcard 的历史实现在模块级，基类通用实现只作回退。
    module = __import__(type(source_obj).__module__, fromlist=["run_list_sync"])
    list_sync = getattr(module, "run_list_sync", None) or getattr(source_obj, "run_list_sync", None)
    detail_sync = getattr(module, "run_detail_sync", None) or getattr(source_obj, "run_detail_sync", None)
    if not callable(list_sync) or not callable(detail_sync):
        raise RuntimeError(f"数据源 {name} 缺同步入口")
    nav_report = list_sync(
        base, http_fn=http_fn, sleep_fn=sleep_fn, network=network, dry_run=dry_run,
    )
    detail_report = detail_sync(
        base, post_fn=post_fn, network=network, dry_run=dry_run, limit=limit,
    )
    ok = _ok(nav_report) and _ok(detail_report)
    skipped = _skipped(nav_report) and _skipped(detail_report)
    return {
        "stage": "sync-catalog", "source": name,
        "ok": ok, "skipped": skipped,
        "dryRun": bool(dry_run), "network": bool(network),
        "catalog": nav_report, "details": detail_report,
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
    parser.add_argument("--sources", default="", help="逗号分隔的多源列表；不传则用 default")
    args = parser.parse_args(argv)
    sources = [s.strip() for s in args.sources.split(",") if s.strip()] or None
    report = run_catalog_sync(
        args.root, network=args.network, dry_run=not args.apply, limit=args.limit,
        sources=sources,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
