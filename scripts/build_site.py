#!/usr/bin/env python3
"""Hugo 构建入口（N2）：Python 从 data/*.json 生成临时内容页，Hugo 只读渲染。

纪律：
- Hugo 不生成、不回写 data；数据缺失时跳过，不伪造页面。
- 生成页只写 `content/generated/`（gitignore），构建结束保留供检查，不触碰人工内容。
- 未安装 Hugo 或 hugo.toml 缺失时返回 skipped；Hugo 退出码非 0 时 ok=false，不假装成功。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree.store import load_json  # noqa: E402

STAGE = "build-site"
GENERATED_REL = "content/generated"


def _yaml_string(value: Any) -> str:
    """用 JSON 做 YAML 标量/流集合，避免中文/引号破坏 front matter。"""
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return json.dumps(str(value or ""), ensure_ascii=False)


def _front_matter(params: dict) -> str:
    lines = ["---"]
    for key, value in params.items():
        lines.append(f"{key}: {_yaml_string(value)}")
    lines.append("---")
    return "\n".join(lines)


def _article_nav_links(root: Path, article: dict) -> list[dict]:
    """文章关联的 nav 只指向有详情页的 /nav/<navId>/，外部出站留在 nav 详情页。"""
    navlinks = ((load_json(root / "data" / "navlinks.json", {}) or {}).get("items") or [])
    details = ((load_json(root / "data" / "nav-details.json", {}) or {}).get("pages") or [])
    by_id: dict[str, dict] = {}
    for nav in navlinks:
        if isinstance(nav, dict) and nav.get("navId"):
            by_id[str(nav["navId"])] = nav
    with_detail: dict[str, str] = {}
    for page in details:
        if not isinstance(page, dict) or not page.get("navId"):
            continue
        if not str(page.get("body") or "").strip():
            continue
        nav_id = str(page["navId"])
        with_detail[nav_id] = str(page.get("title") or "")

    links: list[dict] = []
    seen: set[str] = set()
    for raw in (article.get("navIds") or []):
        nav_id = str(raw or "")
        if not nav_id or nav_id in seen or nav_id not in with_detail:
            continue
        seen.add(nav_id)
        nav = by_id.get(nav_id) or {}
        links.append({
            "id": nav_id,
            "title": str(nav.get("cardDesc") or nav.get("title") or with_detail[nav_id] or nav_id),
            "url": f"/nav/{nav_id}/",
        })
    return links


def _write_generated(root: Path, report: dict) -> None:
    target = root / GENERATED_REL
    if target.exists():
        shutil.rmtree(target)
    (target / "articles").mkdir(parents=True, exist_ok=True)

    articles = ((load_json(root / "data" / "articles.json", {}) or {}).get("articles") or [])
    for article in articles:
        if not isinstance(article, dict) or not article.get("id"):
            continue
        article_id = str(article["id"])
        params = {
            "title": str(article.get("title") or article_id),
            "layout": "single",
            "url": f"/articles/{article_id}/",
            "nodeId": str(article.get("nodeId") or ""),
            "cardDesc": str(article.get("cardDesc") or ""),
            "navLinks": _article_nav_links(root, article),
            "origin": str(article.get("origin") or ""),
        }
        page = target / "articles" / f"{article_id}.md"
        page.write_text(_front_matter(params) + "\n" + str(article.get("body") or "") + "\n",
                        encoding="utf-8")
    report["generatedArticles"] = len([a for a in articles if isinstance(a, dict) and a.get("id")])

    # 分类页：Hugo 只读 tree.nodes 渲染 list.html；无节点时不建空页。
    tree_doc = load_json(root / "data" / "tree.json", {}) or {}
    nodes = [n for n in (tree_doc.get("nodes") or [])
             if isinstance(n, dict) and n.get("id")]
    if nodes:
        cat_dir = target / "categories"
        cat_dir.mkdir(parents=True, exist_ok=True)
        (cat_dir / "_index.md").write_text(
            _front_matter({"title": "分类", "layout": "list", "url": "/categories/"}) + "\n",
            encoding="utf-8",
        )
        report["generatedCategories"] = True
    else:
        report["generatedCategories"] = False

    _write_nav_pages(root, target, report)

    status = load_json(root / "data" / "status.json", None)
    if isinstance(status, dict):
        status_dir = target / "status"
        status_dir.mkdir(parents=True, exist_ok=True)
        (status_dir / "_index.md").write_text(
            _front_matter({"title": "运行状态", "layout": "status", "url": "/status/"}) + "\n",
            encoding="utf-8",
        )
        report["generatedStatus"] = True
    else:
        report["generatedStatus"] = False


def _write_nav_pages(root: Path, target: Path, report: dict) -> None:
    """按正文分流生成 nav 详情页：有正文才建页，无正文列表直跳、不建空壳页。

    事实正文只取 data/nav-details.json 的 pages[].body（官方转录），不调模型、不截断、
    不二次加工；intro 结构化段落在 Python 侧渲染为正文顶部段落，避免数组进 front matter。
    出站链接取 navlinks 的 promoUrl/url，rel 由脚本固定注入。
    """
    navlinks = ((load_json(root / "data" / "navlinks.json", {}) or {}).get("items") or [])
    details = ((load_json(root / "data" / "nav-details.json", {}) or {}).get("pages") or [])
    by_nav: dict[str, dict] = {}
    for page in details:
        if not isinstance(page, dict) or not page.get("navId"):
            continue
        if not str(page.get("body") or "").strip():
            continue
        by_nav[str(page["navId"])] = page

    nav_dir = target / "nav"
    created = 0
    skipped: list[str] = []
    for nav in navlinks:
        if not isinstance(nav, dict) or not nav.get("navId"):
            continue
        nav_id = str(nav["navId"])
        page = by_nav.get(nav_id)
        if page is None:
            skipped.append(nav_id)
            continue
        # intro 结构化段落 → 正文顶部（避免把数组塞进 front matter）
        intro_md: list[str] = []
        for seg in (page.get("intro") or []):
            if not isinstance(seg, dict):
                continue
            seg_title = str(seg.get("title") or "").strip()
            seg_text = str(seg.get("text") or "").strip()
            if seg_title and seg_text:
                intro_md.append(f"### {seg_title}\n\n{seg_text}")
        body = str(page.get("body") or "").strip()
        content = "\n\n".join(intro_md + ([body] if body else [])) + "\n"

        outbound = str(nav.get("promoUrl") or nav.get("url") or "")
        params = {
            "title": str(nav.get("title") or nav_id),
            "layout": "nav",
            "url": f"/nav/{nav_id}/",
            "navId": nav_id,
            "outbound": outbound,
            "rel": str(nav.get("rel") or "sponsored nofollow noopener"),
            "cardDesc": str(nav.get("cardDesc") or ""),
            "category": str(nav.get("category") or ""),
        }
        nav_dir.mkdir(parents=True, exist_ok=True)
        (nav_dir / f"{nav_id}.md").write_text(
            _front_matter(params) + "\n" + content, encoding="utf-8")
        created += 1
    report["generatedNavPages"] = created
    report["navPagesSkipped"] = skipped


def _tail(text: str, limit: int = 600) -> str:
    return str(text or "")[-limit:]


def run_build(
    root: Any,
    *,
    runner: Callable | None = None,
    hugo_bin: str | None = None,
    dry_run: bool = False,
    out_dir: str = "public",
) -> dict:
    """返回统一报告。runner 注入用于单测，签名 runner(cmd, cwd) -> proc。"""
    base = Path(root).resolve()
    report: dict[str, Any] = {
        "stage": STAGE, "ok": False, "skipped": False, "dryRun": dry_run,
        "reason": "", "generatedArticles": 0, "generatedNavPages": 0,
        "navPagesSkipped": [], "generatedStatus": False, "generatedCategories": False,
    }
    if not (base / "hugo.toml").is_file():
        report.update({"skipped": True, "reason": "缺 hugo.toml"})
        return report
    if not (base / "data" / "tree.json").is_file():
        report.update({"skipped": True, "reason": "缺 data/tree.json"})
        return report

    hugo = hugo_bin or shutil.which("hugo")
    if not hugo and runner is None:
        report.update({"skipped": True, "reason": "未安装 hugo"})
        return report

    destination = base / out_dir
    command = [hugo or "hugo", "--minify", "--destination", str(destination)]
    report["command"] = command
    if dry_run:
        report.update({"dryRun": True, "skipped": False, "ok": True,
                       "reason": "dry-run：未生成内容页、未执行 Hugo"})
        return report

    _write_generated(base, report)
    if runner is None:
        try:
            proc = subprocess.run(command, cwd=str(base), capture_output=True, text=True)
        except OSError as exc:
            report.update({"ok": False, "exitCode": -1,
                           "stderrTail": _tail(f"{type(exc).__name__}: {exc}"),
                           "reason": "Hugo 执行失败"})
            return report
        stdout, stderr, code = proc.stdout, proc.stderr, proc.returncode
    else:
        proc = runner(command, str(base))
        if isinstance(proc, tuple):
            code, stdout, stderr = proc
        else:
            code, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
    report.update({
        "ok": int(code or 0) == 0, "exitCode": int(code or 0),
        "stdoutTail": _tail(stdout), "stderrTail": _tail(stderr),
        "outputDir": out_dir,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
    })
    if not report["ok"]:
        report["reason"] = "Hugo 构建失败"
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Hugo 构建入口（Hugo 只读 data，不回写）")
    parser.add_argument("--root", default=str(SCRIPTS.parent), help="实例仓根目录")
    parser.add_argument("--dry-run", action="store_true", help="只输出计划，不生成内容页、不执行 Hugo")
    parser.add_argument("--out", default="public", help="输出目录（相对 root）")
    parser.add_argument("--hugo-bin", default=None, help="显式指定 hugo 可执行文件")
    args = parser.parse_args(argv)
    print(json.dumps(run_build(args.root, dry_run=args.dry_run,
                               out_dir=args.out, hugo_bin=args.hugo_bin),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
