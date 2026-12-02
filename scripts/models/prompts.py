"""models.prompts —— 建树提案的模型输入构造（M2）。

把 grow 传入的 terms/rules/tree/opts 压缩成结构化 prompt，要求模型只输出
{grouped, newNodes, note} 三个字段；questionId / id / 署名 / URL / 推广字段一律禁止产出。
硬约束（parent 合法性、深度、节点数、重复 label/id）由 grow.py 校验，模型只给候选。

纯函数、零网络、零写盘；长度截断防止超 token 爆上下文。
"""
from __future__ import annotations

import json
from typing import Any

MAX_TERMS = 200
MAX_NODES = 40
MAX_TERM_CHARS = 40

SYSTEM_PROMPT = (
    "你是内容树的分类提案助手。只输出一个 JSON 对象，包含且仅包含三个字段：\n"
    "- grouped: 对象，键为已有节点 id（必须来自候选 parentIds），值为归入该节点的关键词数组；\n"
    "- newNodes: 数组，每项只含 label(字符串)、parent(必须来自候选 parentIds)、"
    "topic(≤60字)、keywords(字符串数组)；\n"
    "- note: 简短说明（≤80字）。\n"
    "严禁输出 id/questionId/author/byline/origin/url/href 等脚本字段，禁止自创节点 id。"
    "只依据给出的关键词与节点摘要，不要编造事实或数字。"
)


def build_grow_prompt(
    terms: list[str],
    rules: dict,
    tree_doc: dict,
    opts: dict,
) -> list[dict]:
    """构造 messages。terms 截断、节点摘要截断；opts 决定 parentIds 与上限。"""
    clean_terms = [str(t).strip()[:MAX_TERM_CHARS] for t in (terms or []) if str(t).strip()]
    clean_terms = list(dict.fromkeys(clean_terms))[:MAX_TERMS]

    parents = [str(x) for x in (opts.get("parentIds") or ["n0"])]
    node_summary = (opts.get("nodeSummary") or [])[:MAX_NODES]
    node_summary = [
        {"id": str(n.get("id") or ""), "label": str(n.get("label") or "")[:MAX_TERM_CHARS],
         "parent": str(n.get("parent") or "")}
        for n in node_summary if isinstance(n, dict)
    ]

    payload = {
        "terms": clean_terms,
        "candidateParentIds": parents,
        "existingNodes": node_summary,
        "limits": {
            "minTermsPerNode": int(opts.get("minTermsPerNode") or 8),
            "maxNewNodes": int(opts.get("maxNewNodes") or 3),
        },
        "hints": {
            "autoNodePatterns": list((rules.get("autoNodePatterns") or {}).keys())[:MAX_NODES]
            if isinstance(rules.get("autoNodePatterns"), dict) else [],
        },
    }
    user = (
        "请为下列关键词给出内容树归类提案。\n"
        + json.dumps(payload, ensure_ascii=False)
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


__all__ = ["SYSTEM_PROMPT", "build_grow_prompt"]
