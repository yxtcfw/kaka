"""旧树消费者兼容层：把 question-tree/v1 映射成旧代码熟悉的 node 视图。

纪律：
- 只读转换，不写盘；不修改传入文档。
- 旧 tree/v1 文档原样返回 nodes，保证历史测试与 fixture 不回归。
- 新 question-tree/v1 只暴露问题类字段，不补造 parent/children/topic 等旧语义。
- curate/grow 这类会写回旧树的阶段必须显式识别新 schema 并拒绝执行，见 is_question_tree()。
"""
from __future__ import annotations

from typing import Any

QUESTION_SCHEMA = "question-tree/v1"
LEGACY_SCHEMA = "tree/v1"


def is_question_tree(doc: Any) -> bool:
    return isinstance(doc, dict) and str(doc.get("schema") or "") == QUESTION_SCHEMA


def tree_nodes(doc: Any) -> list[dict]:
    """统一取出节点视图：新树取 concepts 并补 label/topic 兼容字段。"""
    if not isinstance(doc, dict):
        return []
    if is_question_tree(doc):
        nodes: list[dict] = []
        for concept in doc.get("concepts") or []:
            if not isinstance(concept, dict):
                continue
            node = dict(concept)
            label = str(concept.get("prefLabel") or "")
            node.setdefault("label", label)
            node.setdefault("topic", label)
            node.setdefault("coreQuestion", label)
            nodes.append(node)
        return nodes
    return [n for n in (doc.get("nodes") or []) if isinstance(n, dict)]


def tree_node_count(doc: Any) -> int:
    return len(tree_nodes(doc))
