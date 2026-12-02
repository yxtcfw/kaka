"""models.adapter —— 把模型接入 tree.grow 的 suggest_fn 契约（M2）。

设计纪律：
- grow 只消费 {grouped, newNodes, note}；adapter 严格收敛这三个字段，
  丢弃模型可能夹带的 questionId/id/author/byline/origin/url/href 脚本字段。
- 硬约束（parent 合法性/深度/节点数/重复 label/id）仍由 grow.py 校验，
  模型产出只作候选，adapter 不自行美化或补 id。
- 失败路径（缺 key / 全 provider 失败 / 非法 JSON）不返回 None（grow 会直接 .get()），
  而是回退 tree.grow.local_suggestion 并在 note 标 degraded，绝不伪造模型提案。
- 元数据只留 provider / model / 8 位指纹 / attempts 计数；报告/状态不落明文 key。
- 零写盘：本模块不写任何文件；模型状态落盘由调用方按需通过 generate(root=...) 控制。
"""
from __future__ import annotations

from typing import Any, Callable, Optional

from .base import ModelError
from .prompts import build_grow_prompt

# adapter 允许的提案字段（与 grow 消费契约一致）
ALLOWED_TOP = ("grouped", "newNodes", "note")
ALLOWED_NODE = ("label", "parent", "topic", "keywords")
FORBIDDEN = ("id", "questionId", "author", "byline", "origin", "url", "href")


def normalize_suggestion(data: Any, note_prefix: str = "") -> dict:
    """把模型回复收敛为 {grouped, newNodes, note}，丢弃脚本字段。"""
    if not isinstance(data, dict):
        raise ModelError("模型回复不是 JSON 对象", code="bad_suggestion")
    grouped_raw = data.get("grouped")
    grouped: dict[str, list[str]] = {}
    if isinstance(grouped_raw, dict):
        for key, value in grouped_raw.items():
            kid = str(key).strip()
            if not kid or kid in FORBIDDEN:
                continue
            if isinstance(value, list):
                grouped[kid] = [str(w).strip()[:40] for w in value if str(w).strip()][:30]

    nodes: list[dict] = []
    for item in (data.get("newNodes") or []):
        if not isinstance(item, dict):
            continue
        node = {}
        for field in ALLOWED_NODE:
            if field not in item:
                continue
            if field == "keywords":
                value = item.get("keywords")
                node[field] = [str(w).strip()[:40] for w in value if str(w).strip()][:30] \
                    if isinstance(value, list) else []
            else:
                node[field] = str(item.get(field) or "").strip()[:60]
        # 缺 label 或 parent 的提案无意义，直接丢弃（grow 也会拒，但这里先收敛）
        if node.get("label") and node.get("parent"):
            nodes.append(node)

    note = str(data.get("note") or "").strip()[:80]
    if note_prefix:
        note = f"{note_prefix} {note}".strip()[:120]
    return {"grouped": grouped, "newNodes": nodes, "note": note}


def make_suggest_fn(
    config: dict,
    *,
    provider: Optional[str] = None,
    root: Any = None,
    env: Any = None,
    fetch_fn: Optional[Callable] = None,
    dry_run: bool = False,
    clock: Optional[Callable] = None,
    on_result: Optional[Callable[[dict], None]] = None,
) -> Callable[[list[str], dict, dict, dict], dict]:
    """构造可注入 grow.run_grow_tree(suggest_fn=...) 的建议函数。

    provider=None 时用 config.defaultProvider（骨架默认 mock）。
    on_result 可接收生成元信息（只含指纹，不含明文 key），供 CLI 汇总报告。
    """
    from tree.grow import local_suggestion  # 延迟导入，避免包初始化环
    from .keypad import generate  # 延迟导入，避免 __init__ 初始化环

    def suggest(terms: list[str], rules: dict, tree_doc: dict, opts: dict) -> dict:
        messages = build_grow_prompt(terms, rules, tree_doc, opts)
        try:
            result = generate(
                messages, config, forced_provider=provider,
                root=root, env=env, fetch_fn=fetch_fn,
                dry_run=dry_run, clock=clock,
            )
        except Exception as exc:  # 任何异常都按降级处理，不崩主链、不伪造
            result = {"ok": False, "error": f"unexpected:{type(exc).__name__}", "meta": {}}

        if on_result is not None:
            on_result({
                "ok": bool(result.get("ok")),
                "error": str(result.get("error") or ""),
                "provider": str((result.get("meta") or {}).get("provider") or provider or ""),
                "model": str((result.get("meta") or {}).get("model") or ""),
                "usedKeyFingerprint": (result.get("meta") or {}).get("usedKeyFingerprint"),
                "attemptCount": int((result.get("meta") or {}).get("attemptCount") or 0),
            })

        if not result.get("ok"):
            fallback = local_suggestion(
                terms, rules, tree_doc,
                min_terms=int(opts.get("minTermsPerNode") or 8),
                max_new=int(opts.get("maxNewNodes") or 3),
            )
            fallback["note"] = (
                f"模型不可用({result.get('error') or 'unknown'})，已回退本地确定性提案"
            )[:120]
            return fallback

        meta = result.get("meta") or {}
        fp = meta.get("usedKeyFingerprint")
        prefix = f"model:{meta.get('provider') or provider or '?'} fp:{fp or 'none'}"
        try:
            return normalize_suggestion(result.get("data"), note_prefix=prefix)
        except ModelError:
            fallback = local_suggestion(
                terms, rules, tree_doc,
                min_terms=int(opts.get("minTermsPerNode") or 8),
                max_new=int(opts.get("maxNewNodes") or 3),
            )
            fallback["note"] = "模型回复非法，已回退本地确定性提案"
            return fallback

    return suggest


__all__ = [
    "ALLOWED_TOP", "ALLOWED_NODE", "FORBIDDEN",
    "make_suggest_fn", "normalize_suggestion",
]
