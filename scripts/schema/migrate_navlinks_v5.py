"""navlinks v4 → v5 迁移器（幂等、默认 dry-run 零写盘）。

v5 只新增可选 spec 字段，不改动原有 navId/title/summary/url/source/operator/tags。
本迁移器仅升级 schema/version 与说明；spec 由采集器从接口原文逐字抽取，
迁移阶段不推断、不编造。校验失败即停下，不写盘。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

DATA_FILE = Path("data") / "navlinks.json"


def migrate_navlinks(doc: dict) -> dict:
    """纯函数：返回 v5 文档，不改入参；不编造 spec。"""
    out = dict(doc or {})
    out["schema"] = "navlinks/v5"
    out["version"] = 5
    out["_comment"] = (
        "v5 契约：在 v4 基础上增加可选 spec（接口原文直接抽取的资费/流量/通话/年龄/"
        "合约/配送/首充/限制字段）；无原文值省略整个键。"
    )
    items = out.get("items") or []
    seen: set[str] = set()
    migrated: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            migrated.append(item)
            continue
        new = dict(item)
        nav_id = str(new.get("navId") or "")
        if nav_id in seen:
            raise ValueError(f"迁移后 navId 仍冲突: {nav_id}")
        seen.add(nav_id)
        migrated.append(new)
    out["items"] = migrated
    return out


def migrate_files(root: Path | str, *, dry_run: bool = True) -> dict:
    """从磁盘迁移 navlinks.json；返回报告。dry_run 零写盘。"""
    from schema.validate_navlinks import validate_navlinks

    root = Path(root)
    path = root / DATA_FILE
    doc = json.loads(path.read_text(encoding="utf-8"))
    migrated = migrate_navlinks(doc)
    errors, warnings = validate_navlinks(migrated, root)
    report = {
        "dryRun": bool(dry_run),
        "total": len(migrated.get("items") or []),
        "errors": errors[:20],
        "warningCount": len(warnings),
        "specFilled": sum(1 for i in (migrated.get("items") or [])
                          if isinstance(i, dict) and "spec" in i),
    }
    if errors:
        report["wrote"] = False
        return report
    if not dry_run:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(migrated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    report["wrote"] = not dry_run
    return report


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="迁移 navlinks v4→v5（默认 dry-run）")
    parser.add_argument("--root", default=".", help="实例仓根目录")
    parser.add_argument("--apply", action="store_true", help="实际写盘（默认只报告）")
    args = parser.parse_args(argv)
    report = migrate_files(args.root, dry_run=not args.apply)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not report.get("errors") else 1


if __name__ == "__main__":
    raise SystemExit(main())
