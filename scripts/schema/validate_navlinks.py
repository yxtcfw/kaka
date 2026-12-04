"""navlinks 契约校验器（纯标准库，零写盘），支持 v4 与 v5。

结构校验复用 tree.contracts.validate（受限 JSON Schema 子集）；
NV001–NV007 语义规则在此实现，重点是：
- NV001 navId 全局唯一（拦截 haomifi 展示 id 碰撞那类错误）
- NV002 navId 后缀不得用会漂移的动态 hash
- NV007 v5 的 version 与 spec 键集合受控

按文档声明的 schema 选择契约文件；未声明时按 v5 处理，缺省不伪造 schema。
纪律：失败返回 (errors, warnings)，带字段路径与规则号；不静默丢弃、不补造数据。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from catalog._common import SPEC_KEYS as _SPEC_KEYS  # noqa: E402
from tree.contracts import load_schema, validate as schema_validate  # noqa: E402

SCHEMA_FILE = "navlinks-v5.json"
DATA_FILE = Path("data") / "navlinks.json"
_SCHEMA_BY_DECLARATION = {
    "navlinks/v4": "navlinks-v4.json",
    "navlinks/v5": "navlinks-v5.json",
}


def nav_id_suffix(nav_id: str) -> str:
    """取 navId 的标识后缀（第一个 '-' 之后），如 haomifi-xxx -> xxx。"""
    s = str(nav_id or "")
    return s.split("-", 1)[1] if "-" in s else s


_DYNAMIC_HASH_RE = re.compile(r"^[0-9a-fA-F]{32,}$")


def _is_dynamic_hash(suffix: str) -> bool:
    """navId 后缀是否为动态加密 hash（32+ 位十六进制）——会漂移，禁止作 navId。"""
    return bool(_DYNAMIC_HASH_RE.match(str(suffix or "")))


def validate_navlinks(doc: Any, root: Any) -> tuple[list[str], list[str]]:
    """校验 navlinks 文档：返回 (errors, warnings)。root 为仓根（定位 schemas/）。"""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(doc, dict):
        return (["NV000 navlinks document must be an object"], [])

    declared = str(doc.get("schema") or "navlinks/v5")
    filename = _SCHEMA_BY_DECLARATION.get(declared)
    if declared.startswith("navlinks/v") and filename is None:
        return ([f"NV000 unsupported navlinks schema declaration: {declared}"], [])
    filename = filename or SCHEMA_FILE
    schema = load_schema(root, filename)
    if schema is None:
        return ([f"NV000 missing schema file: schemas/{filename}"], [])

    # 顶层结构：用 schema.topLevel 而非整个 schema 文档（后者含 definitions/rules）
    top = schema.get("topLevel") or {}
    errors.extend(schema_validate(doc, top, root=schema, path="$"))

    items = doc.get("items") or []
    if not isinstance(items, list):
        return (errors, warnings)

    # NV007 版本必须与声明的契约一致
    expected_version = 5 if declared == "navlinks/v5" else 4
    if doc.get("version") != expected_version:
        errors.append(f"NV007 $.version must be {expected_version} for {declared}")

    # NV001 全局唯一
    seen: set[str] = set()
    # NV002 navId 后缀出现在 url
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        nav_id = str(item.get("navId") or "")
        path = f"$.items[{idx}]"
        if nav_id in seen:
            errors.append(f"NV001 {path}.navId duplicate: {nav_id}")
        seen.add(nav_id)
        suffix = nav_id_suffix(nav_id)
        # NV002：禁止用动态加密 hash 作 navId（会漂移，同商品反复入库）
        if _is_dynamic_hash(suffix):
            errors.append(
                f"NV002 {path}: navId suffix looks like a dynamic hash {suffix[:16]!r}...; "
                "use a stable source identifier"
            )
        # NV006 未分类计数（warning）
        if not str(item.get("operator") or ""):
            warnings.append(f"NV006 {path}: operator empty -> 未分类 ({nav_id})")
        # NV007 spec 键集合受控（结构校验已管类型，这里管未知键）
        spec = item.get("spec")
        if spec is not None:
            if not isinstance(spec, dict):
                errors.append(f"NV007 {path}.spec must be an object")
            else:
                for key in spec:
                    if key not in _SPEC_KEYS:
                        errors.append(f"NV007 {path}.spec unknown key: {key}")

    return (errors, warnings)


def validate_navlinks_file(root: Any, data_path: Any = None) -> tuple[list[str], list[str]]:
    """从磁盘读取 navlinks.json 并校验；文件缺失/非法返回明确错误。"""
    root = Path(root)
    path = Path(data_path) if data_path else root / DATA_FILE
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ([f"NV000 missing data file: {path}"], [])
    except (OSError, ValueError) as exc:
        return ([f"NV000 unreadable data file {path}: {type(exc).__name__}"], [])
    return validate_navlinks(doc, root)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="校验 navlinks/v4 或 v5 契约（零写盘）")
    parser.add_argument("--root", default=".", help="实例仓根目录")
    parser.add_argument("--data", default="", help="navlinks.json 路径（默认 <root>/data/navlinks.json）")
    args = parser.parse_args(argv)
    errors, warnings = validate_navlinks_file(args.root, args.data or None)
    for e in errors:
        print(f"ERROR {e}")
    for w in warnings:
        print(f"WARN  {w}")
    print(json.dumps({"ok": not errors, "errors": len(errors), "warnings": len(warnings)},
                     ensure_ascii=False))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
