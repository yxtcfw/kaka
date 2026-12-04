"""articles.quality —— 内容质量门禁（独立于内容树门禁）。

专治并列清单、模糊话、注水、无出处数字。数字只认 nav 详情页事实层，
模型自行调研不进事实层、不作数字来源。门禁失败只跳过该节点、保留旧文，
不写兜底模板。规则进 git 可审计。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from tree.store import load_json

DEFAULT_QUALITY_CONFIG = {
    "schema": "content-quality/v1",
    "enabled": True,
    "maxRewrites": 1,
    "fuzzyWords": [],
    "maxFuzzyHits": 0,
    "bannedMetaPhrases": [],
    "minFactValuesInBody": 0,
    "density": {
        "windowChars": 300,
        "minConcretePerWindow": 1,
        "concretePatterns": [r"\d+(?:\.\d+)?\s*(?:元|GB|G|个月|周岁|分钟|条|%)",
                             r"相比|不同于|反例|换成|替代"],
    },
    "numberAlignment": {
        "enabled": True,
        "pattern": r"\d+(?:\.\d+)?\s*(?:元|GB|G|个月|周岁|分钟|条|%)",
        "allowedNumbers": [],
        "maxUnmatched": 0,
    },
    "requireJudgement": False,
    "judgementWords": [],
    "parallelListPatterns": [],
    "mustCoverMinRatio": 0.6,
    "excludedNumberWords": ["2G", "3G", "4G", "5G", "6G"],
}


def load_quality_config(root: Any) -> dict:
    cfg = dict(DEFAULT_QUALITY_CONFIG)
    loaded = load_json(Path(root) / "config" / "content-quality.json", {})
    if isinstance(loaded, dict):
        cfg.update(loaded)
    return cfg


def _regex(pattern: str):
    try:
        return re.compile(pattern)
    except (re.error, TypeError):
        return None


def _unmatched_numbers(body: str, facts: list[dict], cfg: dict) -> list[str]:
    alignment = cfg.get("numberAlignment") or DEFAULT_QUALITY_CONFIG["numberAlignment"]
    if alignment.get("enabled") is False:
        return []
    pattern = _regex(str(alignment.get("pattern") or ""))
    if pattern is None:
        return []
    scrubbed = str(body)
    for word in (cfg.get("excludedNumberWords") or []):
        scrubbed = re.sub(re.escape(str(word)), " ", scrubbed, flags=re.I)
    tokens = list(dict.fromkeys(
        re.sub(r"\s+", "", token)
        for token in pattern.findall(scrubbed)
    ))
    allowed = {str(x) for x in (alignment.get("allowedNumbers") or [])}
    corpus = [re.sub(r"\s+", "", str(f.get("value") or "")) for f in (facts or [])]
    return [token for token in tokens
            if token not in allowed and not any(token in value for value in corpus)]


def _density_failures(body: str, cfg: dict) -> list[dict]:
    density = cfg.get("density") or DEFAULT_QUALITY_CONFIG["density"]
    window = int(density.get("windowChars") or 300)
    need = int(density.get("minConcretePerWindow") or 1)
    patterns = [_regex(str(p)) for p in (density.get("concretePatterns") or [])]
    patterns = [p for p in patterns if p is not None]
    failures = []
    for start in range(0, len(body), window):
        chunk = body[start:start + window]
        hits = sum(len(p.findall(chunk)) for p in patterns)
        if hits < need:
            failures.append({"from": start, "hits": hits})
    return failures


def check_content_quality(payload: dict, ctx: dict | None = None) -> dict:
    """返回 {ok, failures}；failures 每项 {gate, detail, sample?}。"""
    cfg = payload.get("cfg") or DEFAULT_QUALITY_CONFIG
    if cfg.get("enabled") is False:
        return {"ok": True, "failures": [], "skipped": True}
    body = str(payload.get("body") or "")
    brief = payload.get("brief") or {}
    facts = payload.get("facts") or []
    ctx = ctx or {}
    failures: list[dict] = []

    fuzzy = [str(w) for w in (cfg.get("fuzzyWords") or []) if str(w) in body]
    if len(fuzzy) > int(cfg.get("maxFuzzyHits") or 0):
        failures.append({"gate": "fuzzy", "detail": "模糊词命中：" + "、".join(fuzzy)})

    meta_hits = [str(w) for w in (cfg.get("bannedMetaPhrases") or []) if str(w) in body]
    if meta_hits:
        failures.append({"gate": "meta-talk", "detail": "描述资料本身的空话：" + "、".join(meta_hits)})

    min_facts = int(cfg.get("minFactValuesInBody") or 0)
    if min_facts > 0:
        used = [f for f in facts if len(str(f.get("value") or "")) >= 2
                and str(f.get("value")) in body]
        if len(used) < min_facts:
            failures.append({"gate": "fact-density",
                             "detail": f"正文仅引用 {len(used)} 条事实值，低于 {min_facts}"})

    density = _density_failures(body, cfg)
    if density:
        failures.append({"gate": "density",
                         "detail": f"{len(density)} 个窗口缺少具体信息", "sample": density[0]})

    unmatched = _unmatched_numbers(body, facts, cfg)
    max_unmatched = int(((cfg.get("numberAlignment") or {}).get("maxUnmatched") or 0))
    if len(unmatched) > max_unmatched:
        failures.append({"gate": "number-alignment",
                         "detail": "正文数字无法对应 nav 详情页事实层：" + "、".join(unmatched[:8])})

    parallel = [rx for rx in (_regex(str(p)) for p in (cfg.get("parallelListPatterns") or []))
                if rx is not None and rx.search(body)]
    if parallel:
        failures.append({"gate": "parallel-list", "detail": "并列清单句式未清除"})

    if cfg.get("requireJudgement") is True:
        last = [x for x in re.split(r"\n\s*\n", body) if x.strip()]
        last_para = last[-1] if last else ""
        words = [str(w) for w in (cfg.get("judgementWords") or []) if str(w) in last_para]
        if not words:
            failures.append({"gate": "judgement", "detail": "文末缺少明确判断句"})

    must = [str(x) for x in ((brief.get("must_cover") or []) if isinstance(brief, dict) else []) if x]
    if must:
        covered = [x for x in must if x in body or
                   sum(1 for char in x if char in body) >= min(3, len(x))]
        if len(covered) / len(must) < float(cfg.get("mustCoverMinRatio") or 0.6):
            failures.append({"gate": "must-cover",
                             "detail": f"命题卡必答项覆盖不足：{len(covered)}/{len(must)}"})

    if int(ctx.get("paragraphCount") or 0) > 0 and \
            int(ctx.get("expectedParagraphs") or 0) > 0 and \
            int(ctx.get("paragraphCount") or 0) < int(ctx.get("expectedParagraphs") or 0):
        failures.append({"gate": "structure",
                         "detail": f"段落数不足：{ctx.get('paragraphCount')}/{ctx.get('expectedParagraphs')}"})

    return {"ok": not failures, "failures": failures}


def check_general_evidence(body: str, no_nav_policy: dict | None = None) -> list[dict]:
    """general 通道兜底校验（独立于 enabled 总开关）：无 nav 正文的稿子禁止数字与具体承诺。

    仅当 evidenceScope=general 时由产线调用。豁免 excludedNumberWords（如 2G-6G 代际词）。
    命中即返回 failures，产线跳过该节点、保留旧文，不写兜底模板。
    """
    policy = dict(DEFAULT_NO_NAV_POLICY, **(no_nav_policy or {}))
    if policy.get("allowGeneral") is False:
        return []
    text = str(body or "")
    for word in (policy.get("excludedNumberWords") or []):
        text = re.sub(re.escape(str(word)), " ", text, flags=re.I)
    failures: list[dict] = []
    for pattern in (policy.get("bannedPatterns") or []):
        rx = _regex(str(pattern))
        if rx is None:
            continue
        hits = rx.findall(text)
        if hits:
            failures.append({"gate": "general-evidence",
                             "detail": "无正文事实层支撑的数字/承诺：" + "、".join(
                                 str(x) for x in hits[:5])})
    return failures


DEFAULT_NO_NAV_POLICY = {
    "allowGeneral": True,
    # 数字/日期形态是通用约束；领域禁用措辞由调用方从 config/lexicon.json
    # 的 articles.bannedPatterns 合并进来，骨架代码不写死主题词。
    "bannedPatterns": [
        r"\d+(?:\.\d+)?\s*(?:元|GB|G|个月|周岁|分钟|条|%)",
        r"\d{4}年|\d{1,2}月\d{1,2}日",
    ],
    "excludedNumberWords": ["2G", "3G", "4G", "5G", "6G"],
}



def quality_failure(bundle: dict, rules: dict | None = None) -> str:
    rules = rules or {}
    min_chars = int(rules.get("minBodyChars") or 0)
    body = str((bundle or {}).get("body") or "")
    title = str((bundle or {}).get("title") or "")
    if min_chars > 0 and len(body) < min_chars:
        return "body-too-short"
    for pattern in (rules.get("bannedTitlePatterns") or []):
        rx = _regex(str(pattern))
        if rx is not None and rx.search(title):
            return "banned-title"
    for phrase in (rules.get("bannedBodyPhrases") or []):
        if str(phrase) in body:
            return "banned-body-phrase"
    return ""


__all__ = ["DEFAULT_QUALITY_CONFIG", "DEFAULT_NO_NAV_POLICY", "load_quality_config",
           "check_content_quality", "check_general_evidence", "quality_failure"]
