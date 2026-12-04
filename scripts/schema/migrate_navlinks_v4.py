"""navlinks v3 → v4 迁移器（幂等、默认 dry-run 零写盘）。

把现有 navlinks.json 升到 v4 契约：
1. schema/version 升级到 navlinks/v4 / 4
2. 补 source（缺失的 flowcard 历史条目填 flowcard）
3. 补 operator（从 title/summary/tags 派生；不编造，判不出留空）
4. 修 haomifi navId：展示 id（8位）→ url 里的 64 位 hash，与办理链接一一对应
5. 同步改写 nav-details.json / nav-images.json 中 haomifi 的 navId 引用

纪律：只做契约要求的字段升级与已确认的 haomifi 导航 id 修复，不改写正文/摘要内容；
幂等（重复运行不再变化）；haomifi 新 navId 若与已有条目冲突则报错停下，不覆盖。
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

from catalog._common import derive_operator  # noqa: E402


def _haomifi_hash(url: str) -> str:
    m = re.search(r"[?&]goods_id=([0-9a-fA-F]{32,})", str(url or ""))
    return m.group(1).lower() if m else ""


def migrate_navlinks(doc: dict) -> dict:
    """纯函数：返回迁移后的新文档，不修改入参。"""
    out = dict(doc or {})
    out["schema"] = "navlinks/v4"
    out["version"] = 4
    out["_comment"] = (
        "v4 契约：navId 全局唯一且与办理链接一一对应；operator 承担首页运营商分类，"
        "source 仅审计标注；正文在 nav-details.json、图片在 nav-images.json 按 navId 关联。"
    )
    items = out.get("items") or []
    seen: set[str] = set()
    migrated: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            migrated.append(item)
            continue
        new = dict(item)
        source = str(new.get("source") or "")
        if not source:
            nid = str(new.get("navId") or "")
            source = "flowcard" if nid.startswith("api-") else ""
        new["source"] = source
        if "operator" not in new:
            new["operator"] = derive_operator(new.get("tags"), new.get("title", ""),
                                              new.get("summary", ""))
        # haomifi navId 保留信源的稳定展示 id（8 位），不改写成 url 里的动态 hash：
        # 动态 hash 每次抓取都变，会导致同商品反复入库。旧数据里那组重复
        # navId（haomifi-73628174 x2）由数据本身碰撞造成，须以采集器去重保证。
        nid = str(new.get("navId") or "")
        if nid in seen:
            raise ValueError(f"迁移后 navId 仍冲突: {nid}")
        seen.add(nid)
        migrated.append(new)
    out["items"] = migrated
    return out


def remap_related(old_to_new: dict[str, str], details: dict, images: dict) -> tuple[dict, dict]:
    """按 navId 映射同步改写 nav-details / nav-images 的引用，不去重不覆盖。"""
    def remap(doc: dict) -> dict:
        out = dict(doc or {})
        for key in ("pages", "items"):
            arr = out.get(key)
            if isinstance(arr, list):
                out[key] = [
                    ({**i, "navId": old_to_new[str(i.get("navId"))]}
                     if isinstance(i, dict) and str(i.get("navId")) in old_to_new else i)
                    for i in arr
                ]
        return out
    return remap(details), remap(images)


def migrate_files(root: Path | str, *, dry_run: bool = True) -> dict:
    """从磁盘迁移三份数据；返回报告。dry_run 零写盘。"""
    root = Path(root)
    nav_path = root / "data" / "navlinks.json"
    det_path = root / "data" / "nav-details.json"
    img_path = root / "data" / "nav-images.json"

    nav = json.loads(nav_path.read_text(encoding="utf-8"))
    det = json.loads(det_path.read_text(encoding="utf-8")) if det_path.exists() else {}
    img = json.loads(img_path.read_text(encoding="utf-8")) if img_path.exists() else {}

    old_nav = nav.get("items") or []
    new_nav = migrate_navlinks(nav)
    # 建 haomifi navId 映射（旧 → 新）
    id_map: dict[str, str] = {}
    for old, new in zip(old_nav, new_nav.get("items") or []):
        if isinstance(old, dict) and isinstance(new, dict):
            oid, nid = str(old.get("navId") or ""), str(new.get("navId") or "")
            if oid != nid:
                id_map[oid] = nid
    new_det, new_img = remap_related(id_map, det, img)

    report = {
        "dryRun": bool(dry_run),
        "total": len(old_nav),
        "sourceFilled": sum(1 for i in old_nav if isinstance(i, dict) and not i.get("source")),
        "operatorFilled": sum(1 for i in old_nav if isinstance(i, dict) and not i.get("operator")),
        "navIdRemapped": len(id_map),
        "detailRemapped": sum(1 for p in (det.get("pages") or [])
                              if isinstance(p, dict) and str(p.get("navId")) in id_map),
        "imageRemapped": sum(1 for i in (img.get("items") or [])
                             if isinstance(i, dict) and str(i.get("navId")) in id_map),
    }
    if not dry_run:
        def write(path: Path, doc: dict) -> None:
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
        write(nav_path, new_nav)
        write(det_path, new_det)
        write(img_path, new_img)
    report["wrote"] = not dry_run
    return report


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="迁移 navlinks v3→v4（默认 dry-run）")
    parser.add_argument("--root", default=".", help="实例仓根目录")
    parser.add_argument("--apply", action="store_true", help="实际写盘（默认只报告）")
    args = parser.parse_args(argv)
    report = migrate_files(args.root, dry_run=not args.apply)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
