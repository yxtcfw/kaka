"""articles.briefs —— 命题卡（树给问题，不含具体价格数字）。

优先级：人工 overrides > 已落盘 data/briefs.json > 模型生成 > 确定性回退。
命题卡只描述读者处境与要回答的问题，数字是 Fact Sheet 的职责。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from tree.store import load_json

BRIEF_FIELDS = ("reader_situation", "core_question", "one_sentence_answer",
                "scope_boundary", "parent_title")
LIST_FIELDS = ("must_cover", "must_avoid")
FEE_DIGITS = re.compile(r"\d+\s*(?:元|GB|G|个月|周岁|分钟|条)", re.I)

DEFAULT_BRIEF_CONFIG = {
    "schema": "article-briefs/v1",
    "promptVersion": "brief-v1",
    "maxFieldChars": 160,
    "maxListItems": 6,
    "overrides": {},
    "system": (
        "你是内容策划助手，把内容树节点转成一张命题卡。只输出 JSON，不写具体价格数字。"
        "字段：reader_situation / core_question / one_sentence_answer / scope_boundary / "
        "parent_title / must_cover / must_avoid / intent。"
    ),
    "user": (
        "节点标题：{title}。关键词：{keywords}。父节点标题：{parentTitle}。"
        "可用 nav 详情页标题：{navTitles}。请输出命题卡 JSON，不得含任何具体数字。"
    ),
    # 确定性回退模板：骨架只给中性占位；实例仓在 config/article-briefs.json
    # 的 deterministicTemplates 中按自身主题覆盖，代码不写任何行业词面。
    "deterministicTemplates": {
        "reader_situation": "想了解「{label}」的人，手上有几个选项却不确定哪一个适合自己",
        "core_question": "{coreQuestion}",
        "one_sentence_answer": "先核对{key}里与自己情况相关的限制，再作决定",
        "scope_boundary": "只谈{parent}范围内有 nav 详情页支撑的要点，不展开无资料的横向对比",
        "must_cover": ["适用条件", "费用构成", "限制说明", "异常与补救"],
        "must_avoid": ["编造事实", "虚构用户评价", "无正文支撑的横向对比"],
    },
}


def load_brief_config(root: Any) -> dict:
    cfg = dict(DEFAULT_BRIEF_CONFIG)
    loaded = load_json(Path(root) / "config" / "article-briefs.json", {})
    if isinstance(loaded, dict):
        cfg.update(loaded)
    return cfg


def deterministic_brief(ctx: dict | None = None, cfg: dict | None = None) -> dict:
    """确定性命题卡：模板来自 config 的 deterministicTemplates，代码零行业词。

    占位符集：{label} / {topic} / {key} / {parent} / {coreQuestion}；
    缺省模板只给中性占位，实例仓按主题覆盖。缺字段时退回中性模板对应项。
    """
    ctx = ctx or {}
    cfg = cfg or DEFAULT_BRIEF_CONFIG
    node = ctx.get("node") if isinstance(ctx.get("node"), dict) else {}
    label = str(ctx.get("label") or node.get("label") or "")
    topic = str(ctx.get("topic") or node.get("topic") or label)
    keywords = [str(k) for k in (ctx.get("keywords") or node.get("keywords") or [])]
    parent = str(ctx.get("parentTitle") or "")
    core_question = str(ctx.get("coreQuestion") or node.get("coreQuestion") or node.get("prefLabel") or "")
    key = "、".join(keywords[:4]) or topic
    max_chars = int(cfg.get("maxFieldChars") or 160)
    max_items = int(cfg.get("maxListItems") or 6)
    templates = cfg.get("deterministicTemplates")
    if not isinstance(templates, dict):
        templates = {}
    defaults = DEFAULT_BRIEF_CONFIG["deterministicTemplates"]
    values = {
        "label": label or topic, "topic": topic, "key": key,
        "parent": parent or label or topic,
        "coreQuestion": core_question or f"「{topic}」要怎么核对后再决定？",
    }

    def cut(value: str) -> str:
        return str(value).strip()[:max_chars]

    def render(field: str) -> str:
        raw = templates.get(field, defaults.get(field, ""))
        text = str(raw)
        for name, value in values.items():
            text = text.replace("{" + name + "}", str(value))
        return cut(text)

    def items(field: str) -> list[str]:
        raw = templates.get(field, defaults.get(field, []))
        if not isinstance(raw, list):
            raw = []
        return [cut(str(x)) for x in raw if str(x).strip()][:max_items]

    return {
        "reader_situation": render("reader_situation") or cut(values["label"]),
        "core_question": render("core_question") or cut(values["coreQuestion"]),
        "one_sentence_answer": render("one_sentence_answer") or cut(values["topic"]),
        "scope_boundary": render("scope_boundary") or cut(values["parent"]),
        "must_cover": items("must_cover"),
        "must_avoid": items("must_avoid"),
        "intent": "problem",
        "parent_title": cut(parent or label or topic),
    }


def build_brief_prompt(ctx: dict, cfg: dict | None = None) -> list[dict]:
    cfg = cfg or DEFAULT_BRIEF_CONFIG
    values = {
        "title": str(ctx.get("topic") or ctx.get("label") or ""),
        "keywords": json.dumps(ctx.get("keywords") or [], ensure_ascii=False),
        "parentTitle": str(ctx.get("parentTitle") or ""),
        "navTitles": json.dumps((ctx.get("navTitles") or [])[:6], ensure_ascii=False),
    }

    def fill(text: str) -> str:
        return re.sub(r"\{(title|keywords|parentTitle|navTitles)\}",
                      lambda m: values.get(m.group(1), m.group(0)), str(text))

    return [
        {"role": "system", "content": fill(cfg.get("system") or DEFAULT_BRIEF_CONFIG["system"])},
        {"role": "user", "content": fill(cfg.get("user") or DEFAULT_BRIEF_CONFIG["user"])},
    ]


def normalize_brief(data: Any, fallback: dict, cfg: dict | None = None) -> dict:
    cfg = cfg or DEFAULT_BRIEF_CONFIG
    brief = dict(fallback)
    if not isinstance(data, dict):
        return brief
    max_chars = int(cfg.get("maxFieldChars") or 160)
    for key in BRIEF_FIELDS:
        value = data.get(key)
        if isinstance(value, str) and value.strip() and not FEE_DIGITS.search(value):
            brief[key] = value.strip()[:max_chars]
    max_items = int(cfg.get("maxListItems") or 6)
    for key in LIST_FIELDS:
        values = data.get(key)
        if isinstance(values, list):
            accepted = [str(v).strip()[:max_chars] for v in values
                        if isinstance(v, str) and v.strip() and not FEE_DIGITS.search(v)]
            if accepted:
                brief[key] = accepted[:max_items]
    if data.get("intent") in ("problem", "guide"):
        brief["intent"] = data["intent"]
    return brief


def compose_brief(ctx: dict, cfg: dict, *, model_config: dict, provider: str | None = None,
                  root: Any = None, env: Any = None, fetch_fn=None, dry_run: bool = False,
                  on_result=None) -> tuple[dict, dict]:
    """返回 (brief, meta)；模型不可用或返回非法内容时回退确定性命题卡并标 degraded。"""
    from models.keypad import generate  # 延迟导入，避免包初始化环

    fallback = deterministic_brief(ctx, cfg)
    messages = build_brief_prompt(ctx, cfg)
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
        meta.update({"degraded": True, "deterministic": True,
                     "reason": str(result.get("error") or "model_unavailable")})
        return fallback, meta
    brief = normalize_brief(result.get("data"), fallback, cfg)
    meta.update({"degraded": False, "deterministic": False,
                 "promptVersion": str(cfg.get("promptVersion") or "")})
    return brief, meta


__all__ = [
    "BRIEF_FIELDS", "LIST_FIELDS", "DEFAULT_BRIEF_CONFIG", "load_brief_config",
    "deterministic_brief", "build_brief_prompt", "normalize_brief", "compose_brief",
]
