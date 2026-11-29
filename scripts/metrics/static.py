"""static provider：注入式固定数据，用于测试与链路演示。

红线：静态数据不是真实回流，标 estimated=true 且 note 明确「不可用于裁剪」。
默认行数固定、内容确定（非随机 mock），便于单测断言。
"""
from __future__ import annotations

from typing import Any, Callable, Optional

from .normalize import make_metrics_doc, utc_today

STAGE = "static"


def static_rows(*, today: Optional[str] = None, rows: Optional[list] = None) -> list[dict]:
    """返回固定行；可用 rows 覆盖（注入）。"""
    if rows is not None:
        return [dict(row) for row in rows if isinstance(row, dict)]
    day = today or utc_today()
    return [
        {"page": "/", "impressions": 120, "clicks": 12, "avgPosition": 3.4, "collectedAt": day},
        {"page": "/nav/nav-001.html", "impressions": 40, "clicks": 3, "avgPosition": 6.2, "collectedAt": day},
    ]


def fetch_static(
    *,
    today_fn: Optional[Callable[[], str]] = None,
    rows: Optional[list] = None,
    domain: Optional[str] = None,
) -> dict:
    """静态取数：零网络、零 key；返回统一结果。"""
    day = (today_fn or utc_today)()
    doc = make_metrics_doc(
        STAGE,
        static_rows(today=day, rows=rows),
        estimated=True,
        note="static 注入数据，非真实曝光/点击；不可用于内容裁剪。",
        domain=domain,
        today=day,
    )
    return {
        "degraded": False,
        "doc": doc,
        "fingerprint": "none",
        "reason": "",
        "guard": None,
    }


__all__ = ["STAGE", "static_rows", "fetch_static"]
