#!/usr/bin/env python3
"""商品主图映射采集：列表 API 的 path 字段 → data/nav-images.json（B 类）。

纪律：
- 只给已存在的 navId 补图，绝不新增商品、绝不改写 data/navlinks.json。
- 默认 dry-run 零写盘、零网络；显式 network + apply 才真实请求并落盘。
- 注入 http_fn 时零网络，便于单测；失败显式记录，不伪造图片。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable

SCRIPTS = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import api_nav  # noqa: E402
from tree.store import load_json  # noqa: E402

IMAGE_RE = re.compile(r"\.(jpg|jpeg|png|webp)(\?|$)", re.I)


def image_map_from_products(products: list[dict], known_nav_ids: set[str],
                            cfg: dict | None = None) -> dict:
    """原始商品列表 → {navId: image}；只保留已知 navId 与真实图片 URL。"""
    known = {str(x) for x in (known_nav_ids or set()) if str(x).strip()}
    items: list[dict] = []
    skipped = {"unknownNav": 0, "noImage": 0, "invalid": 0}
    seen: set[str] = set()
    for product in products or []:
        if not isinstance(product, dict):
            continue
        mapped = api_nav.map_product(product, cfg or {})
        if not mapped:
            skipped["invalid"] += 1
            continue
        nav_id = str(mapped["navId"])
        if nav_id not in known:
            skipped["unknownNav"] += 1
            continue
        path = str(product.get("path") or "").strip()
        if not path.startswith(("http://", "https://")) or not IMAGE_RE.search(path):
            skipped["noImage"] += 1
            continue
        if nav_id in seen:
            continue
        seen.add(nav_id)
        items.append({"navId": nav_id, "image": path})
    items.sort(key=lambda x: x["navId"])
    return {"items": items, "skipped": skipped,
            "missing": sorted(known - seen)}


def run_sync_images(root: Path | str, *, http_fn: Callable | None = None,
                    sleep_fn: Callable | None = None, network: bool = False,
                    dry_run: bool = True) -> dict:
    """拉列表 → 建主图映射 → 可选写 B 类文件。默认零网络零写盘。"""
    base = Path(root)
    cfg = dict(api_nav.DEFAULT_CONFIG, **(load_json(base / "config" / "api-nav.json", {}) or {}))
    if cfg.get("enabled") is False:
        return {"stage": "sync-images", "skipped": True, "reason": "config enabled=false",
                "ok": True, "wrote": False}
    fetched = api_nav.fetch_all(cfg, http_fn=http_fn, sleep_fn=sleep_fn, network=network)
    nav_doc = load_json(base / "data" / "navlinks.json", {}) or {}
    known = {str(n.get("navId")) for n in (nav_doc.get("items") or [])
             if isinstance(n, dict) and n.get("navId")}
    mapped = image_map_from_products(fetched["items"], known, cfg)
    errors = [str(x) for x in (fetched["meta"].get("errors") or [])]
    report: dict[str, Any] = {
        "stage": "sync-images",
        "ok": not errors,
        "dryRun": bool(dry_run),
        "network": bool(network),
        "fetched": fetched["meta"]["fetched"],
        "apiCount": fetched["meta"]["count"],
        "mapped": len(mapped["items"]),
        "knownNav": len(known),
        "missing": len(mapped["missing"]),
        "skipped": mapped["skipped"],
        "errors": errors,
        "wrote": False,
    }
    if dry_run:
        return report
    path = base / "data" / "nav-images.json"
    path.write_text(json.dumps({
        "schema": "nav-images/v1",
        "source": "list-api.path",
        "items": mapped["items"],
        "missing": mapped["missing"],
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report["wrote"] = True
    report["file"] = str(path.relative_to(base))
    return report


def run_catalog_images(root: Path | str, *, sources: list[str], http_fn: Callable | None = None,
                       sleep_fn: Callable | None = None, network: bool = False,
                       dry_run: bool = True) -> dict:
    """多源图片采集：逐源拉列表 → image_from_list → 幂等合并 nav-images.json。

    只有 catalog-sources.json 注册且实现 image_from_list 的源参与；单源失败不阻断。
    flowcard 走 run_sync_images 的原生 path 逻辑，不在本函数覆盖。
    """
    import catalog
    from catalog import _common as C

    base = Path(root)
    nav_doc = load_json(base / "data" / "navlinks.json", {}) or {}
    known = {str(n.get("navId")) for n in (nav_doc.get("items") or [])
             if isinstance(n, dict) and n.get("navId")}
    all_items: list[dict] = []
    per_source: list[dict] = []
    for name in sources:
        try:
            source_obj = catalog.get_source(name, base)
        except Exception as exc:
            per_source.append({"source": name, "ok": False,
                               "reason": f"{type(exc).__name__}: {exc}", "items": 0})
            continue
        if "image_from_list" not in type(source_obj).__dict__:
            per_source.append({"source": name, "ok": True, "skipped": True,
                               "reason": "该源未实现 image_from_list", "items": 0})
            continue
        cfg = dict(source_obj.default_config(), **source_obj.config)
        if cfg.get("enabled") is False:
            per_source.append({"source": name, "ok": True, "skipped": True,
                               "reason": "enabled=false", "items": 0})
            continue
        try:
            fetched = source_obj.fetch_list(cfg, http_fn=http_fn, sleep_fn=sleep_fn, network=network)
        except Exception as exc:
            per_source.append({"source": name, "ok": False,
                               "reason": f"{type(exc).__name__}: {exc}", "items": 0})
            continue
        pairs = [(raw, mapped) for raw in fetched["items"]
                 if (mapped := source_obj.map_item(raw, cfg)) is not None]
        found: list[dict] = []
        for raw, nav in pairs:
            nav_id = str(nav.get("navId") or "")
            if nav_id not in known:
                continue
            url = source_obj.image_from_list(raw, nav, cfg)
            if url.startswith(("http://", "https://")):
                found.append({"navId": nav_id, "image": url})
        all_items.extend(found)
        per_source.append({"source": name, "ok": True, "items": len(found),
                           "fetched": fetched["meta"]["fetched"]})

    merged = C.upsert_images(base, all_items, sources=sources, dry_run=dry_run)
    errors = [s["reason"] for s in per_source if not s["ok"]]
    report = {
        "stage": "sync-images-catalog", "sources": sources,
        "ok": not errors, "errors": errors, "perSource": per_source,
        "candidates": len(all_items), "merged": merged,
        "wrote": merged.get("wrote", False), "dryRun": bool(dry_run),
    }
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="商品主图映射（默认 dry-run，零网络零写盘）")
    parser.add_argument("--root", default=str(REPO_ROOT), help="实例仓根目录")
    parser.add_argument("--apply", action="store_true", help="实际写 data/nav-images.json")
    parser.add_argument("--network", action="store_true", help="启用真实请求（默认零网络）")
    parser.add_argument("--sources", default="", help="逗号分隔的 catalog 源（多源图片采集）")
    args = parser.parse_args(argv)
    if args.sources.strip():
        sources = [s.strip() for s in args.sources.split(",") if s.strip()]
        report = run_catalog_images(args.root, sources=sources,
                                    network=args.network, dry_run=not args.apply)
    else:
        report = run_sync_images(args.root, network=args.network, dry_run=not args.apply)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok", False) else 1


if __name__ == "__main__":
    raise SystemExit(main())
