"""问题契约校验器（生产模块，仅 Python3 标准库）。

把批次 0 的受限 JSON Schema 校验从测试文件落成生产门禁：
- schemas/question-tree-v1.json        问题概念树契约 + QT001–QT007
- schemas/question-candidates-v1.json  候选证据层契约 + QC001–QC007

纪律：
- 只实现契约声明的 x-supportedKeywords 子集，不引入 jsonschema 等第三方依赖。
- 校验函数纯函数、零写盘；失败返回字段路径 + 规则编号，不静默丢弃、不补造数据。
- 契约文件缺失时不伪造 schema，直接返回明确的缺文件错误。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

TREE_SCHEMA_FILE = "question-tree-v1.json"
CANDIDATE_SCHEMA_FILE = "question-candidates-v1.json"

INTENTS = {
    "location", "selection", "comparison", "eligibility", "procedure",
    "risk", "specification", "troubleshoot", "cost", "validity",
}
TREE_FORBIDDEN = {
    "articles", "articleIds", "navIds", "navlinks", "contentRefs", "contents",
    "contentIds", "url", "href", "links", "sourceUrl", "backlinks",
    "body", "evidence", "confidence", "term", "source", "query", "status",
    "publishedAt", "price", "specs",
}
CANDIDATE_FORBIDDEN = {"concepts", "tree", "questionId", "body", "url", "href", "image"}
QUESTION_MARKERS = ("怎么", "如何", "哪里", "哪些", "什么", "是否", "要不要", "会不会", "吗", "为什么")


def load_lexicon(root: Any) -> dict:
    """读领域词表 config/lexicon.json；缺失/非法返回空结构（调用方按「无词表」处理）。"""
    try:
        doc = json.loads((Path(root) / "config" / "lexicon.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _bucket_words(lexicon: dict | None) -> set[str]:
    """裸主题桶词表来自 config/lexicon.json 的 tree.bucketWords（代码不写死主题词）。

    词表缺失时返回空集：QT004 只少一条 warning，不影响 errors，校验不会因此放过结构问题。
    """
    part = (lexicon or {}).get("tree")
    raw = (part or {}).get("bucketWords") if isinstance(part, dict) else None
    if not isinstance(raw, list):
        return set()
    return {str(x) for x in raw if str(x).strip()}


def _dump_key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def validate(value: Any, schema: dict, root: Optional[dict] = None, path: str = "$") -> list[str]:
    """JSON Schema draft-07 受限子集校验，返回错误字符串列表。"""
    errors: list[str] = []
    root = root if root is not None else schema

    def fail(msg: str) -> None:
        errors.append(f"{path}: {msg}")

    if "$ref" in schema:
        ref = str(schema["$ref"])
        if not ref.startswith("#/"):
            fail(f"unsupported $ref {ref}")
            return errors
        target: Any = root
        for token in ref[2:].split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            if not isinstance(target, dict) or token not in target:
                fail(f"unresolvable $ref {ref}")
                return errors
            target = target[token]
        return validate(value, target, root, path)

    if "const" in schema and value != schema["const"]:
        fail(f"const mismatch, expected {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        fail(f"not in enum {schema['enum']!r}")

    kind = schema.get("type")
    if kind == "object" and not isinstance(value, dict):
        fail("expected object")
    elif kind == "array" and not isinstance(value, list):
        fail("expected array")
    elif kind == "string" and not isinstance(value, str):
        fail("expected string")
    elif kind == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
        fail("expected integer")
    elif kind == "number" and (isinstance(value, bool) or not isinstance(value, (int, float))):
        fail("expected number")

    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                fail(f"missing required key {key!r}")
        props = schema.get("properties", {})
        for key, sub in props.items():
            if key in value:
                errors.extend(validate(value[key], sub, root, f"{path}.{key}"))
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    fail(f"additional property {key!r} is forbidden")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            fail(f"expected at least {schema['minItems']} items")
        if "items" in schema:
            for idx, item in enumerate(value):
                errors.extend(validate(item, schema["items"], root, f"{path}[{idx}]"))
        if schema.get("uniqueItems") and len({_dump_key(x) for x in value}) != len(value):
            fail("duplicate items")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            fail(f"string shorter than {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            fail(f"string longer than {schema['maxLength']}")
        if "pattern" in schema and not re.search(str(schema["pattern"]), value):
            fail(f"pattern mismatch {schema['pattern']!r}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            fail(f"below minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            fail(f"above maximum {schema['maximum']}")

    return errors


def load_schema(root: Any, filename: str, schema_doc: Optional[dict] = None) -> Optional[dict]:
    """从 <root>/schemas/<filename> 加载契约；可注入 schema_doc 供测试。"""
    if schema_doc is not None:
        return schema_doc
    path = Path(root) / "schemas" / filename
    if not path.exists():
        return None
    doc = json.loads(path.read_text(encoding="utf-8"))
    return doc if isinstance(doc, dict) else None


def tree_semantic_errors(doc: dict, lexicon: dict | None = None) -> tuple[list[str], list[str]]:
    """QT001–QT007；返回 (errors, warnings)。"""
    errors: list[str] = []
    warnings: list[str] = []
    concepts = doc.get("concepts") or []
    ids = [c.get("id") for c in concepts if isinstance(c, dict)]
    id_set = set(ids)
    if len(ids) != len(id_set):
        errors.append("QT002 duplicate concept id")

    for concept in concepts:
        if not isinstance(concept, dict):
            errors.append("QT001 concept is not an object")
            continue
        cid = str(concept.get("id") or "<unknown>")
        for key in concept:
            if key in TREE_FORBIDDEN:
                errors.append(f"QT001/QT005 {cid}: forbidden tree field {key!r}")
        for field in ("broader", "related", "children"):
            for ref in concept.get(field) or []:
                if ref not in id_set:
                    errors.append(f"QT002 {cid}: {field} orphan ref {ref!r}")
                if ref == cid:
                    errors.append(f"QT002 {cid}: {field} self ref")
        parent = concept.get("parent")
        if parent:
            if parent not in id_set:
                errors.append(f"QT002 {cid}: parent orphan ref {parent!r}")
            if parent == cid:
                errors.append(f"QT002 {cid}: parent self ref")
        label = str(concept.get("prefLabel") or "")
        if label in _bucket_words(lexicon) or not any(m in label for m in QUESTION_MARKERS):
            warnings.append(f"QT004 {cid}: prefLabel is not a question class: {label!r}")

    by_id = {c.get("id"): c for c in concepts if isinstance(c, dict)}
    for concept in concepts:
        if not isinstance(concept, dict):
            continue
        cid = concept.get("id")
        parent = concept.get("parent")
        if parent and cid not in (by_id.get(parent, {}).get("children") or []):
            errors.append(f"QT003 {cid}: parent {parent} does not list it in children")
        for child in concept.get("children") or []:
            if by_id.get(child, {}).get("parent") != cid:
                errors.append(f"QT003 {cid}: child {child} has mismatched parent")

    # related 是 SKOS 对称关系，允许互指；环检测只走 parent + broader 单向边。
    graph: dict[Any, set] = {}
    for concept in concepts:
        if not isinstance(concept, dict):
            continue
        cid = concept.get("id")
        edges = set(concept.get("broader") or [])
        if concept.get("parent"):
            edges.add(concept["parent"])
        graph[cid] = edges
    visiting: set[Any] = set()
    visited: set[Any] = set()

    def walk(node: Any) -> None:
        if node in visiting:
            errors.append(f"QT003 cycle at {node!r}")
            return
        if node in visited:
            return
        visiting.add(node)
        for nxt in graph.get(node, ()):
            walk(nxt)
        visiting.discard(node)
        visited.add(node)

    for node in graph:
        walk(node)

    for concept in concepts:
        if isinstance(concept, dict) and concept.get("intent") not in INTENTS:
            errors.append(f"QT006 {concept.get('id')}: invalid intent")

    seen: set[tuple] = set()
    for concept in concepts:
        if not isinstance(concept, dict):
            continue
        key = (concept.get("intent"), concept.get("prefLabel"))
        if key in seen:
            errors.append(f"QT007 duplicate prefLabel under {key[0]!r}: {key[1]!r}")
        seen.add(key)

    return errors, warnings


def candidate_semantic_errors(doc: dict, tree_doc: Optional[dict] = None) -> list[str]:
    """QC001–QC007；无 tree_doc 时跳过跨文档引用检查。"""
    errors: list[str] = []
    tree_ids = set()
    if isinstance(tree_doc, dict):
        tree_ids = {c.get("id") for c in tree_doc.get("concepts") or [] if isinstance(c, dict)}
    for key in CANDIDATE_FORBIDDEN & set(doc):
        errors.append(f"QC002 candidate document contains tree/content field {key!r}")

    for item in doc.get("candidates") or []:
        if not isinstance(item, dict):
            errors.append("QC001 candidate is not an object")
            continue
        label = str(item.get("term") or "<unknown>")
        for key in item:
            if key in {"evidenceText", "evidenceUrl", "rawBody"}:
                errors.append(f"QC001 {label}: forbidden evidence payload {key!r}")
        for field in item.get("evidence") or []:
            if field not in {"term", "source", "query"}:
                errors.append(f"QC001 {label}: invalid evidence field {field!r}")
        status = item.get("status")
        if status in ("accepted", "rejected") and not item.get("reason"):
            errors.append(f"QC004 {label}: {status} requires reason")
        if status == "accepted" and not item.get("matchedConceptId"):
            errors.append(f"QC004 {label}: accepted requires matchedConceptId")
        if tree_ids and item.get("matchedConceptId") and item["matchedConceptId"] not in tree_ids:
            errors.append(f"QC005 {label}: orphan matchedConceptId {item['matchedConceptId']!r}")
        question = str(item.get("candidateQuestion") or "")
        if re.search(r"\d", question):
            errors.append(f"QC006 {label}: candidateQuestion contains a number: {question!r}")
        if item.get("intent") not in INTENTS:
            errors.append(f"QC007 {label}: invalid intent")
    return errors


def validate_tree_contract(
    doc: Any,
    *,
    root: Any = None,
    schema_doc: Optional[dict] = None,
    include_warnings: bool = False,
    lexicon: Optional[dict] = None,
) -> tuple[list[str], list[str]]:
    """问题树契约门禁：结构 + QT 语义。"""
    base = root or Path(__file__).resolve().parents[2]
    schema = load_schema(base, TREE_SCHEMA_FILE, schema_doc)
    if schema is None:
        return [f"missing schema file: schemas/{TREE_SCHEMA_FILE}"], []
    if not isinstance(doc, dict):
        return ["$: expected object"], []
    errors = validate(doc, schema, schema)
    semantic, warnings = tree_semantic_errors(doc, lexicon if lexicon is not None else load_lexicon(base))
    errors.extend(semantic)
    return errors, warnings if include_warnings else []


def validate_candidate_contract(
    doc: Any,
    *,
    root: Any = None,
    tree_doc: Optional[dict] = None,
    schema_doc: Optional[dict] = None,
) -> list[str]:
    """候选契约门禁：结构 + QC 语义。"""
    schema = load_schema(root or Path(__file__).resolve().parents[2], CANDIDATE_SCHEMA_FILE, schema_doc)
    if schema is None:
        return [f"missing schema file: schemas/{CANDIDATE_SCHEMA_FILE}"]
    if not isinstance(doc, dict):
        return ["$: expected object"]
    errors = validate(doc, schema, schema)
    errors.extend(candidate_semantic_errors(doc, tree_doc))
    return errors
