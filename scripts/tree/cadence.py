"""节奏兜底：超期检测 + 同日去重 + 连续降级告警。

纪律（复刻生产仓 tree-overdue.js 已验证行为）：
- 只认「成功的 grow 记录」：骨架用 state.lastSuccessfulGrowAt（T2 apply 成功时写），
  同时兼容注入的 state.runs（stage=grow-tree，生产仓形态）。skipped 不算成功。
- overdueDays 触发；同日只补跑一次（成功记录日期 == 今天 → skipped-duplicate）。
- 阈值不足时 grow 自身 skipped → action=skipped-threshold，仍走同一套门禁、零写盘。
- 连续两次降级（本次 degraded 且上次报告 alert=critical）→ alert=critical + manualStep。
- 不直接写 tree（由 grow 快照+写入）；dry_run=True 零写盘；路径由 root 派生。
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .store import load_json, write_report

STAGE = "tree-overdue"
DEFAULT_OVERDUE_DAYS = 10
GROW_STAGES = {"grow-tree", "grow"}


def _parse(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _successful_grow_times(state: dict) -> list[datetime]:
    """成功 grow 时间列表：兼容 state.runs，回退 lastSuccessfulGrowAt。"""
    runs = state.get("runs")
    found: list[datetime] = []
    if isinstance(runs, list):
        for run in runs:
            if not isinstance(run, dict) or str(run.get("stage") or "") not in GROW_STAGES:
                continue
            parsed = _parse(run.get("at"))
            if parsed is not None:
                found.append(parsed)
    if not found:
        parsed = _parse(state.get("lastSuccessfulGrowAt"))
        if parsed is not None:
            found.append(parsed)
    return sorted(found, reverse=True)


def run_cadence(
    root: Any,
    *,
    rules_doc: Optional[dict] = None,
    state: Optional[dict] = None,
    previous_report: Optional[dict] = None,
    grow_fn: Optional[Callable[..., dict]] = None,
    now_fn: Optional[Callable[[], str]] = None,
    dry_run: bool = False,
    **grow_kwargs: Any,
) -> dict:
    """运行节奏兜底；返回统一报告。不直接写 tree。"""
    base = Path(root)
    rules = rules_doc if rules_doc is not None else load_json(
        base / "config" / "tree-cadence.json", {}
    )
    if not isinstance(rules, dict):
        rules = {}
    current_state = state if state is not None else load_json(
        base / "reports" / ".tree-state.json", {}
    )
    if not isinstance(current_state, dict):
        current_state = {}

    now = _parse((now_fn or (lambda: ""))()) or datetime.now(timezone.utc)
    today = now.date().isoformat()
    overdue_days = float(rules.get("overdueDays", DEFAULT_OVERDUE_DAYS))

    times = _successful_grow_times(current_state)
    last_at = times[0] if times else None
    age_days = ((now - last_at).total_seconds() / 86400.0) if last_at else None
    overdue = last_at is None or age_days > overdue_days
    duplicate = any(item.date().isoformat() == today for item in times)

    action = "none"
    grow_report: Optional[dict] = None
    if overdue and not duplicate:
        if grow_fn is not None:
            grow_report = grow_fn(dry_run=dry_run, **grow_kwargs)
        else:
            from .grow import run_grow_tree

            grow_report = run_grow_tree(base, dry_run=dry_run, **grow_kwargs)
        action = "skipped-threshold" if grow_report.get("skipped") else "triggered"
    elif overdue and duplicate:
        action = "skipped-duplicate"

    degraded = bool(grow_report and grow_report.get("degraded"))
    previous = previous_report if previous_report is not None else load_json(
        base / "reports" / f"{STAGE}.json", {}
    )
    if not isinstance(previous, dict):
        previous = {}
    consecutive_critical = degraded and previous.get("alert") == "critical"
    alert = "critical" if degraded else None

    report: dict[str, Any] = {
        "stage": STAGE,
        "skipped": action in ("none", "skipped-duplicate"),
        "checkedAt": now.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "lastGrowAt": last_at.isoformat(timespec="milliseconds").replace("+00:00", "Z") if last_at else None,
        "overdueDays": overdue_days,
        "ageDays": round(age_days, 2) if age_days is not None else None,
        "action": action,
        "alert": alert,
        "grow": (
            {
                "skipped": bool(grow_report.get("skipped")),
                "reason": str(grow_report.get("reason") or ""),
                "degraded": degraded,
                "nodesAdded": int(grow_report.get("nodesAdded") or 0),
                "keywordsAdded": int(grow_report.get("keywordsAdded") or 0),
            }
            if grow_report
            else None
        ),
        "manualStep": (
            "连续两次模型降级：手动 dispatch content-pipeline 并勾选 force；若日 cron 也停摆需先 push 唤醒"
            if consecutive_critical
            else None
        ),
        "reason": (
            "未超期" if action == "none"
            else "同日已成功补跑一次" if action == "skipped-duplicate"
            else "阈值不足，grow 跳过" if action == "skipped-threshold"
            else "超期触发 grow 补跑"
        ),
        "dryRun": dry_run,
    }
    write_report(base, STAGE, report, dry_run=dry_run)
    return report
