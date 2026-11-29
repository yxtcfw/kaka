"""内容树契约 tree/v1：校验、规范化与确定性节点 ID。

仅 Python3 标准库。边由 nodes[].parent 与 root.children / nodes[].children
双向表示；本模块负责保证两者一致、无重复 id、无环。
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

TREE_SCHEMA = "tree/v1"
_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def make_node_id(label: str) -> str:
    """由标签生成稳定 ID，重复运行不会造出第二个节点。"""
    digest = hashlib.sha256(label.strip().encode("utf-8")).hexdigest()[:8]
    return f"auto-{digest}"


def empty_tree(root_id: str = "n0", label: str = "", topic: str = "") -> dict:
    """骨架空树；标签留空，由实例仓 A 类决策填充。"""
    return {
        "schema": TREE_SCHEMA,
        "version": 0,
        "root": {
            "id": root_id,
            "label": label,
            "topic": topic,
            "children": [],
        },
        "nodes": [],
    }


def validate_tree(doc: Any) -> list[str]:
    """返回结构错误列表；空列表表示合法。"""
    errors: list[str] = []
    if not isinstance(doc, dict):
        return ["tree 必须是对象"]

    if doc.get("schema") != TREE_SCHEMA:
        errors.append(f"schema 必须为 {TREE_SCHEMA}")

    version = doc.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        errors.append("version 必须为非负整数")

    root = doc.get("root")
    if not isinstance(root, dict):
        return errors + ["root 必须是对象"]
    for key in ("id", "label", "topic", "children"):
        if key not in root:
            errors.append(f"root 缺少字段 {key}")
    root_id = root.get("id")
    if root_id is not None and (not isinstance(root_id, str) or not _ID_RE.match(root_id)):
        errors.append("root.id 必须为 [A-Za-z0-9_-]+ 字符串")
    if not isinstance(root.get("children", []), list):
        errors.append("root.children 必须为数组")

    nodes = doc.get("nodes")
    if not isinstance(nodes, list):
        return errors + ["nodes 必须为数组"]

    by_id: dict[str, dict] = {}
    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            errors.append(f"nodes[{index}] 必须是对象")
            continue
        for key in ("id", "label", "topic", "parent", "children"):
            if key not in node:
                errors.append(f"nodes[{index}] 缺少字段 {key}")
        node_id = node.get("id")
        if not isinstance(node_id, str) or not _ID_RE.match(node_id or ""):
            errors.append(f"nodes[{index}].id 非法")
            continue
        if node_id == root_id:
            errors.append(f"nodes[{index}].id 与 root.id 重复")
        if node_id in by_id:
            errors.append(f"重复节点 id：{node_id}")
        by_id[node_id] = node
        if not isinstance(node.get("children", []), list):
            errors.append(f"nodes[{node_id}].children 必须为数组")
        keywords = node.get("keywords", [])
        if keywords is not None and (
            not isinstance(keywords, list)
            or any(not isinstance(term, str) for term in keywords)
        ):
            errors.append(f"nodes[{node_id}].keywords 必须为字符串数组")

    # parent 引用必须存在，且不能自指
    for node_id, node in by_id.items():
        parent = node.get("parent")
        if parent != root_id and parent not in by_id:
            errors.append(f"节点 {node_id} 的 parent 不存在：{parent}")
        if parent == node_id:
            errors.append(f"节点 {node_id} 的 parent 指向自身")

    # root.children 与 nodes[].children 双向一致
    root_children = root.get("children", [])
    if isinstance(root_children, list):
        for child in root_children:
            if child not in by_id:
                errors.append(f"root.children 引用不存在的节点：{child}")
            elif by_id[child].get("parent") != root_id:
                errors.append(f"root.children 中 {child} 的 parent 不是 root")
        for node_id, node in by_id.items():
            if node.get("parent") == root_id and node_id not in root_children:
                errors.append(f"节点 {node_id} 的 parent 是 root 但未列入 root.children")

    for node_id, node in by_id.items():
        children = node.get("children", [])
        if not isinstance(children, list):
            continue
        for child in children:
            if child not in by_id:
                errors.append(f"节点 {node_id}.children 引用不存在的节点：{child}")
            elif by_id[child].get("parent") != node_id:
                errors.append(f"节点 {node_id}.children 中 {child} 的 parent 不匹配")
        for child_id, child in by_id.items():
            if child.get("parent") == node_id and child_id not in children:
                errors.append(f"节点 {child_id} 的 parent 是 {node_id} 但未列入其 children")

    # 环检测：parent 链上溯必须终止于 root
    for node_id in by_id:
        seen = {node_id}
        cursor = by_id[node_id].get("parent")
        for _ in range(len(by_id) + 1):
            if cursor == root_id:
                break
            if cursor in seen or cursor not in by_id:
                errors.append(f"节点 {node_id} 的 parent 链存在环或断链")
                break
            seen.add(cursor)
            cursor = by_id[cursor].get("parent")
        else:
            errors.append(f"节点 {node_id} 的 parent 链过长")

    return errors


def normalize_tree(doc: dict) -> dict:
    """修正可安全修复的结构问题（children 去重/补字段），不改 parent。"""
    tree = dict(doc)
    root = dict(tree.get("root") or {})
    root.setdefault("children", [])
    root["children"] = list(dict.fromkeys(root["children"]))
    nodes = []
    for node in tree.get("nodes") or []:
        item = dict(node)
        item.setdefault("children", [])
        item["children"] = list(dict.fromkeys(item["children"]))
        nodes.append(item)
    tree["root"] = root
    tree["nodes"] = nodes
    return tree
