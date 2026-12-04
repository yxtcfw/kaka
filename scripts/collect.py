#!/usr/bin/env python3
"""联想词采集入口：seeds/v1 → 多平台 suggest → signals/v1。

设计纪律：
- 仅 Python3 标准库；模块本身不发起网络请求，fetch_fn 由调用方注入。
- 条件不满足（无种子词 / 无 fetch_fn / 无有效查询）直接跳过，标注 reason，不伪造词条。
- 单平台或单条查询失败留痕继续；全部失败输出空 items 且 degraded 非空。
- 原子写盘；--dry-run 零写盘；零结果不覆盖已有非空 signals（拒绝写盘并留痕）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Callable, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from collectors import CollectError, UnknownPlatformError, get_collector  # noqa: E402

FetchFn = Callable[..., str]

DEFAULT_CONFIG = {
    "schema": "collect-config/v1",
    "maxQueries": 36,
    "minQueryLength": 3,
    "maxQueryLength": 20,
    "prefixes": [""],
    "suffixes": [""],
    "platforms": {},
}


def load_json(path, default=None):
    """读取 JSON；文件缺失或损坏返回 default，不抛错。"""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return default


def extract_seeds(doc) -> list:
    """从 data/seeds.json 提取种子词，仅接受字符串，去空去重。"""
    if isinstance(doc, list):
        raw = doc
    elif isinstance(doc, dict):
        raw = doc.get("seeds") or doc.get("items") or []
    else:
        raw = []
    out, seen = [], set()
    for item in raw:
        term = item if isinstance(item, str) else (
            item.get("term") or item.get("keyword") if isinstance(item, dict) else ""
        )
        term = str(term or "").strip()
        if term and term not in seen:
            seen.add(term)
            out.append(term)
    return out


def join_query_parts(prefix, seed, suffix) -> str:
    """拼接前缀/种子/后缀；种子已含该前后缀时不重复拼接，避免叠词。

    例：seed=主题词甲 + suffix=后缀 -> 主题词甲后缀（不是 主题词甲后缀后缀）；
        seed=主题词乙 + prefix=前缀 -> 前缀主题词乙（不是 前缀前缀主题词乙）。
    """
    prefix = str(prefix or "").strip()
    seed = str(seed or "").strip()
    suffix = str(suffix or "").strip()
    body = seed if not prefix or seed.startswith(prefix) else f"{prefix}{seed}"
    if suffix and not body.endswith(suffix):
        body = f"{body}{suffix}"
    return body.strip()


def build_queries(seeds, config) -> list:
    """前缀 × 后缀 × 种子，按配置做长度过滤与数量上限；自动消除叠词。"""
    prefixes = config.get("prefixes") or [""]
    suffixes = config.get("suffixes") or [""]
    max_queries = int(config.get("maxQueries", 36) or 36)
    min_len = int(config.get("minQueryLength", 3) or 3)
    max_len = int(config.get("maxQueryLength", 20) or 20)
    out, seen = [], set()
    for suffix in suffixes:
        for prefix in prefixes:
            for seed in seeds:
                query = join_query_parts(prefix, seed, suffix)
                length = len(query)
                if length < min_len or length > max_len or query in seen:
                    continue
                seen.add(query)
                out.append(query)
                if len(out) >= max_queries:
                    return out
    return out


def empty_doc() -> dict:
    return {
        "schema": "signals/v1",
        "items": [],
        "meta": {"providers": [], "degraded": [], "skipped": [], "counts": {}},
    }


def atomic_write_json(path, doc) -> None:
    """同目录临时文件 + os.replace，避免半写。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def merge_signals(existing_doc, new_items):
    """按 term 合并已有 signals 与本轮词条：已有原样保留，仅追加新词。

    返回 (merged_items, added)。去重键为 term；已有词条的 source/collectedAt
    保持原值，避免偶发单源采集冲掉历史多源归属。
    """
    prior = []
    if isinstance(existing_doc, dict):
        for row in (existing_doc.get("items") or []):
            if not isinstance(row, dict):
                continue
            term = str(row.get("term") or "").strip()
            if term:
                copied = dict(row)
                copied["term"] = term
                prior.append(copied)
    seen = {str(row.get("term") or "").strip() for row in prior}
    merged = list(prior)
    added = 0
    for item in new_items:
        term = str(item.get("term") or "").strip()
        if not term or term in seen:
            continue
        seen.add(term)
        copied = dict(item)
        copied["term"] = term
        merged.append(copied)
        added += 1
    return merged, added


def collect(
    root,
    seeds_doc=None,
    config=None,
    fetch_fn: Optional[FetchFn] = None,
    dry_run: bool = False,
    out_path=None,
    collected_at: Optional[str] = None,
    platforms=None,
    replace: bool = False,
):
    """执行采集，返回 (signals_doc, report)。

    root: 实例仓根目录（相对路径 data/seeds.json / config/suggest.json / data/signals.json 基于它）。
    fetch_fn: 注入的网络函数，签名 fn(url, *, headers=None, timeout=None) -> str。
    platforms: 可选列表，覆盖配置里的平台启停选择。
    replace: True 时恢复覆盖式写入（仅显式纠错用）；默认按 term 追加去重。
    """
    root = Path(root)
    cfg = config if config is not None else load_json(
        root / "config" / "suggest.json", DEFAULT_CONFIG
    )
    cfg = cfg or DEFAULT_CONFIG
    seeds_doc = seeds_doc if seeds_doc is not None else load_json(
        root / "data" / "seeds.json", {}
    )
    seeds = extract_seeds(seeds_doc)
    collected_at = collected_at or date.today().isoformat()

    degraded = []
    skipped = []
    items = []
    counts = {}

    if not seeds:
        skipped.append({"platform": "*", "reason": "无种子词（data/seeds.json 为空或缺失）"})
    elif fetch_fn is None:
        skipped.append({"platform": "*", "reason": "未注入 fetch_fn，网络采集未启用"})
    else:
        queries = build_queries(seeds, cfg)
        if not queries:
            skipped.append({"platform": "*", "reason": "无有效查询词（长度/上限过滤后为空）"})
        else:
            platform_cfg = cfg.get("platforms") or {}
            # 所有配置的平台都进入循环：未启用的由下方记 skipped + reason，
            # 而不是静默消失（符合「不符合条件即跳过并标注」的纪律）。
            selected = (
                list(platforms) if platforms is not None else list(platform_cfg.keys())
            )
            for name in selected:
                try:
                    collector = get_collector(name, platform_cfg.get(name) or {})
                except UnknownPlatformError as exc:
                    degraded.append({"platform": name, "reason": str(exc)})
                    continue
                if not collector.enabled:
                    skipped.append({"platform": name, "reason": "配置未启用"})
                    continue

                platform_items = []
                failures = []
                for query in queries:
                    try:
                        platform_items.extend(
                            collector.collect(query, fetch_fn, collected_at)
                        )
                    except Exception as exc:  # 单条失败留痕继续，不拖垮整轮
                        reason = str(exc)
                        if isinstance(exc, CollectError):
                            reason = exc.reason
                        failures.append(
                            {"query": query, "reason": reason[:160]}
                        )

                counts[name] = len(platform_items)
                if not platform_items and failures:
                    degraded.append({
                        "platform": name,
                        "reason": f"全部查询失败：{failures[0]['reason']}",
                        "failures": failures[:3],
                    })
                elif failures:
                    degraded.append({
                        "platform": name,
                        "reason": f"{len(failures)} 条查询失败（已保留成功项）",
                        "failures": failures[:3],
                    })
                items.extend(platform_items)

    # 归一去重：同 term 只保留首次来源
    seen_terms = set()
    unique = []
    for item in items:
        term = str(item.get("term") or "").strip()
        if not term or term in seen_terms:
            continue
        seen_terms.add(term)
        item["term"] = term
        unique.append(item)

    # 口径统一：meta.counts/providers 一律按 item.source 全名（如 baidu-suggest），
    # 与 tree/stats.compute_stats 的 sources 门禁同源；report.counts 另保留平台短名
    # （baidu/bing/...）作为运行报告，两者语义分离，不再混用。
    source_counts = dict(Counter(
        str(item.get("source") or "").strip()
        for item in unique
        if str(item.get("source") or "").strip()
    ))
    run_providers = sorted(source_counts.keys())
    doc = {
        "schema": "signals/v1",
        "items": unique,
        "meta": {
            "providers": run_providers,
            "degraded": degraded,
            "skipped": skipped,
            "counts": source_counts,
            "lastRunProviders": run_providers,
        },
    }

    report = {
        "stage": "collect",
        "count": len(unique),
        "sources": sorted({i.get("source") for i in unique if i.get("source")}),
        "counts": counts,
        "degraded": degraded,
        "skipped": skipped,
        "added": 0,
        "wrote": False,
        "skippedWrite": False,
    }

    if not dry_run:
        target = Path(out_path) if out_path else root / "data" / "signals.json"
        existing = load_json(target, {})
        if replace:
            # 显式覆盖：保留原有「零结果不覆盖」保护，供人工纠错使用。
            existing_count = len(existing.get("items") or []) if isinstance(existing, dict) else 0
            if not unique and existing_count > 0:
                report["skippedWrite"] = True
                report["reason"] = "refuse-empty-overwrite: 采集结果为 0，保留现有 data/signals.json"
                return doc, report
            report["added"] = len(unique)
        else:
            # 默认追加去重：历史词条原样保留，偶发单源/零结果不会毁掉多源数据。
            merged, added = merge_signals(existing, unique)
            report["added"] = added
            report["total"] = len(merged)
            if not added:
                report["skippedWrite"] = True
                report["reason"] = "no-new-terms: 无新增词条，保留现有 data/signals.json"
                return doc, report
            doc["items"] = merged
            merged_counts = dict(Counter(
                str(item.get("source") or "").strip()
                for item in merged
                if str(item.get("source") or "").strip()
            ))
            doc["meta"]["counts"] = merged_counts
            doc["meta"]["providers"] = sorted(merged_counts.keys())
        atomic_write_json(target, doc)
        report["wrote"] = True
        report["out"] = str(target)

    return doc, report


def urllib_fetch(url, *, headers=None, timeout=None, method=None):
    """真实网络请求（仅 --network 显式启用时作为 fetch_fn 注入）。

    返回 dict 带 status/headers，让 guard 能按 retryStatuses 判定重试；
    HTTPError 也转成响应而非抛出，超时/连接异常仍抛出由 guard 归类。
    """
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    request = Request(url, headers=headers or {}, method=method or "GET")
    try:
        with urlopen(request, timeout=timeout or 10) as response:
            return {
                "status": getattr(response, "status", 200),
                "text": response.read().decode("utf-8", "replace"),
                "headers": dict(response.headers.items()) if response.headers else {},
            }
    except HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:
            body = ""
        return {
            "status": exc.code,
            "text": body,
            "headers": dict(exc.headers.items()) if exc.headers else {},
        }


def make_network_fetch(policy):
    """把 guard 包在真实请求外层；返回 collect 需要的 fetch_fn 与 guard 实例。"""
    from collectors import create_fetch_guard

    guard = create_fetch_guard(policy or {}, {"fetch_fn": urllib_fetch})

    def fetch_fn(url, *, headers=None, timeout=None):
        resp = guard.request(url, {"headers": headers or {}, "timeout": timeout})
        return resp["text"]

    return fetch_fn, guard


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="多平台联想词采集（seeds/v1 -> signals/v1，仅标准库）"
    )
    parser.add_argument("--root", default=str(REPO_ROOT), help="实例仓根目录")
    parser.add_argument("--seeds", default=None, help="种子词 JSON，默认 <root>/data/seeds.json")
    parser.add_argument("--config", default=None, help="采集配置，默认 <root>/config/suggest.json")
    parser.add_argument("--out", default=None, help="输出 signals JSON，默认 <root>/data/signals.json")
    parser.add_argument("--platforms", default=None, help="逗号分隔平台列表，覆盖配置启停")
    parser.add_argument("--dry-run", action="store_true", help="只输出报告，不写盘")
    parser.add_argument("--network", action="store_true", help="启用 urllib 真实请求（默认关闭）")
    parser.add_argument("--replace", action="store_true", help="覆盖式写入（默认追加去重；仅纠错时用）")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    cfg = load_json(args.config or root / "config" / "suggest.json", DEFAULT_CONFIG)
    seeds_doc = load_json(args.seeds or root / "data" / "seeds.json", {})
    platforms = (
        [item.strip() for item in args.platforms.split(",") if item.strip()]
        if args.platforms else None
    )
    guard = None
    if args.network:
        fetch, guard = make_network_fetch(cfg.get("rateLimit") or {})
    else:
        fetch = None
    _, report = collect(
        root,
        seeds_doc=seeds_doc,
        config=cfg,
        fetch_fn=fetch,
        dry_run=args.dry_run,
        out_path=args.out,
        platforms=platforms,
        replace=args.replace,
    )
    if guard is not None:
        report["guard"] = guard.get_stats()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
