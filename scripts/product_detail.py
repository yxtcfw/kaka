"""兼容层：官方商品详情转录已迁至 catalog/flowcard.py。

保留原有模块路径与公开函数签名，供给 sync_catalog / 旧测试使用；
新代码请直接 import catalog。真实实现只有一份。

纪律：不调用模型、不编造数字、不截断正文、营销话术不入库。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import catalog.flowcard as _impl  # noqa: E402

parse_promo_params = _impl.parse_promo_params
html_to_text = _impl.html_to_text
build_detail_text = _impl.build_detail_text
parse_detail = _impl.parse_detail
objective_intro = _impl.objective_intro
make_network_post = _impl.make_network_post
run_sync = _impl.run_detail_sync


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="商品详情 → nav 详情页事实层（默认 dry-run 零写盘）")
    parser.add_argument("--root", default=str(REPO_ROOT), help="实例仓根目录")
    parser.add_argument("--apply", action="store_true", help="实际写盘（默认只报告）")
    parser.add_argument("--network", action="store_true", help="启用真实请求（默认零网络）")
    parser.add_argument("--limit", type=int, default=0, help="最多处理多少条（0=全部）")
    args = parser.parse_args(argv)
    report = run_sync(args.root, network=args.network, dry_run=not args.apply, limit=args.limit)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
