# 全链编排与可观测（N3）

## 入口

```bash
python3 scripts/orchestrate.py --root .                 # 默认 dry-run：零写盘、零网络、零模型
python3 scripts/orchestrate.py --root . --apply         # 实际写 data/reports
python3 scripts/orchestrate.py --root . --apply --network --provider openrouter
python3 scripts/orchestrate.py --root . --only collect,metrics,tree
```

## 阶段顺序

`collect → metrics → tree → articles → build`

- `collect`：联想词采集；`--network` 才经 guard 发真实请求，默认只注入/跳过。
- `metrics`：搜索引擎回流；`--network` 才走 Bing/GSC，否则 site-estimate 兜底且标 `estimated=true`。
- `tree`：`grow`（`--apply` 才写树）与 `prune`（永不写树）串跑；回流 doc 内存传递，不二次读盘。
- `articles`：nav 事实层闸→人工稿保护→命题卡→nav 详情页选料→模型草稿→质量门禁；失败跳过留旧文。
  创作输入为内容树上下文 + nav 详情页事实层 + prompt 风格；事实只来自 nav 详情页，
  不存在信源集合与分级。调研由 prompt 声明：模型若自身具备检索能力可自行补充背景与结构，
  不具备则跳过，不落盘、不进事实层、不产数字、不伪造来源（报告标记 `researchMode=prompt-declared`）。
- `build`：Python 生成 `content/generated/` 临时页，Hugo 只读渲染，不回写 data。

`--network` 只对 `collect` 与 `metrics` 生效（经 guard 真实请求）；文章阶段无联网取数步骤。

任何阶段不满足条件都 `skipped=true` 并给出 reason；阶段异常被捕获为 `ok=false`，不中断后续阶段，
但整套状态最终 `ok=false`。**跳过不算失败，失败不伪装成功。**

## 状态报告

非 dry-run 时写两处（内容相同）：

- `data/status.json`：供 Hugo 状态页 `/status/` 渲染。
- `reports/orchestrate.json`：运行留档。

契约：

```json
{
  "schema": "status/v1",
  "stage": "orchestrate",
  "generatedAt": "...",
  "dryRun": false,
  "network": true,
  "provider": "openrouter",
  "ok": true,
  "stages": [
    {"stage": "collect", "skipped": false, "ok": true, "reason": "done", "counts": {"signals": 18, "added": 18}}
  ]
}
```

## 云端接线

`.github/workflows/pipeline-weekly.yml` 每日 UTC 01:17 跑一次固定流水线，顺序为采集联想词 → 回流曝光 → 修改内容树 → AI 创作 → 页面构建 → 回写；采集与回流固定 `--network`，密钥从 secrets 注入为环境变量。回写成功后用内置 token 显式 dispatch `site-deploy` 完成构建部署（GITHUB_TOKEN 的 push 不会触发其他 workflow）；人工 push 仍由用户执行。
