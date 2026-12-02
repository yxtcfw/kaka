"""articles.nav_selector —— 选题取材（N 系列）。

按当前选题节点的 slug 命中 navlinks.json 的 tags 数组（v3 六字段，
topic:<slug> 机器标签），取前 N 篇 navId，作为该节点文章唯一事实层来源。
两种模式（config/selection.json）：
- top3：navId 稳定排序取前 N（默认）。零状态、可复现。
- sequential：按 navId 顺序轮转游标，每次取接下来 N 篇；游标写 statePath（B 类运行时），
  到达末尾回绕。dry_run 零写盘（只在内存推进，不落游标）。

纪律：只读 tags，不自动关联、不改 nav、不产数字；无命中返回空（由上层跳过留痕）。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

DEFAULT_SELECTION = {
    "schema": "selection/v1",
    "mode": "top3",
    "count": 3,
    "seed": "selection-v1",
    "statePath": "reports/.selection-state.json",
}


def load_selection_config(root: Any) -> dict:
    """读取选题配置；缺文件/非法 JSON 回退默认。"""
    fp = Path(root) / "config" / "selection.json"
    try:
        doc = json.loads(fp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(DEFAULT_SELECTION)
    return dict(DEFAULT_SELECTION, **(doc if isinstance(doc, dict) else {}))


def _stable_rank(nav_id: str, seed: str) -> str:
    """稳定排序键：seed + navId 的哈希，保证同配置下结果可复现且与顺序无关。"""
    return hashlib.sha256(f"{seed}:{nav_id}".encode("utf-8")).hexdigest()


def select_nav_ids(
    slug: str,
    nav_doc: dict | None,
    cfg: dict | None = None,
    *,
    root: Any = None,
    dry_run: bool = False,
) -> tuple[list[str], dict]:
    """按 slug 选题取材，返回 (navId 列表, 元信息)。

    meta 含 mode/slug/count/candidateCount/pointer，供报告留痕。
    """
    cfg = dict(DEFAULT_SELECTION, **(cfg or {}))
    mode = str(cfg.get("mode") or "top3")
    count = max(0, int(cfg.get("count") or 3))
    seed = str(cfg.get("seed") or "selection-v1")
    candidates = sorted(
        str(c.get("navId") or "")
        for c in ((nav_doc or {}).get("items") or [])
        if isinstance(c, dict)
        and c.get("navId")
        and slug in (c.get("tags") or [])
    )
    meta = {"mode": mode, "slug": slug, "count": count,
            "candidateCount": len(candidates), "pointer": 0}
    if not candidates or count == 0:
        return [], meta

    if mode == "sequential":
        pointer = 0
        state_path = Path(root) / str(cfg.get("statePath") or DEFAULT_SELECTION["statePath"]) \
            if root is not None else None
        if state_path is not None and state_path.is_file():
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
                pointer = max(0, int((state.get("pointers") or {}).get(slug) or 0))
            except (OSError, ValueError, TypeError):
                pointer = 0
        chosen = [candidates[(pointer + i) % len(candidates)] for i in range(min(count, len(candidates)))]
        meta["pointer"] = pointer
        meta["nextPointer"] = (pointer + len(chosen)) % len(candidates)
        if root is not None and not dry_run:
            state: dict = {}
            if state_path.is_file():
                try:
                    state = json.loads(state_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    state = {}
            pointers = dict(state.get("pointers") or {})
            pointers[slug] = meta["nextPointer"]
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(
                json.dumps(dict(state, pointers=pointers), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        return chosen, meta

    # 默认 top3：稳定哈希排序，零状态。
    ranked = sorted(candidates, key=lambda n: (_stable_rank(n, seed), n))
    return ranked[:count], meta


__all__ = ["DEFAULT_SELECTION", "load_selection_config", "select_nav_ids"]
