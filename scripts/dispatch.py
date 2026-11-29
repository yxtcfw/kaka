#!/usr/bin/env python3
"""GitHub Actions workflow_dispatch 触发器（纯标准库）。

纪律：
- token 只从环境变量读（GH_TOKEN / GITHUB_TOKEN / DISPATCH_TOKEN），永不写文件、不进 git、不进日志。
- 报告只露 8 位 SHA-256 指纹；错误文本脱敏，绝不回显 token。
- 默认零网络；只有显式 --send 才发真实请求，httpFn 可注入用于单测。
- 触发失败如实标注 ok=false，不伪装成功；跳过（无 token / 非 --send）不算失败。
- API 基址可由 GITHUB_API_URL 覆盖（GitHub Enterprise），默认 https://api.github.com。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

TOKEN_ENV = ("GH_TOKEN", "GITHUB_TOKEN", "DISPATCH_TOKEN")
DEFAULT_API = "https://api.github.com"
STAGE = "dispatch"
DEFAULT_TARGETS = ("tree-daily.yml", "tree-weekly.yml", "metrics-weekly.yml", "pipeline-weekly.yml")


def fingerprint(token: str | None) -> str:
    """只露 8 位指纹，token 绝不外泄。"""
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()[:8] if token else "none"


def redact(text: Any, token: str | None = None) -> str:
    """错误文本脱敏：抹掉 token 本身与常见 Bearer 前缀。"""
    out = str(text or "")
    if token:
        out = out.replace(token, "***")
    for prefix in ("Bearer ", "token ", "ghs_", "ghp_"):
        # 只截前缀后的连续 token 片段，保留错误主干
        idx = out.find(prefix)
        if idx >= 0:
            tail = out[idx + len(prefix):]
            cut = len(tail.split()[0]) if tail.split() else 0
            out = out[:idx] + prefix + "***" + tail[cut:]
    return out[:600]


def _read_token(environ: dict | None = None) -> str | None:
    env = environ if environ is not None else os.environ
    for key in TOKEN_ENV:
        value = env.get(key)
        if value and str(value).strip():
            return str(value).strip()
    return None


def make_network_http() -> Callable[[str, dict | None, bytes | None], tuple[int, str]]:
    """真实 HTTP：返回 (status, body)。鉴权头由 dispatch 统一注入，便于注入链路验证。"""
    def http(url: str, headers: dict | None = None, body: bytes | None = None) -> tuple[int, str]:
        merged = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "autoskill-dispatch",
        }
        if headers:
            merged.update(headers)
        req = urllib.request.Request(url, data=body, headers=merged, method="POST" if body is not None else "GET")
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    return http


def dispatch(
    owner: str,
    repo: str,
    workflow: str,
    *,
    inputs: dict | None = None,
    send: bool = False,
    http_fn: Callable | None = None,
    token: str | None = None,
    environ: dict | None = None,
    api_base: str | None = None,
) -> dict:
    """触发指定 workflow。默认 dry-run 零网络；--send 且注入 token 才真发。"""
    report: dict[str, Any] = {
        "stage": STAGE, "ok": False, "skipped": False, "sent": False,
        "reason": "", "owner": owner, "repo": repo, "workflow": workflow,
    }
    resolved = token if token is not None else _read_token(environ)
    report["keyFingerprint"] = fingerprint(resolved)
    if not send:
        report.update({"skipped": True, "reason": "dry-run：未发送（需 --send）"})
        return report
    if not resolved:
        report.update({"skipped": True, "reason": "缺少 token（--send 需要 GH_TOKEN/GITHUB_TOKEN/DISPATCH_TOKEN）"})
        return report
    if not owner or not repo or not workflow:
        report.update({"reason": "owner/repo/workflow 不能为空"})
        return report

    base = (api_base or os.environ.get("GITHUB_API_URL") or DEFAULT_API).rstrip("/")
    url = f"{base}/repos/{owner}/{repo}/actions/workflows/{workflow}/dispatches"
    payload = json.dumps({"ref": "main", "inputs": inputs or {}}, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {resolved}"}
    http = http_fn or make_network_http()
    try:
        status, body = http(url, headers, payload)
    except Exception as exc:  # 网络/HTTP 异常统一收口，脱敏
        report.update({"ok": False, "reason": f"请求失败：{redact(exc, resolved)}"})
        return report
    if int(status) in (200, 201, 202, 204):
        report.update({"ok": True, "sent": True, "status": int(status), "reason": "已触发"})
    else:
        report.update({"ok": False, "status": int(status),
                       "reason": f"触发失败：{redact(body, resolved)}"})
    return report


def parse_targets(raw: str | None) -> list[str]:
    """解析逗号/空白分隔的工作流名；只允许白名单 .yml，去重保序，非法名直接报错。"""
    if raw is None or not str(raw).strip():
        return list(DEFAULT_TARGETS)
    parts = [p.strip() for p in re.split(r"[,，\s]+", str(raw)) if p.strip()]
    targets: list[str] = []
    for name in parts:
        if name not in DEFAULT_TARGETS:
            raise ValueError(f"非法工作流名：{redact(name)}；允许：{', '.join(DEFAULT_TARGETS)}")
        if name not in targets:
            targets.append(name)
    return targets or list(DEFAULT_TARGETS)


def dispatch_batch(
    owner: str,
    repo: str,
    targets: str | None,
    *,
    inputs: dict | None = None,
    send: bool = False,
    http_fn: Callable | None = None,
    token: str | None = None,
    environ: dict | None = None,
    api_base: str | None = None,
) -> dict:
    """按白名单批量触发；单条失败不伪装成功，全部跳过时 skipped=true。"""
    names = parse_targets(targets)
    items = [
        dispatch(owner, repo, name, inputs=inputs, send=send, http_fn=http_fn,
                 token=token, environ=environ, api_base=api_base)
        for name in names
    ]
    return {
        "stage": STAGE,
        "ok": all(item["ok"] for item in items),
        "sent": any(item["sent"] for item in items),
        "skipped": all(item["skipped"] for item in items),
        "targets": names,
        "items": items,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="触发 GitHub Actions workflow_dispatch（默认 dry-run）")
    parser.add_argument("--owner", default="yxtcfw", help="仓库 Owner")
    parser.add_argument("--repo", default="kaka", help="仓库名")
    parser.add_argument("--workflow", default=None, help="单条工作流文件名（如 pipeline-weekly.yml）")
    parser.add_argument("--targets", default=None,
                        help="批量工作流文件名，逗号/空白分隔；留空=4 条默认工作流")
    parser.add_argument("--input", action="append", default=[], metavar="K=V", help="dispatch 输入，可重复")
    parser.add_argument("--send", action="store_true", help="真实发送（默认 dry-run 零网络）")
    parser.add_argument("--api-base", default=None, help="API 基址（默认 api.github.com）")
    args = parser.parse_args(argv)

    inputs: dict[str, str] = {}
    for item in args.input:
        if "=" in item:
            key, value = item.split("=", 1)
            inputs[key.strip()] = value.strip()

    if args.workflow:
        report = dispatch(args.owner, args.repo, args.workflow, inputs=inputs,
                          send=args.send, api_base=args.api_base)
    else:
        try:
            report = dispatch_batch(args.owner, args.repo, args.targets, inputs=inputs,
                                    send=args.send, api_base=args.api_base)
        except ValueError as exc:
            print(json.dumps({"stage": STAGE, "ok": False, "reason": str(exc)},
                             ensure_ascii=False, indent=2))
            return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] or report["skipped"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
