"""articles.writer —— 文章草稿构造与字段收敛（N6）。

创作输入：内容树上下文 + nav 详情页事实层 + prompt 风格；调研由 prompt 声明——
模型若自身具备检索能力可自行补充背景/结构参考，不具备则直接基于给定材料创作并跳过，
不得声称调研、不得编造来源。模型只负责结构与表达；
id / nodeId / 署名 / URL / 推广字段一律脚本注入，回复只保留白名单字段。
数字只能来自 nav 详情页事实层，自行调研不产数字。空正文判失败，不写兜底模板。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from tree.store import load_json

FORBIDDEN_FIELDS = ("id", "nodeId", "author", "byline", "origin", "url", "href", "promoUrl")
ALLOWED_CLAIM = ("text", "navIds")

DEFAULT_ARTICLE_CONFIG = {
    "schema": "article-prompts/v1",
    "promptVersion": "article-v6",
    "paragraphs": 4,
    "navDigestChars": 4000,
    "maxIntroChars": 2000,
    "style": "平实、具体、先核对后判断；不用营销话术，不写空泛结论。",
    "system": (
        "你是资料整理助手。只输出 JSON：{\"titleCandidates\":[\"...\"],"
        "\"intro\":[{\"title\":\"小标题\",\"text\":\"正文段落\"}],"
        "\"cardDesc\":\"≤60字\",\"claims\":[{\"text\":\"含数字的表述\","
        "\"navIds\":[\"nav-1\"]}]}。\n"
        "写作骨架：具体读者处境 → 核心问题拆解 → 一个反例 → 明确判断。禁止并列清单。\n"
        "调研由你自己判断：若具备联网/检索能力，可自行补充背景与结构参考；"
        "若不具备该能力，直接基于给定材料创作并跳过调研，不得声称已调研、不得编造来源或引用。\n"
        "任何自行调研只作行文背景与表达参考，不进事实层；"
        "数字只能来自「nav 详情页事实层」，自行调研不得产出新数字或承诺，拿不准就不写数字。\n"
        "不得输出 id/nodeId/author/byline/origin/url/href/promoUrl，不得描述资料本身。"
    ),
    "user": (
        "内容树上下文：{treeContext}\n命题卡：{brief}\n"
        "nav 详情页事实层：{navDigest}\n"
        "节点标题：{title}。卡片描述：{cardDesc}。可用溯源 navId：{navIds}。\n"
        "写作风格：{style}\n上一稿审核意见：{reviewNotes}\n"
        "请按系统骨架输出 4 段 JSON；正文中的数字必须来自 nav 详情页事实层并在 claims 中挂 navId。"
    ),
}


def load_article_config(root: Any) -> dict:
    cfg = dict(DEFAULT_ARTICLE_CONFIG)
    loaded = load_json(Path(root) / "config" / "article-prompts.json", {})
    if isinstance(loaded, dict):
        cfg.update(loaded)
    return cfg


def build_article_prompt(ctx: dict, cfg: dict, review_notes: str = "") -> list[dict]:
    cfg = cfg or DEFAULT_ARTICLE_CONFIG
    values = {
        "treeContext": str(ctx.get("treeContext") or "无"),
        "brief": json.dumps(ctx.get("brief") or {}, ensure_ascii=False),
        "navDigest": str(ctx.get("navDigest") or "无"),
        "title": str(ctx.get("title") or ""),
        "cardDesc": str(ctx.get("cardDesc") or "无"),
        "navIds": json.dumps(ctx.get("navIds") or [], ensure_ascii=False),
        "style": str(cfg.get("style") or DEFAULT_ARTICLE_CONFIG["style"]),
        "reviewNotes": str(review_notes or "无"),
    }

    def fill(text: str) -> str:
        return re.sub(
            r"\{(treeContext|brief|navDigest|title|cardDesc|navIds|style|reviewNotes)\}",
            lambda m: values.get(m.group(1), m.group(0)), str(text),
        )

    return [
        {"role": "system", "content": fill(cfg.get("system") or DEFAULT_ARTICLE_CONFIG["system"])},
        {"role": "user", "content": fill(cfg.get("user") or DEFAULT_ARTICLE_CONFIG["user"])},
    ]


def normalize_bundle(data: Any, base: dict, cfg: dict | None = None) -> dict:
    """严格白名单收敛；缺 intro/body 时不伪造正文。"""
    cfg = cfg or DEFAULT_ARTICLE_CONFIG
    bundle = dict(base)
    bundle.setdefault("schema", "bundle/v1")
    bundle.setdefault("kind", "article")
    bundle.setdefault("claims", [])
    bundle.setdefault("links", [])
    bundle.setdefault("byline", "")
    bundle.setdefault("titleCandidates", [])
    if not isinstance(data, dict):
        return bundle

    max_paragraphs = int(cfg.get("paragraphs") or 4)
    max_chars = int(cfg.get("maxIntroChars") or 2000)
    intro = []
    for item in (data.get("intro") or []):
        if not isinstance(item, dict) or not str(item.get("text") or "").strip():
            continue
        intro.append({
            "title": str(item.get("title") or "").strip()[:20],
            "text": str(item.get("text") or "").strip()[:500],
        })
        if len(intro) >= max_paragraphs:
            break
    body = "\n\n".join(p["text"] for p in intro)[:max_chars]

    legal_ids = {str(x) for x in (base.get("navIds") or [])}
    claims = []
    for claim in (data.get("claims") or []):
        if not isinstance(claim, dict) or not str(claim.get("text") or "").strip():
            continue
        nav_ids = [str(x) for x in (claim.get("navIds") or []) if str(x) in legal_ids]
        if not nav_ids:
            continue
        claims.append({"text": str(claim["text"]).strip()[:200], "navIds": nav_ids})

    candidates = [str(x).strip()[:40] for x in (data.get("titleCandidates") or [])
                  if str(x).strip()][:5]
    bundle.update({
        "intro": intro, "body": body, "claims": claims,
        "cardDesc": str(data.get("cardDesc") or base.get("cardDesc") or "")[:60],
        "titleCandidates": candidates,
    })
    if candidates and not str(base.get("title") or ""):
        bundle["title"] = candidates[0]
    return bundle


def compose_bundle(ctx: dict, cfg: dict | None = None, *, model_config: dict,
                   provider: str | None = None, root: Any = None, env: Any = None,
                   fetch_fn=None, dry_run: bool = False, on_result=None,
                   review_notes: str = "") -> tuple[dict | None, dict, bool]:
    """返回 (bundle, meta, ok)。模型失败或空正文返回 ok=False，调用方必须跳过。"""
    from models.keypad import generate  # 延迟导入，避免包初始化环

    cfg = cfg or DEFAULT_ARTICLE_CONFIG
    messages = build_article_prompt(ctx, cfg, review_notes)
    result = generate(
        messages, model_config, forced_provider=provider, root=root, env=env,
        fetch_fn=fetch_fn, dry_run=dry_run,
    )
    meta = dict(result.get("meta") or {})
    meta["provider"] = meta.get("provider") or provider or "mock"
    if on_result is not None:
        on_result({
            "ok": bool(result.get("ok")), "error": str(result.get("error") or ""),
            "provider": meta.get("provider"), "model": meta.get("model") or "",
            "usedKeyFingerprint": meta.get("usedKeyFingerprint"),
            "attemptCount": int(meta.get("attemptCount") or 0),
        })
    if not result.get("ok"):
        meta.update({"degraded": True, "reason": str(result.get("error") or "model_unavailable")})
        return None, meta, False

    base = {
        "id": ctx.get("id") or "", "kind": "article",
        "title": str(ctx.get("title") or ""), "cardDesc": str(ctx.get("cardDesc") or ""),
        "navIds": list(ctx.get("navIds") or []),
        "links": list(ctx.get("links") or []), "byline": "",
    }
    bundle = normalize_bundle(result.get("data"), base, cfg)
    meta.update({
        "degraded": False, "promptVersion": str(cfg.get("promptVersion") or ""),
        "paragraphCount": len(bundle.get("intro") or []),
    })
    bundle["_meta"] = meta
    if not str(bundle.get("body") or "").strip():
        meta.update({"degraded": True, "reason": "empty-body"})
        return None, meta, False
    return bundle, meta, True


__all__ = ["FORBIDDEN_FIELDS", "ALLOWED_CLAIM", "DEFAULT_ARTICLE_CONFIG",
           "load_article_config", "build_article_prompt", "normalize_bundle", "compose_bundle"]
