#!/usr/bin/env python3
"""常见问题（FAQ）采集器：平台公开问答接口 → data/faqs.json。

只接有公开接口的平台（当前 haoka87），零鉴权零 key。约定：
- 接口：`GET /api/shop/sysQuestion/list?displayPosition=2`，list 已含完整正文。
- 数据分两段：`official`（自动刷新，按 id 判重）+ `manual`（人工录入，刷新时保留）。
- 正文只做 HTML 标签剥离与实体还原，不改语义、不编造。
- 默认 dry-run 零网络零写盘；network + apply 才真实请求并落盘。
- 全部 I/O 由调用方注入（http_fn / atomic 写由 root 派生），便于单测。

换平台 = 改 config/faq.json 的 endpoint/displayPosition/groups，本模块不改。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Callable

SCRIPTS = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree.store import atomic_write_json, load_json  # noqa: E402
from catalog._common import html_to_text  # noqa: E402

SOURCE_NAME = "haoka87"
SCHEMA = "faqs/v1"
CONFIG_REL = "config/faq.json"
DATA_REL = "data/faqs.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    "source": SOURCE_NAME,
    "endpoint": "https://lingqu.87haoka.cn/api/shop/sysQuestion/list",
    "displayPosition": 2,
    "pageSize": 200,
    "sourcePage": "https://lingqu.87haoka.cn/shop/#/pages-sub/customer/question/index?promoCode=zkBwYZ9d",
    "groups": {"18": "通用办理", "15": "套餐与实名", "1": "基础操作",
               "17": "宽带", "3": "物流配送"},
}

OFFICIAL_SEGMENT = "official"
MANUAL_SEGMENT = "manual"


def load_config(root: Any) -> dict:
    """读 A 类规则；与默认值合并，缺文件走默认（通用）。"""
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_json(Path(root) / CONFIG_REL, {}) or {})
    return cfg


def clean_answer(html: Any) -> str:
    """富文本正文 → 纯文本：剥离标签、还原实体、压掉 &nbsp; 与多余空行。"""
    text = html_to_text(html)
    text = text.replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def build_list_url(cfg: dict) -> str:
    """列表接口 URL：endpoint + displayPosition/pageSize（GET，零鉴权）。"""
    from urllib.parse import urlencode
    endpoint = str(cfg.get("endpoint") or "").strip()
    if not endpoint:
        return ""
    params = {
        "page": 1,
        "pageSize": int(cfg.get("pageSize") or 200),
        "keyword": "",
        "typeId": -1,
        "displayPosition": int(cfg.get("displayPosition") or 2),
    }
    sep = "&" if "?" in endpoint else "?"
    return endpoint + sep + urlencode(params)


def parse_list(raw: Any, cfg: dict) -> list[dict]:
    """接口响应 → FAQ 条目（official 段）。失败/空返回空列表，不伪造。"""
    if not isinstance(raw, dict):
        return []
    data = raw.get("data")
    if not isinstance(data, dict):
        return []
    rows = data.get("list")
    if not isinstance(rows, list):
        return []
    source = str(cfg.get("source") or SOURCE_NAME)
    groups = {str(k): str(v) for k, v in (cfg.get("groups") or {}).items()}
    out: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        qid = row.get("id")
        title = str(row.get("title") or "").strip()
        answer = clean_answer(row.get("content"))
        if qid is None or not title or not answer:
            continue
        fid = f"{source}-{qid}"
        if fid in seen:
            continue
        seen.add(fid)
        out.append({
            "id": fid,
            "question": title,
            "answer": answer,
            "source": source,
            "sourceUrl": str(cfg.get("sourcePage") or ""),
            "group": groups.get(str(row.get("typeId") or ""), "其他"),
            "sourceId": str(qid),
        })
    return out


def empty_doc(cfg: dict | None = None) -> dict:
    """空 FAQ 数据骨架（两仓通用）。"""
    cfg = cfg or {}
    return {
        "schema": SCHEMA,
        "segments": [
            {"id": OFFICIAL_SEGMENT, "label": "平台官方常见问题",
             "source": str(cfg.get("source") or SOURCE_NAME),
             "sourceUrl": str(cfg.get("sourcePage") or ""), "groups": []},
            {"id": MANUAL_SEGMENT, "label": "通用办理常见问题",
             "source": "", "sourceUrl": "", "groups": []},
        ],
        "summary": {"officialCount": 0, "manualCount": 0, "total": 0},
    }


def _summarize(doc: dict) -> dict:
    counts = {}
    for seg in doc.get("segments", []):
        if not isinstance(seg, dict):
            continue
        counts[str(seg.get("id"))] = sum(
            len(g.get("items") or []) for g in (seg.get("groups") or [])
            if isinstance(g, dict)
        )
    return {"officialCount": counts.get(OFFICIAL_SEGMENT, 0),
            "manualCount": counts.get(MANUAL_SEGMENT, 0),
            "total": sum(counts.values())}


def merge_faqs(existing: dict | None, fresh: list[dict], cfg: dict) -> dict:
    """自动段按 id 刷新（含顺序）；人工段原样保留，不被采集覆盖。"""
    doc = existing if isinstance(existing, dict) and existing.get("schema") == SCHEMA else empty_doc(cfg)
    doc["schema"] = SCHEMA
    segments = [s for s in (doc.get("segments") or []) if isinstance(s, dict)]
    official = next((s for s in segments if s.get("id") == OFFICIAL_SEGMENT), None)
    if official is None:
        official = {"id": OFFICIAL_SEGMENT, "label": "平台官方常见问题",
                    "source": str(cfg.get("source") or SOURCE_NAME),
                    "sourceUrl": str(cfg.get("sourcePage") or ""), "groups": []}
        segments.insert(0, official)
    official["source"] = str(cfg.get("source") or SOURCE_NAME)
    official["sourceUrl"] = str(cfg.get("sourcePage") or "")
    # 保留人工段的一切；只重建 official 的 groups
    order = list((cfg.get("groups") or {}).values())
    by_group: dict[str, list[dict]] = {}
    for item in fresh:
        by_group.setdefault(str(item.get("group") or "其他"), []).append(item)
    ordered = [g for g in order if g in by_group] + sorted(k for k in by_group if k not in order)
    official["groups"] = [{"id": f"type-{i}", "label": name, "items": by_group[name]}
                          for i, name in enumerate(ordered)]
    doc["segments"] = segments
    doc["summary"] = _summarize(doc)
    return doc


def run_faq_sync(root: Any, *, http_fn: Callable | None = None,
                 network: bool = False, dry_run: bool = True) -> dict:
    """编排：配置 → 请求 → 解析 → 合并 → 落盘。http_fn 注入时零网络。"""
    cfg = load_config(root)
    if not cfg.get("enabled", True):
        return {"stage": "faq", "ok": True, "skipped": True, "reason": "disabled"}
    url = build_list_url(cfg)
    if not url:
        return {"stage": "faq", "ok": False, "reason": "endpoint-empty"}
    raw = None
    if network:
        if http_fn is None:
            def http_fn(u: str, timeout_ms: int = 15000) -> dict:
                import json
                import urllib.request
                req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
                return json.loads(
                    urllib.request.urlopen(req, timeout=timeout_ms / 1000).read().decode("utf-8", "ignore")
                )
        raw = http_fn(url, 15000)
    elif http_fn is not None:
        raw = http_fn(url, 15000)
    items = parse_list(raw, cfg) if raw is not None else []
    existing = load_json(Path(root) / DATA_REL, None)
    merged = merge_faqs(existing, items, cfg)
    wrote = False
    if not dry_run:
        atomic_write_json(Path(root) / DATA_REL, merged)
        wrote = True
    return {
        "stage": "faq", "ok": isinstance(raw, dict), "dryRun": bool(dry_run),
        "network": bool(network), "url": url,
        "fetched": len(items), "summary": merged.get("summary"), "wrote": wrote,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    parser = argparse.ArgumentParser(description="FAQ 采集（默认 dry-run，零网络零写盘）")
    parser.add_argument("--root", default=str(REPO_ROOT), help="实例仓根目录")
    parser.add_argument("--apply", action="store_true", help="实际写盘（默认只报告）")
    parser.add_argument("--network", action="store_true", help="启用真实请求")
    args = parser.parse_args(argv)
    report = run_faq_sync(args.root, network=args.network, dry_run=not args.apply)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
