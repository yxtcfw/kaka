"""官方商品详情转录（Python 移植自旧仓 product-detail.js，按新定调改造）。

新定调：不存在信源集合、分级、approved 闸；事实层唯一入口是
data/nav-details.json 的 pages[].body。本脚本只做客观字段转录——
不调用模型、不编造数字、不截断正文、营销话术不入库。

注意实测坑：详情 API 返回 code=0 但 message 可能为「操作失败」，
按 code 判断成功与否，data.pack/pud 完整即可转录。
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

SCRIPTS = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree.store import load_json, atomic_write_json  # noqa: E402

# 客观字段 → 正文标签（与旧仓 buildDetailText 一致，顺序即正文顺序）
_SECTIONS = [
    ("套餐名称", ("pack", "name")),
    ("套餐资费", ("pack", "packageDetail")),
    ("优惠说明", ("pack", "offerDetail")),
    ("配送方式", ("pack", "expressMeth")),
    ("激活方式", ("pack", "actMeth")),
    ("首充要求", ("pack", "rechargeLink")),
    ("年龄要求", ("pack", "ages")),
    ("合约期限", ("pack", "contractPeriod")),
    ("禁发地区", ("pack", "noCitys")),
    ("适用范围", ("pack", "range")),
    ("活动流量", ("pack", "actFlow")),
    ("销户方式", ("pack", "offMeth")),
    ("网络制式", ("pack", "fgSup")),
    ("产品名称", ("pud", "productName")),
    ("资费套餐", ("pud", "taocan")),
    ("通用流量", ("pud", "tyLiuliang")),
    ("定向流量", ("pud", "dxLiuliang")),
    ("通话时长", ("pud", "tonghua")),
]


def parse_promo_params(raw: str) -> tuple[str, str]:
    """从 promoUrl 解析 tk（推广位）/ pro（商品 id）。"""
    try:
        parts = urllib.parse.urlsplit(str(raw or ""))
        query = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
        return query.get("tk", ""), query.get("pro", "")
    except ValueError:
        return "", ""


def html_to_text(html: Any) -> str:
    """HTML 纯文本化：保留全部文字，只做标签剥离与实体还原、空行压缩。"""
    import re

    text = str(html if html is not None else "")
    text = re.sub(r"<br\s*/?\s*>", "\n", text, flags=re.I)
    text = re.sub(r"</(p|div|li|h[1-6]|tr)>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]*>", "", text)
    for entity, char in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
                         ("&quot;", '"')):
        text = text.replace(entity, char)
    text = re.sub(r"&#39;|&apos;", "'", text)
    text = re.sub(r"&#(\d+);", lambda m: chr(int(m.group(1))), text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def build_detail_text(payload: dict) -> str:
    """把官方详情响应转成带字段标签的完整正文（不截断）。"""
    data = payload.get("data") or {}
    pack = data.get("pack") or {}
    pud = data.get("pud") or {}
    unit = str(data.get("priceUnit") or "")
    price = pud.get("nowPrice")
    if price not in (None, ""):
        price_text = f"{price}元/月" if unit == "月" else f"{price}{unit}"
    else:
        price_text = ""
    lines: list[str] = []
    for label, (group, key) in _SECTIONS:
        raw = (pack if group == "pack" else pud).get(key)
        value = html_to_text(raw)
        if value:
            lines.append(f"{label}：{value}")
    if price_text:
        lines.append(f"月租费用：{price_text}")
    return "\n".join(lines)


def objective_intro(title: str, source_body: str) -> list[dict]:
    """无模型时的确定性结构化介绍：只拼接官方详情已有字段，不新增数值。"""
    text = str(source_body or "")

    def pick(label: str) -> str:
        import re
        match = re.search(rf"^{re.escape(label)}：(.+)$", text, re.M)
        return match.group(1).strip()[:60] if match else ""

    price = pick("月租费用")
    flow = pick("通用流量")
    talk = pick("通话时长")
    delivery = pick("配送方式")
    activation = pick("激活方式")
    age = pick("年龄要求")
    contract = pick("合约期限")
    area = pick("禁发地区")
    segments: list[dict] = []
    basics = [price, f"{flow}通用流量" if flow else "",
              f"{talk}通话" if talk and not talk.startswith("0") else ""]
    basics = [x for x in basics if x]
    if basics:
        segments.append({"title": "套餐包含什么", "text": f"{title}：{'，'.join(basics)}。"})
    handling = [f"{delivery}配送" if delivery else "", activation]
    handling = [x for x in handling if x]
    if handling:
        segments.append({"title": "怎么办理", "text": f"办理方式：{'，'.join(handling)}。"})
    conditions = [f"年龄{age}" if age else "", f"合约{contract}" if contract else ""]
    conditions = [x for x in conditions if x]
    if conditions:
        segments.append({"title": "谁能办理", "text": f"办理条件：{'，'.join(conditions)}。"})
    # 禁发地区是「不可办理」范围，必须与「谁能办理」分开，避免语义反转。
    if area:
        segments.append({"title": "禁发地区", "text": f"以下地区不办理：{area}。"})
    if not segments:
        return []
    segments.append({"title": "", "text": "信息转录自官方详情，具体资费以官方实时页面为准。"})
    return segments


def make_network_post() -> Callable:
    """真实 POST 工厂：仅在显式 network=True 时由 CLI 构造。"""

    def post_fn(url: str, body: dict, timeout_ms: int = 15000) -> dict:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url, data=payload,
            headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json;charset=UTF-8"},
        )
        with urllib.request.urlopen(req, timeout=max(1, timeout_ms / 1000)) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    return post_fn


def run_sync(root: Path | str, *, post_fn: Callable | None = None,
             network: bool = False, dry_run: bool = True,
             limit: int = 0) -> dict:
    """转录商品详情 → nav-details.json；默认 dry-run 零写盘。"""
    root = Path(root)
    cfg = load_json(root / "config" / "api-nav.json", {}) or {}
    endpoint = str(cfg.get("detailEndpoint") or "")
    timeout = int((cfg.get("page") or {}).get("timeoutMs") or 15000)
    rate_ms = int(cfg.get("detailRateMs") or 0)
    if post_fn is None and not network:
        return {"stage": "sync-product-details", "skipped": True,
                "reason": "未注入 post_fn 且 network 未启用"}
    post = post_fn or make_network_post()

    nav_doc = load_json(root / "data" / "navlinks.json", {}) or {}
    # v3：productId 从 url 的 pro 参数恢复，promoUrl 已并入 url。
    targets = []
    for n in (nav_doc.get("items") or []):
        _, pro = parse_promo_params(str(n.get("url") or ""))
        if pro:
            targets.append({**n, "productId": pro})
    if limit > 0:
        targets = targets[:limit]

    details_path = root / "data" / "nav-details.json"
    details_doc = load_json(details_path, {}) or {}
    pages = list(details_doc.get("pages") or [])
    by_nav = {str(p.get("navId") or ""): p for p in pages if isinstance(p, dict)}

    created = updated = unchanged = failed = linked = 0
    failures: list[dict] = []
    for nav in targets:
        nav_id = str(nav.get("navId") or "")
        tk, pro = parse_promo_params(str(nav.get("url") or ""))
        if not tk or not pro:
            failed += 1
            failures.append({"navId": nav_id, "reason": "推广链接缺 tk/pro 参数"})
            continue
        try:
            response = post(endpoint, {"userid": tk, "pudiD": pro}, timeout) or {}
        except Exception as exc:
            failed += 1
            failures.append({"navId": nav_id, "reason": f"请求失败：{type(exc).__name__}"})
            continue
        # 按 code 判断，忽略误导性 message
        if int(response.get("code") or 0) != 0 or not (response.get("data") or {}).get("pack"):
            failed += 1
            failures.append({"navId": nav_id, "reason": "接口未返回详情"})
            continue
        body = build_detail_text(response)
        if len(body) < 20:
            failed += 1
            failures.append({"navId": nav_id, "reason": "详情正文过短"})
            continue
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        title = str(nav.get("title") or "")
        intro = objective_intro(title, body)
        existing = by_nav.get(nav_id)
        record = {
            "navId": nav_id,
            "title": title,
            "body": body,
            "intro": intro,
            "bodyHash": digest,
            "productId": nav.get("productId"),
            "source": "official-api-transcript",
        }
        if existing and existing.get("bodyHash") == digest:
            unchanged += 1
        elif existing:
            by_nav[nav_id] = record
            updated += 1
        else:
            by_nav[nav_id] = record
            created += 1
        if rate_ms > 0:
            time.sleep(rate_ms / 1000)

    pages = list(by_nav.values())
    report = {
        "stage": "sync-product-details",
        "endpoint": endpoint,
        "total": len(targets),
        "created": created, "updated": updated, "unchanged": unchanged,
        "failed": failed, "linked": linked,
        "dryRun": dry_run, "failures": failures[:20],
    }
    if not dry_run and (created or updated):
        next_doc = dict(details_doc)
        next_doc["pages"] = pages
        next_doc["schema"] = details_doc.get("schema") or "nav-details/v1"
        atomic_write_json(details_path, next_doc)
        report["wrote"] = True
        report["pages"] = len(pages)
    else:
        report["wrote"] = False
    return report


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="商品详情 → nav 详情页事实层（默认 dry-run 零写盘）")
    parser.add_argument("--root", default=str(REPO_ROOT), help="实例仓根目录")
    parser.add_argument("--apply", action="store_true", help="实际写盘（默认只报告）")
    parser.add_argument("--network", action="store_true", help="启用真实请求（默认零网络）")
    parser.add_argument("--limit", type=int, default=0, help="最多处理多少条（0=全部）")
    args = parser.parse_args(argv)

    report = run_sync(args.root, network=args.network, dry_run=not args.apply, limit=args.limit)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
