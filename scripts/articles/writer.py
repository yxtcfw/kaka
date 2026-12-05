"""articles.writer —— 自由创作文章草稿构造与字段收敛（N6）。

创作输入：内容树上下文 + 命题卡软背景 + nav 详情页原文 + prompt 风格。
不强制段落数、判断句、数字白名单或引用格式；模型只输出 title/body/cardDesc 三个字段。
id / questionId / 署名 / URL / 推广字段一律脚本注入，回复只保留白名单字段。
空正文判失败，不写兜底模板。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from tree.store import load_json

FORBIDDEN_FIELDS = ("id", "questionId", "author", "byline", "origin", "url", "href", "promoUrl")
ALLOWED_CLAIM = ("text", "navIds")

DEFAULT_ARTICLE_CONFIG = {
    "schema": "article-prompts/v1",
    "promptVersion": "article-v10",
    "paragraphs": 0,
    "navDigestChars": 4000,
    "maxIntroChars": 4000,
    "fewshot": "",
    "style": "平实、具体、先核对后判断；不用营销话术，不写空泛结论。",
    # 骨架默认 prompt 保持主题中性；领域风格由实例仓 config/article-prompts.json 覆盖。
    "system": (
        "你是该站点主题领域的写作者。只依据给定的内容树上下文、nav 详情页原文与人工稿参考答案创作一篇文章，"
        "不要编造材料里没有的事实、数字或来源。人工稿只作参考答案，其中的数字必须有原文出处。用平实具体的中文，像给读者讲清楚一件事。\n"
        "用 2–4 个描述性小标题把正文分成若干节，小标题用 Markdown 二级标题（## 开头），"
        "标题要概括本节实际内容，不要用口号式或模板式小标题。\n"
        "不要模板句、口号式结论、三段式总结或空泛判断。自己决定文章结构和详略。\n"
        "只输出一个 JSON 对象，字段：title / body / cardDesc。\n"
        "不要输出 id / questionId / author / byline / origin / url / href / promoUrl（由脚本注入）。"
    ),
    "user": (
        "内容树上下文：\n<<<TREE\n{treeContext}\n>>>\n"
        "命题卡（树给的问题，仅作参考）：\n<<<BRIEF\n{brief}\n>>>\n"
        "结构化事实摘要：\n<<<FACTS\n{facts}\n>>>\n"
        "nav 详情页原文：\n<<<NAV\n{navDigest}\n>>>\n"
        "人工稿参考答案（可引用其中事实，需能溯源）：\n<<<MANUAL\n{manualDigest}\n>>>\n"
        "节点标题：{title}\n写作风格：{style}\n"
        "请根据以上材料自由创作，输出 JSON。"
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
        "manualDigest": str(ctx.get("manualDigest") or "无"),
        "manualRefIds": "、".join(str(x) for x in (ctx.get("manualRefIds") or [])) or "无",
        "facts": str(ctx.get("facts") or "无"),
        "allowedNumbers": "、".join(str(x) for x in (ctx.get("allowedNumbers") or [])) or "无",
        "factIds": "、".join(str(x) for x in (ctx.get("allowedFactIds") or [])) or "无",
        "bannedWords": "、".join(str(x) for x in (ctx.get("bannedWords") or [])) or "无",
        "fewshot": str(cfg.get("fewshot") or DEFAULT_ARTICLE_CONFIG["fewshot"]),
        "title": str(ctx.get("title") or ""),
        "cardDesc": str(ctx.get("cardDesc") or "无"),
        "navIds": json.dumps(ctx.get("navIds") or [], ensure_ascii=False),
        "style": str(cfg.get("style") or DEFAULT_ARTICLE_CONFIG["style"]),
        "reviewNotes": str(review_notes or "无"),
        "reviewType": str(ctx.get("reviewType") or "无"),
        "reviewStructure": str(ctx.get("reviewStructure") or "无"),
        # 证据口径：nav-backed=有正文事实层；general=无正文通道，禁数字/具体承诺。
        "evidencePolicy": str(ctx.get("evidencePolicy") or
                              "只依据给定材料创作，不得编造材料里没有的数字、日期、来源或具体承诺。"),
    }

    def fill(text: str) -> str:
        return re.sub(
            r"\{(treeContext|brief|facts|navDigest|manualDigest|manualRefIds|allowedNumbers|"
            r"factIds|bannedWords|fewshot|title|cardDesc|navIds|style|reviewNotes|"
            r"reviewType|reviewStructure|evidencePolicy)\}",
            lambda m: values.get(m.group(1), m.group(0)), str(text),
        )

    return [
        {"role": "system", "content": fill(cfg.get("system") or DEFAULT_ARTICLE_CONFIG["system"])},
        {"role": "user", "content": fill(cfg.get("user") or DEFAULT_ARTICLE_CONFIG["user"])},
    ]


def build_article_schema(ctx: dict, cfg: dict | None = None) -> dict:
    """一次成型的 strict JSON Schema：只约束输出字段，不约束文章结构。

    段落数、判断句、数字引用等由模型按材料自行决定，schema 一律不强制。
    """
    return {
        "type": "object", "additionalProperties": False,
        "properties": {
            "title": {"type": "string", "description": "文章标题"},
            "body": {"type": "string", "description": "正文全文"},
            "cardDesc": {"type": "string", "description": "不超过60字的卡片描述"},
        },
        "required": ["title", "body", "cardDesc"],
    }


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

    max_chars = int(cfg.get("maxIntroChars") or 4000)
    # article-v8：模型直接输出 body 字符串；旧格式 intro / p1..p4 仍兼容。
    body = str(data.get("body") or "").strip()
    intro = []
    if not body:
        intro_source = data.get("intro")
        if all(isinstance(data.get(key), dict) for key in ("p1", "p2", "p3", "p4")):
            intro_source = [data[key] for key in ("p1", "p2", "p3", "p4")]
        for item in (intro_source or []):
            if not isinstance(item, dict) or not str(item.get("text") or "").strip():
                continue
            intro.append({
                "title": str(item.get("title") or "").strip()[:20],
                "text": str(item.get("text") or "").strip()[:500],
            })
        body = "\n\n".join(p["text"] for p in intro)
    body = body[:max_chars]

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
    evidence = []
    for item in (data.get("evidence") or []):
        if isinstance(item, dict) and str(item.get("factId") or "").strip():
            evidence.append({"factId": str(item["factId"]).strip(),
                             "quote": str(item.get("quote") or "").strip()[:240]})
    bundle.update({
        "intro": intro, "body": body, "claims": claims, "evidence": evidence,
        "cardDesc": str(data.get("cardDesc") or base.get("cardDesc") or "")[:60],
        "titleCandidates": candidates,
    })
    # 自由创作：模型起的标题优先于节点占位标题；模型没给标题时才回退 base / candidates。
    model_title = str(data.get("title") or "").strip()
    if model_title:
        bundle["title"] = model_title[:60]
    elif candidates:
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
        messages, model_config, schema=build_article_schema(ctx, cfg),
        forced_provider=provider, root=root, env=env,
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
        "paragraphCount": len([p for p in re.split(r"\n\s*\n", str(bundle.get("body") or ""))
                               if p.strip()]),
    })
    bundle["_meta"] = meta
    if not str(bundle.get("body") or "").strip():
        meta.update({"degraded": True, "reason": "empty-body"})
        return None, meta, False
    return bundle, meta, True


__all__ = ["FORBIDDEN_FIELDS", "ALLOWED_CLAIM", "DEFAULT_ARTICLE_CONFIG",
           "load_article_config", "build_article_prompt", "normalize_bundle", "compose_bundle"]
