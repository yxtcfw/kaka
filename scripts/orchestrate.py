#!/usr/bin/env python3
"""全链编排与可观测（N3）：联想词采集 → 回流 → 问题树 → 树维护 → 目录同步 → 主图 → 文章 → Hugo 构建。

默认 dry-run：零写盘、零真实网络、零模型调用；显式 `--apply` 才写 data/reports，
`--network` 才让采集/回流走 guard 真实请求。任何阶段不符合条件都跳过并留痕，
状态报告统一写入 `data/status.json` 与 `reports/orchestrate.json`（仅非 dry-run）。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree.store import load_json  # noqa: E402

STAGE = "orchestrate"
DEFAULT_STAGES = ("collect", "metrics", "questions", "tree", "sync", "images",
                  "articles", "build")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _as_text(value: Any, limit: int = 200) -> str:
    """阶段说明统一转文本：dict/list 走 json.dumps，避免被 str() 成花括号串。"""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)[:limit]
    return str(value)[:limit]


# status 内嵌计数字段白名单：只挑标量计数，不把报告里的 dict/list 塞进状态页。
_COUNT_KEYS = (
    "rows", "signals", "added", "deduped", "articles", "articleCount", "generated",
    "generatedArticles", "generatedNavPages", "navPagesSkipped", "generatedRegionPages",
    "generatedRankPages", "generatedTopicPages", "jsonldPageCount", "modelCalls",
    "modelAttempts", "modelSucceeded", "skippedExistingCount", "dailyCount",
    "dailyCap", "usedToday", "images", "pages", "items", "proposals",
)


def _stage_counts(report: dict) -> dict:
    """从阶段报告抽标量计数，供 status 内嵌摘要（不新增 reports 文件）。"""
    if not isinstance(report, dict):
        return {}
    return {k: report[k] for k in _COUNT_KEYS
            if k in report and isinstance(report[k], (int, float))
            and not isinstance(report[k], bool)}


def _stage_state(report: Any) -> tuple[bool, str]:
    """统一解析阶段状态：返回 (ok, reason)。两条判定链合于此，保持各自原优先级。"""
    if not isinstance(report, dict):
        return False, "invalid-report"
    # ok 判定：显式 ok > skipped > failed/error > 默认成功。
    if "ok" in report:
        ok = bool(report["ok"])
    elif report.get("skipped"):
        ok = True
    elif report.get("failed") or report.get("error"):
        ok = False
    else:
        ok = True
    # reason 判定：error > skipped > ok=false > 文本字段 > done。
    if report.get("error"):
        reason = _as_text(report["error"])
    elif report.get("skipped"):
        reason = _as_text(report.get("reason") or "skipped")
    elif "ok" in report and not report["ok"]:
        reason = _as_text(report.get("reason") or "failed")
    else:
        reason = "done"
        for key in ("reason", "summary", "detail"):
            if report.get(key):
                reason = _as_text(report[key])
                break
    return ok, reason


def _stage_ok(report: Any) -> bool:
    return _stage_state(report)[0]


def _summary(report: dict) -> str:
    return _stage_state(report)[1]


def _sync_stage(root: Path, ctx: dict) -> dict:
    """商品目录同步：列表采集 + 详情转录。默认 dry-run 零写盘零网络。"""
    from sync_catalog import run_catalog_sync

    report = run_catalog_sync(
        root, network=ctx["network"], dry_run=ctx["dry_run"],
    )
    report["stage"] = "sync"
    # 未显式开 network 时同步得到「未联网」报告：视为跳过，不算全链失败。
    # 显式开了 network 却抓不到数据才判失败。
    if not ctx["network"]:
        report["skipped"] = True
        report["ok"] = True
    else:
        report["ok"] = _stage_ok(report)
    return report


def _images_stage(root: Path, ctx: dict) -> dict:
    """商品主图映射：复用列表 API 的 path，默认跳过、零网络零写盘。"""
    if not ctx["network"]:
        # 未开 network 时直接跳过：即便 --apply 也不能用空结果覆盖已落盘映射。
        return {"stage": "images", "skipped": True, "ok": True,
                "reason": "未启用 network，主图采集跳过（不写盘）"}
    from sync_images import run_sync_images

    report = run_sync_images(root, network=True, dry_run=ctx["dry_run"])
    report["stage"] = "images"
    # sync_images 的 skipped 是「跳过原因计数」字典，不是阶段跳过标志。
    raw_skipped = report.get("skipped")
    if isinstance(raw_skipped, dict):
        report["skipReasons"] = raw_skipped
        report["skipped"] = False
    else:
        report.setdefault("skipped", False)
    report["ok"] = _stage_ok(report)
    return report


def _collect_stage(root: Path, ctx: dict) -> dict:
    import collect as collector
    from collectors import create_fetch_guard
    from collect import urllib_fetch

    fetch_fn = None
    if ctx["network"]:
        policy = load_json(root / "config" / "suggest.json", {}).get("rateLimit", {})
        guard = create_fetch_guard(policy, {"fetch_fn": urllib_fetch})

        def fetch_fn(url, *, headers=None, timeout=None):  # noqa: F811
            return guard.request(url, {"headers": headers or {}, "timeout": timeout})

    doc, report = collector.collect(
        root, fetch_fn=fetch_fn, dry_run=ctx["dry_run"],
        collected_at=ctx["now_fn"](),
    )
    report["stage"] = "collect"
    # collect 的 skipped 是「按平台跳过原因明细」列表，不是阶段跳过标志。
    # 只有 platform == "*" 的全局跳过（无种子词/未注入网络/无有效词）才算整阶段跳过；
    # 单个平台未启用或降级不能把已联网写盘的阶段误标为 skipped。
    raw_skipped = report.get("skipped")
    if isinstance(raw_skipped, list):
        report["skipReasons"] = raw_skipped
        global_skips = [
            x for x in raw_skipped
            if isinstance(x, dict) and str(x.get("platform")) == "*"
        ]
        report["skipped"] = bool(global_skips)
        if global_skips:
            report.setdefault(
                "reason", str(global_skips[0].get("reason") or "collect skipped")
            )
    else:
        report.setdefault("skipped", False)
    report["ok"] = _stage_ok(report)
    return report


def _metrics_stage(root: Path, ctx: dict) -> dict:
    import metrics

    fetch_fn = guard = None
    if ctx["network"]:
        from metrics.net import make_network_fetch
        policy = load_json(root / "config" / "suggest.json", {}).get("rateLimit", {})
        fetch_fn, guard = make_network_fetch(policy)
    report = metrics.run_fetch_metrics(
        root, env=ctx["env"], fetch_fn=fetch_fn, guard=guard,
        now_fn=ctx["now_fn"], dry_run=ctx["dry_run"],
    )
    report["stage"] = "metrics"
    report["ok"] = _stage_ok(report)
    ctx["metrics_doc"] = report.get("doc")
    return report


def _questions_stage(root: Path, ctx: dict) -> dict:
    from tree.cli import run_tree_stage

    report = run_tree_stage(
        "questions", root, dry_run=ctx["dry_run"], apply=ctx["apply"],
        now_fn=ctx["now_fn"], metrics_doc=ctx.get("metrics_doc"),
    )
    report["stage"] = "questions"
    report["ok"] = _stage_ok(report)
    return report


def _tree_stage(root: Path, ctx: dict) -> dict:
    from tree.cli import run_tree_stage
    from tree import run_prune

    grow = run_tree_stage(
        "grow", root, dry_run=ctx["dry_run"], apply=ctx["apply"],
        provider=ctx["provider"], env=ctx["env"], network=ctx["network"],
    )
    prune = run_prune(
        root, dry_run=ctx["dry_run"], now_fn=ctx["now_fn"],
        metrics_doc=ctx.get("metrics_doc"),
    )
    return {
        "stage": "tree", "skipped": bool(grow.get("skipped")) and bool(prune.get("skipped")),
        "ok": _stage_ok(grow) and _stage_ok(prune),
        "reason": "; ".join(filter(None, [grow.get("reason") or "", prune.get("reason") or ""]))[:240],
        "grow": grow, "prune": prune,
    }


def _articles_stage(root: Path, ctx: dict) -> dict:
    from articles import run_write_articles

    # 调研由文章 prompt 声明，模型有能力可自行补充背景、无能力则跳过；
    # 编排层不联网取数、不注入外部笔记。
    report = run_write_articles(
        root, dry_run=ctx["dry_run"], provider=ctx["provider"], env=ctx["env"],
        fetch_fn=ctx.get("fetch_fn"), now_fn=ctx["now_fn"],
    )
    report["stage"] = "articles"
    report["ok"] = _stage_ok(report)
    return report


def _build_stage(root: Path, ctx: dict) -> dict:
    from build_site import run_build

    report = run_build(root, dry_run=ctx["dry_run"])
    report["ok"] = _stage_ok(report)
    return report


DEFAULT_RUNNERS: dict[str, Callable] = {
    "collect": _collect_stage, "metrics": _metrics_stage,
    "questions": _questions_stage, "tree": _tree_stage,
    "sync": _sync_stage, "images": _images_stage,
    "articles": _articles_stage, "build": _build_stage,
}


def run_pipeline(
    root: Any,
    *,
    dry_run: bool = True,
    network: bool = False,
    provider: str | None = None,
    stages=None,
    env: Any = None,
    fetch_fn=None,
    now_fn: Callable[[], str] | None = None,
    runners: dict[str, Callable] | None = None,
) -> dict:
    """按给定顺序跑全链；返回 status/v1 报告。默认 dry-run 零写盘。"""
    base = Path(root).resolve()
    now_fn = now_fn or _now
    stages = list(stages or DEFAULT_STAGES)
    active = dict(DEFAULT_RUNNERS)
    if runners:
        active.update(runners)
    ctx = {
        "dry_run": bool(dry_run), "network": bool(network), "apply": not dry_run,
        "provider": provider, "env": env, "fetch_fn": fetch_fn, "now_fn": now_fn,
        "metrics_doc": None, "write_status": write_status,
    }
    status: dict[str, Any] = {
        "schema": "status/v1", "stage": STAGE, "generatedAt": now_fn(),
        "dryRun": bool(dry_run), "network": bool(network), "provider": provider or "default",
        "ok": True, "stages": [],
    }
    for name in stages:
        # R4：build 阶段读磁盘 data/status.json 生成 /status/ 页；先把本轮截至当前的
        # 状态落盘，避免状态页滞后一周期。build 自身结果在最终 write_status 覆盖。
        if name == "build" and not dry_run:
            ctx["write_status"](base, status, dry_run=False)
        runner = active.get(name)
        if runner is None:
            sub = {"stage": name, "skipped": True, "ok": True, "reason": "未登记阶段"}
        else:
            try:
                sub = runner(base, ctx)
            except Exception as exc:  # 单阶段异常不中断全链，但必须显式失败
                sub = {"stage": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
        if not isinstance(sub, dict):
            sub = {"stage": name, "ok": False, "error": "invalid-report"}
        sub.setdefault("stage", name)
        sub.setdefault("skipped", False)
        sub.setdefault("ok", _stage_ok(sub))
        entry = {
            "stage": name,
            "skipped": bool(sub["skipped"]),
            "ok": bool(sub["ok"]), "reason": _summary(sub),
        }
        counts = _stage_counts(sub)
        if counts:
            entry["counts"] = counts
        status["stages"].append(entry)
        if not sub["ok"] and not sub["skipped"]:
            status["ok"] = False
    return status


def write_status(root: Any, status: dict, *, dry_run: bool = False) -> dict:
    """把状态写到 data/status.json 与 reports/orchestrate.json；dry-run 零写盘。"""
    if dry_run:
        return {"wrote": False, "paths": []}
    from tree.store import atomic_write_json

    base = Path(root)
    paths = ["data/status.json", "reports/orchestrate.json"]
    atomic_write_json(base / paths[0], status)
    atomic_write_json(base / paths[1], status)
    return {"wrote": True, "paths": paths}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="全链编排：采集→回流→问题树→树维护→nav→文章→构建")
    parser.add_argument("--root", default=str(SCRIPTS.parent), help="实例仓根目录")
    parser.add_argument("--apply", action="store_true", help="实际写盘；默认 dry-run 零写盘")
    parser.add_argument("--network", action="store_true", help="采集/回流走 guard 真实请求；默认零网络")
    parser.add_argument("--provider", default=None, help="模型供应商；默认不指定")
    parser.add_argument("--only", default=None, help="只跑指定阶段，逗号分隔")
    args = parser.parse_args(argv)
    stages = [x.strip() for x in args.only.split(",") if x.strip()] if args.only else None
    dry_run = not args.apply
    status = run_pipeline(
        args.root, dry_run=dry_run, network=args.network,
        provider=args.provider, stages=stages,
    )
    status["write"] = write_status(args.root, status, dry_run=dry_run)
    print(json.dumps(status, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
