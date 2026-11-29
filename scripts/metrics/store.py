"""回流落盘：明细写 data/metrics/latest.json，脱敏摘要写 reports/metrics.json。

2026-11-29 新规则：运营数据可进 git/云端；key 永不进 git（本模块只写摘要，不含 key）。
所有写方法接受 dry_run；dry_run=True 零写盘。路径由 root 派生。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from tree.store import atomic_write_json, load_json

LATEST_PATH = "data/metrics/latest.json"
REPORT_NAME = "metrics"


def load_latest(root: Any) -> dict:
    doc = load_json(Path(root) / LATEST_PATH, {})
    return doc if isinstance(doc, dict) else {}


def write_metrics(
    root: Any,
    doc: dict,
    summary: dict,
    *,
    dry_run: bool = False,
    write_latest: bool = True,
) -> dict:
    """写明细与摘要；返回写入的相对路径列表。dry_run 零写盘。

    write_latest=False 用于降级：只留摘要、不写 latest.json（避免假数据冒充真实）。
    """
    written: dict[str, str] = {}
    if dry_run:
        return written
    if write_latest:
        atomic_write_json(Path(root) / LATEST_PATH, doc)
        written["latest"] = LATEST_PATH
    atomic_write_json(Path(root) / "reports" / f"{REPORT_NAME}.json", summary)
    written["report"] = f"reports/{REPORT_NAME}.json"
    return written


__all__ = ["LATEST_PATH", "REPORT_NAME", "load_latest", "write_metrics"]
