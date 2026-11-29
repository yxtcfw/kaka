"""内容树存储层：原子写、快照、轻量 state、报告落盘、信号统计。

仅 Python3 标准库。所有写方法接受 dry_run；dry_run=True 时零写盘。
路径一律由调用方传入的 root 派生，避免测试写到真实仓库。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

STATE_NAME = ".tree-state.json"


def load_json(path: Any, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return default


def atomic_write_json(path: Any, doc: Any) -> None:
    """同目录临时文件 + os.replace + fsync，避免半写。"""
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


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def snapshot_tree(
    root: Any,
    tag: str,
    *,
    dry_run: bool = False,
    now_fn: Optional[Callable[[], str]] = None,
    source: str = "data/tree.json",
) -> Optional[str]:
    """写树前留快照；返回相对路径。dry_run 不创建目录。"""
    source_path = Path(root) / source
    if not source_path.exists() or dry_run:
        return None
    stamp = (now_fn or utc_now)().replace(":", "-")
    target_dir = Path(root) / "snapshots" / f"before-{tag}-{stamp}"
    target = target_dir / "tree.json"
    target_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source_path, target)
    return f"snapshots/before-{tag}-{stamp}/tree.json"


def write_report(root: Any, name: str, report: dict, *, dry_run: bool = False) -> Optional[str]:
    """报告落盘；dry_run 零写盘。"""
    if dry_run:
        return None
    rel = f"reports/{name}.json"
    atomic_write_json(Path(root) / rel, report)
    return rel


def load_state(root: Any) -> dict:
    doc = load_json(Path(root) / "reports" / STATE_NAME, {})
    return doc if isinstance(doc, dict) else {}


def save_state(root: Any, state: dict, *, dry_run: bool = False) -> Optional[str]:
    """轻量运行时状态（上次词集合指纹、上次成功 grow 时间）。"""
    if dry_run:
        return None
    rel = f"reports/{STATE_NAME}"
    atomic_write_json(Path(root) / rel, state)
    return rel


def signals_terms(signals_doc: Any) -> list[str]:
    if not isinstance(signals_doc, dict):
        return []
    items = signals_doc.get("items") or []
    if not isinstance(items, list):
        return []
    return [
        term
        for item in items
        if isinstance(item, dict)
        for term in [str(item.get("term") or "").strip()]
        if term
    ]


def compute_stats(signals_doc: Any, state: Optional[dict] = None) -> dict:
    """从 signals 现算 count/sources/newRate，替代生产仓 state.signals。"""
    if not isinstance(signals_doc, dict):
        signals_doc = {}
    items = signals_doc.get("items") or []
    if not isinstance(items, list):
        items = []
    terms = [
        str(item.get("term") or "").strip()
        for item in items
        if isinstance(item, dict) and str(item.get("term") or "").strip()
    ]
    sources = {
        str(item.get("source") or "").strip()
        for item in items
        if isinstance(item, dict) and str(item.get("source") or "").strip()
    }
    previous = set((state or {}).get("signatures") or [])
    new_count = len([term for term in terms if term not in previous])
    count = len(terms)
    return {
        "count": count,
        "sources": len(sources),
        "newRate": round(new_count / count, 4) if count else 0.0,
    }
