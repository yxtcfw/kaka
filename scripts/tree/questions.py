"""通用抽问题引擎：signals/v1 → question-candidates/v1 → 问题类提案。

纪律（与批次 0 契约一致）：
- 引擎与主题无关：词面规则全部来自 config/question-tree-rules.json，脚本不写死行业词。
- 只产候选与提案，默认零写盘；提案结构与 grow 兼容（grouped/newNodes/note/evidence/rejected），
  人工审阅后才由后续批次决定是否写 tree.json。
- 候选 status 恒为 candidate；accepted 只能由人工给出，脚本不得自行提升。
- 所有输出经 tree/contracts.py 门禁校验；失败返回错误路径 + 规则编号，不静默产出。
- 仅 Python3 标准库；所有路径由 root 派生，纯函数不碰真实仓库。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable, Optional

from .contracts import INTENTS, validate_candidate_contract, validate_tree_contract
from .store import atomic_write_json, load_json, snapshot_tree

STAGE = "questions"
CANDIDATE_SCHEMA = "question-candidates/v1"
RULES_SCHEMA = "question-tree-rules/v1"
DEFAULT_MIN_TERMS = 8
DEFAULT_MIN_SOURCES = 1
DEFAULT_MAX_CANDIDATES = 60
DEFAULT_MAX_NEW = 3


def _today(now_fn: Optional[Callable[[], str]] = None) -> str:
    value = str((now_fn or (lambda: _dt.date.today().isoformat()))())
    return value[:10]


def _compile_class(rule: dict) -> Optional[dict]:
    """编译一条 questionClasses 规则；非法正则跳过，不阻断其它规则。"""
    if not isinstance(rule, dict):
        return None
    pattern = str(rule.get("pattern") or "").strip()
    label = str(rule.get("label") or "").strip()
    if not pattern or not label:
        return None
    try:
        regex = re.compile(pattern)
    except (re.error, TypeError):
        return None
    return {
        "id": str(rule.get("id") or "").strip(),
        "label": label,
        "regex": regex,
        "intent": str(rule.get("intent") or "").strip(),
        "definition": str(rule.get("definition") or "").strip(),
        "scopeNote": str(rule.get("scopeNote") or "").strip(),
        "slug": str(rule.get("slug") or "").strip(),
        "altLabel": [str(x) for x in (rule.get("altLabel") or []) if str(x).strip()],
    }


def _compile_rules(rules: dict) -> dict:
    classes = [_compile_class(x) for x in (rules.get("questionClasses") or [])]
    classes = [x for x in classes if x is not None]
    patterns: dict[str, re.Pattern] = {}
    for intent, pattern in (rules.get("intentPatterns") or {}).items():
        if intent not in {
            "location", "selection", "comparison", "eligibility", "procedure",
            "risk", "specification", "troubleshoot", "cost", "validity",
        }:
            continue
        try:
            patterns[str(intent)] = re.compile(str(pattern))
        except (re.error, TypeError):
            continue
    lexicon = [str(x).strip() for x in (rules.get("objectLexicon") or []) if str(x).strip()]
    filters = rules.get("filters") if isinstance(rules.get("filters"), dict) else {}
    return {
        "theme": str(rules.get("theme") or ""),
        "classes": classes,
        "patterns": patterns,
        "lexicon": lexicon,
        "filters": filters,
        "maxNewClasses": int(rules.get("maxNewClassesPerRun") or DEFAULT_MAX_NEW),
    }


def _is_pure_entity(term: str, lexicon: list[str]) -> bool:
    """纯实体裸词丢弃：去掉词表中的实体词后没有剩余词面。"""
    if not lexicon:
        return False
    rest = term
    for word in lexicon:
        rest = rest.replace(word, "")
    rest = re.sub(r"[^\w\u4e00-\u9fff]", "", rest)
    return not rest


def _detect_intent(term: str, rules: dict) -> str:
    for intent, regex in rules["patterns"].items():
        if regex.search(term):
            return intent
    return ""


def build_candidates(
    signals_doc: Any,
    rules_doc: Any,
    *,
    now_fn: Optional[Callable[[], str]] = None,
    root: Any = None,
    candidate_schema: Optional[dict] = None,
) -> dict:
    """从 signals/v1 产出 question-candidates/v1 文档；纯函数、零写盘。

    返回 {"doc": <契约文档>, "errors": [...], "stats": {...}}。
    规则包为空时产空候选列表（不伪造问题类）。
    """
    rules = _compile_rules(rules_doc if isinstance(rules_doc, dict) else {})
    filters = rules["filters"]
    max_candidates = int(filters.get("maxCandidatesPerRun") or DEFAULT_MAX_CANDIDATES)
    min_sources = int(filters.get("minSources") or DEFAULT_MIN_SOURCES)
    drop_entity = bool(filters.get("dropPureEntity", True))
    try:
        exposure_min_impressions = float(filters.get("exposureMinImpressions") or 0)
    except (TypeError, ValueError):
        exposure_min_impressions = 0.0

    items = (signals_doc.get("items") or []) if isinstance(signals_doc, dict) else []
    seen: set[tuple] = set()
    rows: list[dict] = []
    row_exposures: list[float] = []
    stats = {
        "signals": len(items) if isinstance(items, list) else 0,
        "classMatched": 0,
        "intentOnly": 0,
        "droppedPureEntity": 0,
        "droppedMinSources": 0,
        "droppedNoClass": 0,
        "exposureExemptClasses": 0,
    }

    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        term = str(item.get("term") or "").strip()
        source = str(item.get("source") or "").strip()
        query = str(item.get("query") or "").strip()
        if not term or not source:
            continue
        key = (term, source)
        if key in seen:
            continue
        seen.add(key)

        if drop_entity and _is_pure_entity(term, rules["lexicon"]):
            stats["droppedPureEntity"] += 1
            continue

        matched = None
        for cls in rules["classes"]:
            if cls["regex"].search(term):
                matched = cls
                break
        if matched is None:
            stats["droppedNoClass"] += 1
            if _detect_intent(term, rules):
                stats["intentOnly"] += 1
            continue
        stats["classMatched"] += 1

        intent = matched["intent"] or _detect_intent(term, rules)
        # 主题包写错 intent 时宁可丢弃，也不放宽通用枚举产出非法候选。
        if intent not in INTENTS:
            stats["droppedNoClass"] += 1
            continue

        confidence = round(min(0.95, 0.6 + 0.05 * len(term)), 2)
        exposure = item.get("exposure") if isinstance(item.get("exposure"), dict) else {}
        exposure_impressions = 0.0
        try:
            exposure_impressions = float(exposure.get("impressions") or 0)
        except (TypeError, ValueError):
            exposure_impressions = 0.0
        row_exposures.append(exposure_impressions)
        rows.append({
            "term": term,
            "source": source,
            "query": query,
            "candidateQuestion": matched["label"],
            "intent": intent,
            "confidence": confidence,
            "evidence": ["term", "source", "query"],
            "status": "candidate",
        })

    # minSources 以问题类为单位：同一问题类至少来自 N 个不同来源。
    # A 类显式配置 exposureMinImpressions>0 时，达标曝光的真实页面词面可独立成类；
    # 豁免只作用于信源数量，不绕过问题类正则、意图枚举与候选契约。
    by_question: dict[str, set] = {}
    exposure_exempt: set[str] = set()
    for row, impressions in zip(rows, row_exposures):
        question = row["candidateQuestion"]
        by_question.setdefault(question, set()).add(row["source"])
        if exposure_min_impressions > 0 and str(row["source"]).startswith("exposure:"):
            if impressions >= exposure_min_impressions:
                exposure_exempt.add(question)
    stats["exposureExemptClasses"] = len(exposure_exempt)
    kept = []
    for row in rows:
        question = row["candidateQuestion"] or ""
        if len(by_question.get(question, ())) < max(1, min_sources) and question not in exposure_exempt:
            stats["droppedMinSources"] += 1
            continue
        kept.append(row)
        if len(kept) >= max_candidates:
            break
    stats["candidates"] = len(kept)

    doc = {
        "schema": CANDIDATE_SCHEMA,
        "version": 1,
        "theme": rules["theme"],
        "collectedAt": _today(now_fn),
        "candidates": kept,
    }
    # 空规则包不产候选文档，因此不触发契约的 minItems=1 门禁；
    # 这不是降级放行，而是「没有可输出实体」时根本不进入写入路径。
    errors = validate_candidate_contract(
        doc, root=root, schema_doc=candidate_schema,
    ) if kept else []
    return {"doc": doc, "errors": errors, "stats": stats}


def _concept_id(label: str, class_id: str = "") -> str:
    """优先用主题包的语义 id（q-entry-location），缺失/非法时才回退标签哈希。"""
    candidate = str(class_id or "").strip()
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", candidate):
        return f"q-{candidate}"
    digest = hashlib.sha256(label.strip().encode("utf-8")).hexdigest()[:8]
    return f"q-{digest}"


def group_proposal(
    candidates_doc: Any,
    tree_doc: Any,
    rules_doc: Any,
    *,
    root: Any = None,
    tree_schema: Optional[dict] = None,
) -> dict:
    """把候选聚成问题类提案；与 grow 提案结构兼容，纯函数零写盘。

    - 人工 accepted 且 matchedConceptId 已在树 → grouped（归入已有问题类）
    - 人工 accepted 但 matchedConceptId 不在树 → rejected（孤儿引用，不放宽门禁）
    - candidate 按 candidateQuestion + intent 聚类，达阈值 → 新 QuestionConcept 提案
    """
    rules = _compile_rules(rules_doc if isinstance(rules_doc, dict) else {})
    filters = rules["filters"]
    min_terms = int(filters.get("minTermsPerClass") or DEFAULT_MIN_TERMS)
    max_new = rules["maxNewClasses"]

    tree = tree_doc if isinstance(tree_doc, dict) else {"concepts": []}
    existing = {
        str(c.get("id")): c
        for c in (tree.get("concepts") or [])
        if isinstance(c, dict) and c.get("id")
    }
    grouped: dict[str, list[str]] = {}
    rejected: list[dict] = []
    clusters: dict[tuple, list[dict]] = {}

    candidates = (candidates_doc.get("candidates") or []) if isinstance(candidates_doc, dict) else []
    for item in candidates:
        if not isinstance(item, dict):
            continue
        term = str(item.get("term") or "").strip()
        status = item.get("status")
        if status == "rejected":
            continue
        if status == "accepted":
            target = str(item.get("matchedConceptId") or "")
            if target and target in existing:
                grouped.setdefault(target, [])
                if term and term not in grouped[target]:
                    grouped[target].append(term)
                continue
            rejected.append({"label": term, "reason": "orphan-matched-concept-id"})
            continue
        key = (str(item.get("candidateQuestion") or "").strip(), str(item.get("intent") or ""))
        if not key[0]:
            continue
        clusters.setdefault(key, []).append(item)

    class_by_label = {c["label"]: c for c in rules["classes"]}
    proposed: list[dict] = []
    evidence: dict[str, list[str]] = {}
    for (label, intent), rows in sorted(clusters.items(), key=lambda kv: kv[0]):
        terms = []
        for row in rows:
            term = str(row.get("term") or "").strip()
            if term and term not in terms:
                terms.append(term)
        if len(terms) < min_terms:
            rejected.append({"label": label, "reason": "minTermsPerClass", "terms": len(terms)})
            continue
        class_rule = class_by_label.get(label) or {}
        cid = _concept_id(label, str(class_rule.get("id") or ""))
        if cid in existing or any(node["id"] == cid for node in proposed):
            rejected.append({"label": label, "reason": "duplicate-id"})
            continue
        if len(proposed) >= max_new:
            rejected.append({"label": label, "reason": "max-new-classes-per-run"})
            continue
        node: dict[str, Any] = {
            "id": cid,
            "type": "QuestionConcept",
            "prefLabel": label,
            "definition": class_rule.get("definition") or f"待人工定义：{label}",
            "intent": intent,
            "keywords": terms[:30],
            "slug": class_rule.get("slug") or f"topic:{cid[2:]}",
        }
        if class_rule.get("scopeNote"):
            node["scopeNote"] = class_rule["scopeNote"]
        if class_rule.get("altLabel"):
            node["altLabel"] = class_rule["altLabel"]
        proposed.append(node)
        evidence[cid] = terms[:5]
        grouped[cid] = list(terms)

    # 提案整体过一次问题树契约门禁：非法提案整批拒绝，不部分放行。
    errors: list[str] = []
    if proposed:
        probe = {
            "schema": "question-tree/v1",
            "version": 1,
            "theme": rules["theme"],
            "concepts": proposed,
        }
        errors, _ = validate_tree_contract(probe, root=root, schema_doc=tree_schema)
        if errors:
            proposed = []
            grouped = {k: v for k, v in grouped.items() if k in existing}
            evidence = {}
            rejected.append({"label": "proposal", "reason": "contract-validation-failed"})

    return {
        "grouped": grouped,
        "newNodes": proposed,
        "note": "仅候选与提案，不写 tree.json；人工审阅并 accept 后才可进入写树阶段。",
        "evidence": evidence,
        "rejected": rejected,
        "validationErrors": errors,
    }


def run_questions(
    root: Any,
    *,
    signals_doc: Optional[dict] = None,
    rules_doc: Optional[dict] = None,
    tree_doc: Optional[dict] = None,
    metrics_doc: Optional[dict] = None,
    exposure_config: Optional[dict] = None,
    nav_doc: Optional[dict] = None,
    details_doc: Optional[dict] = None,
    articles_doc: Optional[dict] = None,
    now_fn: Optional[Callable[[], str]] = None,
    candidate_schema: Optional[dict] = None,
    tree_schema: Optional[dict] = None,
) -> dict:
    """CLI 入口：读规则/signals/tree（可注入回流）→ 产候选与提案；本阶段永不写盘。"""
    base = Path(root)
    from .store import load_json  # 延迟导入，保持本模块纯函数可独立调用

    rules = rules_doc if rules_doc is not None else load_json(
        base / "config" / "question-tree-rules.json", {}
    )
    signals = signals_doc if signals_doc is not None else load_json(base / "data" / "signals.json", {})
    tree = tree_doc if tree_doc is not None else load_json(base / "data" / "tree.json", None)
    if not isinstance(rules, dict):
        rules = {}

    exposure_stats = {"skipped": True, "reason": "metrics-doc-not-provided"}
    if metrics_doc is not None:
        from .exposure import build_exposure, merge_exposure_signals

        exposure = build_exposure(
            base, metrics_doc, rules_doc=rules, config=exposure_config,
            now_fn=now_fn, nav_doc=nav_doc, details_doc=details_doc,
            articles_doc=articles_doc, tree_doc=tree,
        )
        signals = merge_exposure_signals(signals, exposure)
        exposure_stats = {
            "skipped": bool(exposure.get("skipped")),
            "reason": str(exposure.get("reason") or ""),
            "stats": exposure.get("stats") or {},
            "weights": exposure.get("weights") or {},
        }

    candidate_result = build_candidates(
        signals, rules, now_fn=now_fn, root=base, candidate_schema=candidate_schema,
    )
    proposal = group_proposal(
        candidate_result["doc"], tree, rules, root=base, tree_schema=tree_schema,
    )
    errors = list(candidate_result["errors"]) + list(proposal["validationErrors"])
    candidates = candidate_result["doc"]["candidates"]
    skipped = not candidates and not proposal["newNodes"]

    report: dict[str, Any] = {
        "stage": STAGE,
        "skipped": skipped,
        "reason": (
            "no-question-classes-configured" if skipped and not errors
            else "; ".join(errors[:3]) if errors else ""
        ),
        "theme": str(rules.get("theme") or ""),
        "signals": candidate_result["stats"]["signals"],
        "candidates": len(candidates),
        "stats": candidate_result["stats"],
        "grouped": proposal["grouped"],
        "newNodes": proposal["newNodes"],
        "newNodesCount": len(proposal["newNodes"]),
        "rejected": proposal["rejected"],
        "validationErrors": errors,
        "approvalRequired": bool(proposal["newNodes"]),
        "exposure": exposure_stats,
        "wrote": False,
        "note": proposal["note"],
    }
    return report


def apply_question_tree(
    root: Any,
    report: dict,
    *,
    now_fn: Optional[Callable[[], str]] = None,
    dry_run: bool = False,
    tree_schema: Optional[dict] = None,
) -> dict:
    """把已审提案写入 data/tree.json（question-tree/v1）；写前快照，幂等，非法整批拒绝。

    只接受通过 question-tree/v1 契约的 newNodes；不改 signals、不改候选层。
    dry_run=True 只报告 will-write，不创建快照也不写盘。
    """
    base = Path(root)
    result: dict[str, Any] = {
        "stage": "questions-apply",
        "skipped": False,
        "wrote": False,
        "unchanged": False,
        "snapshot": None,
        "conceptCount": 0,
        "validationErrors": [],
        "reason": "",
    }
    nodes = (report.get("newNodes") or []) if isinstance(report, dict) else []
    if not nodes:
        result.update(skipped=True, reason="no-approved-question-classes")
        return result

    concepts = []
    for node in nodes:
        item = dict(node) if isinstance(node, dict) else {}
        item.setdefault("origin", "auto-reviewed")
        concepts.append(item)
    doc = {
        "schema": "question-tree/v1",
        "version": 1,
        "theme": str((report.get("theme") or "flow-card")),
        "updatedAt": _today(now_fn),
        "concepts": concepts,
    }

    errors = list((report.get("validationErrors") or []) if isinstance(report, dict) else [])
    if not errors:
        errors, _ = validate_tree_contract(doc, root=base, schema_doc=tree_schema)
    result["conceptCount"] = len(concepts)
    result["validationErrors"] = errors
    if errors:
        result.update(skipped=True, reason="contract-validation-failed")
        return result

    target = base / "data" / "tree.json"
    existing = load_json(target, None)
    if (
        isinstance(existing, dict)
        and existing.get("schema") == "question-tree/v1"
        and existing.get("concepts") == concepts
    ):
        result.update(skipped=True, unchanged=True, reason="already-applied")
        return result

    if dry_run:
        result.update(skipped=True, reason="dry-run")
        return result

    result["snapshot"] = snapshot_tree(base, "questions-apply", now_fn=now_fn)
    atomic_write_json(target, doc)
    result.update(wrote=True, reason="applied")
    return result
