"""pipeline_status —— 云端流水线状态汇总（CI 专用）。

为什么需要：CI 的 9 步流水线不写 `data/status.json`，只有本地 `orchestrate.py` 写，
所以线上 `/status/` 页读到的是上一次本地全链的旧状态，会随天数持续陈旧。
本脚本在构建前把**本轮 CI 的真实 step outcome** 汇总成 `data/status.json`，
让状态页至少反映「本轮跑到哪、哪步降级」。

纪律：
  1. 不联网、不调模型、不读 secrets；只读 `reports/` 下已落盘的报告与环境变量。
  2. 不伪造：每个 stage 的 ok 来自 GitHub Actions 传入的真实 outcome；
     有报告的步骤附带报告摘要，报告缺失就如实写「无独立报告产物」，不补 ok。
  3. 状态生成于构建之前，故 build 阶段固定标 skipped 并写明原因，
     本轮构建结果要等下一轮才反映到状态页——这是已知的一轮延迟，不伪装成已完成。
  4. 默认 dry-run 零写盘；只有显式 `--apply` 才落盘。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from tree.store import atomic_write_json, load_json  # noqa: E402

STAGE = "content-pipeline"

# 固定流水线顺序；顺序即状态页展示顺序，不允许脚本自行重排。
STAGES = [
    "collect", "metrics", "questions", "prune",
    "sync", "images", "topics", "articles", "build",
]

# 各步在 reports/ 下的报告（None = 该步不落独立报告，只写 data/ 产物）。
REPORTS = {
    "collect": None,
    "metrics": "reports/metrics.json",
    "questions": None,
    "prune": "reports/prune.json",
    "sync": None,
    "images": None,
    "topics": "reports/nav-topics.json",
    "articles": "reports/write-articles.json",
    "build": None,
}

# 无独立报告的步骤：写清它实际落了什么产物，避免「无报告」被误读成「没跑」。
NO_REPORT_NOTE = {
    "collect": "写 data/signals.json；无独立报告产物",
    "questions": "写 data/tree.json；无独立报告产物",
    "sync": "写 data/navlinks.json 与 nav-details.json；无独立报告产物",
    "images": "写 data/nav-images.json；无独立报告产物",
}

# outcome → (ok, skipped)。cancelled 视为失败，不粉饰。
OUTCOME_MAP = {
    "success": (True, False),
    "failure": (False, False),
    "cancelled": (False, False),
    "skipped": (True, True),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clip(text: Any, limit: int = 200) -> str:
    return str(text or "")[:limit]


def _report_summary(stage: str, doc: dict) -> str:
    """从报告里取一句人读摘要；只读已有字段，不推断未记录的事实。"""
    if stage == "metrics":
        parts = [f"provider={doc.get('provider')}", f"rows={doc.get('rows')}"]
        if doc.get("estimated"):
            parts.append("estimated=true")
        if doc.get("degraded"):
            parts.append("degraded=true")
        reason = _clip(doc.get("reason"))
        return " ".join(parts) + (f"；{reason}" if reason else "")
    if stage == "prune":
        parts = [f"status={doc.get('status')}", f"rows={doc.get('rows')}"]
        reason = _clip(doc.get("reason") or doc.get("note"))
        return " ".join(parts) + (f"；{reason}" if reason else "")
    if stage == "topics":
        added = doc.get("added") or []
        no_evidence = doc.get("noEvidence") or []
        return (f"新增 topic 标签 {len(added)} 个；"
                f"零证据主题 {len(no_evidence)} 个（只报告不伪造）")
    if stage == "articles":
        parts = [f"generated={len(doc.get('generated') or [])}",
                 f"modelCalls={doc.get('modelCalls')}",
                 f"articleCount={doc.get('articleCount')}"]
        rejects = doc.get("qualityRejects") or []
        no_material = doc.get("skippedNoMaterial") or []
        if rejects:
            parts.append(f"qualityRejects={len(rejects)}")
        if no_material:
            parts.append(f"skippedNoMaterial={len(no_material)}")
        return " ".join(parts)
    return _clip(doc.get("reason") or doc.get("note") or "")


def _counts(stage: str, doc: dict) -> dict:
    """只搬报告里已有的计数，不自己算、不补零充数。"""
    if stage == "metrics":
        return {"rows": doc.get("rows")}
    if stage == "prune":
        return {"rows": doc.get("rows")}
    if stage == "topics":
        return {"added": len(doc.get("added") or []),
                "noEvidence": len(doc.get("noEvidence") or [])}
    if stage == "articles":
        return {"generated": len(doc.get("generated") or []),
                "modelCalls": doc.get("modelCalls"),
                "articleCount": doc.get("articleCount")}
    return {}


def parse_stage_args(pairs: list[str]) -> dict[str, dict]:
    """`NAME=OUTCOME` 或 `NAME=OUTCOME:soft`（continue-on-error 的降级步）。"""
    parsed: dict[str, dict] = {}
    for raw in pairs:
        if "=" not in raw:
            raise SystemExit(f"--stage 需要 NAME=OUTCOME 形式，收到：{raw!r}")
        name, _, value = raw.partition("=")
        outcome, _, soft = value.partition(":")
        name = name.strip()
        outcome = outcome.strip()
        if name not in STAGES:
            raise SystemExit(f"未知 stage：{name!r}（允许：{', '.join(STAGES)}）")
        if outcome not in OUTCOME_MAP:
            raise SystemExit(f"未知 outcome：{outcome!r}"
                             f"（允许：{', '.join(sorted(OUTCOME_MAP))}）")
        ok, skipped = OUTCOME_MAP[outcome]
        parsed[name] = {"outcome": outcome, "ok": ok, "skipped": skipped,
                        "soft": soft.strip() == "soft"}
    return parsed


def build_status(root: Path, stage_args: dict[str, dict], *,
                 provider: str, network: bool, now_fn=None) -> dict:
    """汇总状态；未传入 outcome 的 stage 一律标 skipped，不假定成功。"""
    stages: list[dict] = []
    all_ok = True
    for name in STAGES:
        given = stage_args.get(name)
        if name == "build":
            # 状态生成于构建之前：本轮构建结果尚未产生，不能写 ok。
            stages.append({
                "stage": name, "ok": True, "skipped": True,
                "reason": "状态页生成于本轮构建之前；构建结果将在下一轮状态页体现",
            })
            continue
        if given is None:
            stages.append({
                "stage": name, "ok": True, "skipped": True,
                "reason": "本轮未传入该步 outcome（流水线未执行到或未登记）",
            })
            continue

        entry: dict[str, Any] = {
            "stage": name,
            "ok": bool(given["ok"]),
            "skipped": bool(given["skipped"]),
            "outcome": given["outcome"],
        }
        reasons: list[str] = []
        if given["soft"] and not given["ok"]:
            reasons.append("continue-on-error：降级不阻断流水线")

        rel = REPORTS.get(name)
        doc = load_json(root / rel, None) if rel else None
        if isinstance(doc, dict):
            summary = _report_summary(name, doc)
            if summary:
                reasons.append(summary)
            counts = {k: v for k, v in _counts(name, doc).items() if v is not None}
            if counts:
                entry["counts"] = counts
        else:
            reasons.append(NO_REPORT_NOTE.get(name, "无独立报告产物"))

        entry["reason"] = "；".join(reasons)[:300]
        if not entry["ok"] and not entry["skipped"]:
            # 降级步（continue-on-error）不让整轮判失败，但必须在状态页留痕。
            if not given["soft"]:
                all_ok = False
        stages.append(entry)

    ci = {k: os.environ.get(v, "") for k, v in {
        "workflow": "GITHUB_WORKFLOW", "runId": "GITHUB_RUN_ID",
        "sha": "GITHUB_SHA", "event": "GITHUB_EVENT_NAME", "ref": "GITHUB_REF",
    }.items()}
    ci = {k: v for k, v in ci.items() if v}
    status: dict[str, Any] = {
        "schema": "status/v1", "stage": STAGE,
        "generatedAt": (now_fn or _now)(),
        "dryRun": False, "network": bool(network),
        "provider": provider or "default",
        "ok": all_ok, "stages": stages,
    }
    if ci:
        status["ci"] = ci
    return status


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="汇总 CI 各步真实 outcome 为 data/status.json（默认 dry-run 零写盘）")
    parser.add_argument("--root", default=str(SCRIPTS.parent), help="实例仓根目录")
    parser.add_argument("--stage", action="append", default=[], metavar="NAME=OUTCOME",
                        help="可重复；OUTCOME ∈ success/failure/cancelled/skipped，"
                             "continue-on-error 的降级步追加 :soft")
    parser.add_argument("--provider", default="openrouter", help="本轮模型供应商")
    parser.add_argument("--network", action="store_true", help="本轮含联网步骤")
    parser.add_argument("--apply", action="store_true", help="实际写盘；默认 dry-run")
    args = parser.parse_args(argv)

    base = Path(args.root).resolve()
    stage_args = parse_stage_args(args.stage)
    status = build_status(base, stage_args, provider=args.provider,
                          network=args.network)
    status["dryRun"] = not args.apply
    if args.apply:
        atomic_write_json(base / "data" / "status.json", status)
        status["wrote"] = ["data/status.json"]
    print(json.dumps(status, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
