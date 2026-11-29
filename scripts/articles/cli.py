#!/usr/bin/env python3
"""文章创作统一入口（仅 Python3 标准库）。

    python3 scripts/articles/cli.py write [--dry-run] [--provider mock|...] [--limit N] [--root ...]

调研由 prompt 声明：模型有能力可自行补充背景，无能力则跳过；本 CLI 无联网取数阶段。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from articles.run import run_write_articles  # noqa: E402

STAGES = ("write",)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="文章创作闭环（事实层只来自 nav 详情页）")
    parser.add_argument("stage", choices=STAGES, help="要运行的阶段")
    parser.add_argument("--root", default=str(SCRIPTS.parent), help="实例仓根目录")
    parser.add_argument("--dry-run", action="store_true", help="只输出报告，不写盘")
    parser.add_argument("--provider", default=None, help="模型供应商；默认读 model.config.json")
    parser.add_argument("--limit", type=int, default=None, help="最多处理多少个树节点")
    args = parser.parse_args(argv)

    if args.stage == "write":
        report = run_write_articles(
            args.root, dry_run=args.dry_run, provider=args.provider, limit=args.limit,
        )
    else:  # pragma: no cover - argparse 已挡住
        report = {"stage": args.stage, "skipped": True, "reason": "未知 stage"}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
