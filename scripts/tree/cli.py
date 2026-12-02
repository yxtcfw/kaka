#!/usr/bin/env python3
"""内容树维护统一入口（curate / grow / questions / metrics / prune / cadence）。

设计纪律：
- 仅 Python3 标准库；每个 stage 返回统一 {stage, skipped, reason, ...} 报告并打印 JSON。
- 条件不满足的阶段由各模块自身标注 skipped，编排层不伪造、不吞错。
- --dry-run 透传到各阶段，保证零写盘；--apply 对 grow/questions 生效，--force 仅对 grow 生效。
- metrics：读 os.environ 的 key（云端 secrets / 本地 env），默认零网络；--network 才经 guard 真实请求；失败降级 site:。
- prune：读 metrics 结果产四状态提案；estimated=true 时只观察不裁剪；永不写 tree。
- grow：默认零模型（local_suggestion）；显式 --provider 才经模型 adapter 提案，失败回退本地提案并标 degraded。
- questions：signals → 候选 → 问题类提案，默认零写盘；--apply 才把已审提案写入 question-tree/v1 的 tree.json（写前快照、幂等），accepted 只能人工给出。
- collect 是独立采集入口（scripts/collect.py），不在本编排内。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
if str(SCRIPT_DIR.parent) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR.parent))

from tree import build_curated_tree, run_cadence, run_grow_tree, run_prune  # noqa: E402
from metrics import run_fetch_metrics  # noqa: E402
from tree.questions import apply_question_tree, run_questions  # noqa: E402
from tree.store import load_json  # noqa: E402

STAGES = ("curate", "grow", "questions", "metrics", "prune", "cadence")
COMBINED = "metrics+prune"


def _network_fetch(root: Any):
    """显式联网时构造 (fetch_fn, guard)；默认不调用，metrics 保持零网络。"""
    from metrics.net import make_network_fetch

    policy = load_json(Path(root) / "config" / "suggest.json", {}).get("rateLimit", {})
    return make_network_fetch(policy)


def run_tree_stage(
    stage: str,
    root: Any,
    *,
    dry_run: bool = False,
    apply: bool = False,
    force: bool = False,
    now_fn: Optional[Callable[[], str]] = None,
    suggest_fn: Optional[Callable[..., dict]] = None,
    grow_fn: Optional[Callable[..., dict]] = None,
    env: Any = None,
    fetch_fn: Optional[Callable] = None,
    guard: Any = None,
    metrics_doc: Optional[dict] = None,
    network: bool = False,
    provider: Optional[str] = None,
) -> dict:
    """按 stage 分发到对应模块，返回统一报告。未知 stage 返回 skipped 报告不抛错。

    metrics_doc 可注入给 prune（串跑时直接传 metrics 阶段产出的 doc，避免二次读盘）。
    network=True 仅为 metrics stage 构造真实 fetch；默认零网络。
    provider 仅对 grow 生效：给定则构造模型 adapter 注入 suggest_fn；默认零模型。
    """
    if stage not in STAGES:
        return {
            "stage": stage,
            "skipped": True,
            "reason": f"未知 stage：{stage}（可用：{', '.join(STAGES + (COMBINED,))}）",
        }
    if stage == "curate":
        return build_curated_tree(root, dry_run=dry_run, now_fn=now_fn)
    if stage == "grow":
        if suggest_fn is None and provider:
            from models import make_suggest_fn  # 延迟导入，默认零模型不加载模型包

            model_config = load_json(Path(root) / "config" / "model.config.json", {})
            if not isinstance(model_config, dict):
                model_config = {}
            suggest_fn = make_suggest_fn(
                model_config, provider=provider, root=root, env=env,
                fetch_fn=fetch_fn, dry_run=dry_run,
            )
        return run_grow_tree(
            root, dry_run=dry_run, apply=apply, force=force,
            now_fn=now_fn, suggest_fn=suggest_fn,
        )
    if stage == "questions":
        if metrics_doc is None:
            metrics_doc = load_json(Path(root) / "data" / "metrics" / "latest.json", None)
        report = run_questions(root, now_fn=now_fn, metrics_doc=metrics_doc)
        if apply:
            report["apply"] = apply_question_tree(
                root, report, now_fn=now_fn, dry_run=dry_run,
            )
        return report
    if stage == "metrics":
        if fetch_fn is None and network:
            fetch_fn, guard = _network_fetch(root)
        return run_fetch_metrics(
            root, env=env, fetch_fn=fetch_fn, guard=guard,
            now_fn=now_fn, dry_run=dry_run,
        )
    if stage == "prune":
        return run_prune(root, dry_run=dry_run, now_fn=now_fn, metrics_doc=metrics_doc)
    return run_cadence(
        root, dry_run=dry_run, now_fn=now_fn, grow_fn=grow_fn,
        apply=apply, force=force,
    )


def run_metrics_then_prune(
    root: Any,
    *,
    dry_run: bool = False,
    now_fn: Optional[Callable[[], str]] = None,
    env: Any = None,
    fetch_fn: Optional[Callable] = None,
    guard: Any = None,
    tree_doc: Optional[dict] = None,
    articles_doc: Optional[dict] = None,
    network: bool = False,
) -> dict:
    """串跑：metrics 取数 → prune 消费（内存传 doc，不二次读盘）。返回两阶段报告。"""
    if fetch_fn is None and network:
        fetch_fn, guard = _network_fetch(root)
    metrics_report = run_fetch_metrics(
        root, env=env, fetch_fn=fetch_fn, guard=guard,
        now_fn=now_fn, dry_run=dry_run,
    )
    prune_report = run_prune(
        root, dry_run=dry_run, now_fn=now_fn,
        metrics_doc=metrics_report.get("doc"),
        tree_doc=tree_doc, articles_doc=articles_doc,
    )
    return {
        "stage": COMBINED,
        "skipped": False,
        "metrics": metrics_report,
        "prune": prune_report,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="内容树维护统一入口（curate/grow/questions/metrics/prune/cadence，仅标准库）"
    )
    parser.add_argument("stage", choices=STAGES + (COMBINED,), help="要运行的维护阶段")
    parser.add_argument("--root", default=str(REPO_ROOT), help="实例仓根目录")
    parser.add_argument("--dry-run", action="store_true", help="只输出报告，不写盘")
    parser.add_argument("--apply", action="store_true", help="grow/questions：提案才写 tree.json（默认只提案）")
    parser.add_argument("--force", action="store_true", help="grow：阈值不足时绕过门禁（人工 dispatch）")
    parser.add_argument("--network", action="store_true", help="metrics：启用 urllib 真实请求（默认关闭，经 guard）")
    parser.add_argument("--provider", default=None, help="grow：模型供应商（mock/openrouter/deepseek/dashscope）；默认零模型")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if args.stage == COMBINED:
        report = run_metrics_then_prune(root, dry_run=args.dry_run, network=args.network)
    else:
        report = run_tree_stage(
            args.stage, root,
            dry_run=args.dry_run,
            apply=args.apply,
            force=args.force,
            network=args.network,
            provider=args.provider,
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
