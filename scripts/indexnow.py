"""IndexNow 通知脚本：默认零网络、零写盘；仅显式开关才写 key 文件或提交 URL。

契约：
- key 优先从环境变量读取（默认 INDEXNOW_KEY），可回退到 A 类配置里的 key（实例仓已授权公开托管）；不出现在日志。
- --write-key 时把公开验证文件写到输出目录根：public/<key>.txt。
- --send 时才 POST 到 https://api.indexnow.org/indexnow。
- URL 来源为构建产物 public/sitemap.xml，不依赖采集器或人工清单。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

SCRIPTS = Path(__file__).resolve().parent
DEFAULT_CONFIG: dict[str, Any] = {
    "schema": "indexnow/v1",
    "enabled": True,
    "endpoint": "https://api.indexnow.org/indexnow",
    "sitemap": "public/sitemap.xml",
    "outDir": "public",
    "keyEnv": "INDEXNOW_KEY",
    "keyFileRoot": True,
    "submitAllOnDeploy": True,
    "maxUrls": 10000,
}
KEY_RE = re.compile(r"^[A-Za-z0-9-]{8,128}$")
HTTP_FN = Callable[[str, bytes, dict[str, str], int], tuple[int, str]]


def load_config(root: Path) -> dict[str, Any]:
    """读取 A 类配置；缺文件时用内置默认值，不伪造开关。"""
    cfg = dict(DEFAULT_CONFIG)
    path = Path(root) / "config" / "indexnow.json"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update(data)
        except (OSError, ValueError):
            pass
    return cfg


def validate_key(key: str) -> bool:
    return bool(key) and bool(KEY_RE.match(key))


def key_fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def redact(text: Any, key: str = "") -> str:
    value = str(text)
    return value.replace(key, "[REDACTED]") if key else value


def site_base_url(root: Path, cfg: dict[str, Any], override: str | None = None) -> str:
    if override:
        return override.rstrip("/") + "/"
    toml = Path(root) / "hugo.toml"
    if toml.is_file():
        for line in toml.read_text(encoding="utf-8").splitlines():
            match = re.match(r'\s*baseURL\s*=\s*["\']([^"\']+)["\']', line)
            if match:
                return match.group(1).rstrip("/") + "/"
    fallback = str(cfg.get("baseUrl") or "").strip()
    return fallback.rstrip("/") + "/" if fallback else ""


def read_sitemap_urls(path: Path) -> list[str]:
    """按文档顺序提取 <loc>，去重；兼容带命名空间的 sitemap。"""
    tree = ET.parse(path)
    urls: list[str] = []
    seen: set[str] = set()
    for elem in tree.iter():
        tag = elem.tag.rsplit("}", 1)[-1]
        if tag != "loc" or not elem.text:
            continue
        url = elem.text.strip()
        if url and url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def filter_urls(urls: list[str], host: str) -> tuple[list[str], int]:
    kept: list[str] = []
    foreign = 0
    for url in urls:
        parsed = urlparse(url)
        if parsed.scheme in ("http", "https") and parsed.netloc == host:
            kept.append(url)
        else:
            foreign += 1
    return kept, foreign


def build_payload(host: str, key: str, key_location: str, urls: list[str]) -> dict[str, Any]:
    return {
        "host": host,
        "key": key,
        "keyLocation": key_location,
        "urlList": list(urls),
    }


def write_key_file(out_dir: Path, key: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{key}.txt"
    path.write_text(key, encoding="utf-8")
    return path


def post_payload(
    endpoint: str,
    payload: dict[str, Any],
    http_fn: HTTP_FN | None = None,
    timeout: int = 20,
) -> tuple[int, str]:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if http_fn is not None:
        return http_fn(endpoint, data, headers, timeout)
    request = urllib.request.Request(endpoint, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return int(response.status), response.read().decode("utf-8", "ignore")


def run_indexnow(
    root: Path | str,
    *,
    write_key: bool = False,
    send: bool = False,
    sitemap: str | None = None,
    out: str | None = None,
    base_url: str | None = None,
    endpoint: str | None = None,
    http_fn: HTTP_FN | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    base = Path(root).resolve()
    environ: dict[str, str] = env if env is not None else dict(os.environ)
    cfg = load_config(base)
    report: dict[str, Any] = {
        "stage": "indexnow",
        "ok": False,
        "skipped": False,
        "dryRun": not send,
        "writeKey": write_key,
        "send": send,
        "reason": "",
    }

    if not bool(cfg.get("enabled", True)):
        report.update(ok=True, skipped=True, reason="disabled")
        return report

    key_env = str(cfg.get("keyEnv") or "INDEXNOW_KEY")
    key = str(environ.get(key_env) or cfg.get("key") or "").strip()
    if not key:
        report.update(ok=True, skipped=True, reason="missing_key")
        return report
    if not validate_key(key):
        report.update(ok=False, reason="invalid_key")
        return report
    report["keyFingerprint"] = key_fingerprint(key)

    site = site_base_url(base, cfg, base_url)
    if not site:
        report.update(ok=False, reason="missing_base_url")
        return report
    host = urlparse(site).netloc
    key_location = f"{site.rstrip('/')}/{key}.txt"

    if write_key:
        out_dir = base / str(out or cfg.get("outDir") or "public")
        key_path = write_key_file(out_dir, key)
        try:
            key_file = str(key_path.relative_to(base))
        except ValueError:
            key_file = str(key_path)
        report["keyFile"] = redact(key_file, key)

    sitemap_value = sitemap or str(cfg.get("sitemap") or "public/sitemap.xml")
    sitemap_path = Path(sitemap_value)
    if not sitemap_path.is_absolute():
        sitemap_path = base / sitemap_path
    if not sitemap_path.is_file():
        report.update(ok=True, skipped=True, reason="missing_sitemap")
        return report

    try:
        urls = read_sitemap_urls(sitemap_path)
    except ET.ParseError as exc:
        report.update(ok=False, reason="invalid_sitemap", error=redact(exc, key))
        return report

    max_urls = int(cfg.get("maxUrls") or 10000)
    if len(urls) > max_urls:
        report["truncated"] = len(urls) - max_urls
        urls = urls[:max_urls]
    urls, foreign = filter_urls(urls, host)
    report["foreignUrls"] = foreign
    if not urls:
        report.update(ok=True, skipped=True, reason="no_urls_for_host")
        return report

    payload = build_payload(host, key, key_location, urls)
    target = endpoint or str(cfg.get("endpoint") or DEFAULT_CONFIG["endpoint"])
    report.update({
        "host": host,
        "keyLocation": redact(key_location, key),
        "urlCount": len(urls),
        "endpoint": target,
    })

    if not send:
        report.update(ok=True, skipped=True, reason="dry_run")
        return report

    try:
        status, body = post_payload(target, payload, http_fn=http_fn)
    except Exception as exc:  # 网络异常不裸奔：错误脱敏后出报告
        report.update(ok=False, reason="network_error", error=redact(exc, key))
        return report
    report["status"] = int(status)
    report["responseTail"] = redact(str(body)[-200:], key)
    if int(status) in (200, 202):
        report.update(ok=True)
    else:
        report.update(ok=False, reason=f"http_{status}")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="IndexNow 通知（默认 dry-run，零网络）")
    parser.add_argument("--root", default=str(SCRIPTS.parent), help="仓库根目录")
    parser.add_argument("--sitemap", default=None, help="sitemap 路径（相对 root）")
    parser.add_argument("--out", default=None, help="构建输出目录（相对 root）")
    parser.add_argument("--base-url", default=None, help="覆盖 hugo.toml 的 baseURL")
    parser.add_argument("--endpoint", default=None, help="覆盖配置中的 IndexNow endpoint")
    parser.add_argument("--write-key", action="store_true", help="写 public/<key>.txt 公开验证文件")
    parser.add_argument("--send", action="store_true", help="真的 POST 提交；默认仅 dry-run")
    args = parser.parse_args(argv)

    report = run_indexnow(
        args.root,
        write_key=args.write_key,
        send=args.send,
        sitemap=args.sitemap,
        out=args.out,
        base_url=args.base_url,
        endpoint=args.endpoint,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report["ok"]:
        return 3 if report.get("send") else 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
