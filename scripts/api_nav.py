"""兼容层：推广商品列表接入已迁至 catalog/flowcard.py。

保留原有模块路径与公开函数签名，供给 build_site / sync_images / 旧测试使用；
新代码请直接 import catalog。真实实现只有一份，避免两处规则漂移。

纪律：I/O 全注入（http_fn / sleep），默认零真实网络；营销话术 words/keywords 隔离、
永不落盘；输出 nav 条目按 productID/url 幂等去重，人工条目永不覆盖。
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

DEFAULT_CONFIG = _impl.DEFAULT_CONFIG

url_key = _impl.url_key
product_id_from_url = _impl.product_id_from_url
build_url = _impl.build_url
make_network_http = _impl.make_network_http
fetch_all = _impl.fetch_all
_clamp_desc = _impl._clamp_desc
desc_from_product = _impl.desc_from_product
facts_from_detail_body = _impl.facts_from_detail_body
excluded_region_count = _impl.excluded_region_count
current_price_from_tags = _impl.current_price_from_tags
term_fact_from_detail = _impl.term_fact_from_detail
key_facts_from_detail = _impl.key_facts_from_detail
enrich_nav_items = _impl.enrich_nav_items
from catalog import _common as _common_impl  # noqa: E402

normalize_region_intro = _common_impl.normalize_region_intro
normalize_title = _common_impl.normalize_title
normalize_voice_text = _common_impl.normalize_voice_text
map_product = _impl.map_product
dedupe_products = _impl.dedupe_products
merge_nav = _impl.merge_nav
run_sync = _impl.run_list_sync


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="推广商品 API → nav（默认 dry-run 零写盘、零网络）")
    parser.add_argument("--root", default=str(REPO_ROOT), help="实例仓根目录")
    parser.add_argument("--apply", action="store_true", help="实际写盘（默认只报告不写）")
    parser.add_argument("--network", action="store_true", help="启用真实请求（默认零网络）")
    args = parser.parse_args(argv)
    report = run_sync(args.root, network=args.network, dry_run=not args.apply)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
