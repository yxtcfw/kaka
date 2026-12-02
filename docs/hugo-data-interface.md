# Hugo 数据接口约定（N2 已落地）

## 状态

Hugo 构建骨架已落地：`hugo.toml`、布局模板、静态 CSS、`scripts/build_site.py` 与
`.github/workflows/site-deploy.yml`。**Hugo 只读 `data/*.json`，不生成、不回写**；
Python 构建入口负责把数据转成 `content/generated/` 下的临时内容页，再调用 Hugo 渲染。
不符合条件的步骤跳过，不伪造页面。

## 纪律

1. **数据只读**：Hugo 不写 `data/`，不触发建树/创作；构建入口也只写 `content/generated/`
   与 `public/`，不触碰人工内容。
2. **稳定 ID 即分类标识**：树节点 `id`（`n1`、`auto-<sha8>`）是稳定分类键，
   文章 `questionId` 用它归属；节点 ID 不得在构建期重算。
3. **构建与回写顺序**：固定流水线在回写前完成页面构建；回写成功后用内置 token 显式
   dispatch `site-build-check-and-deploy`（GITHUB_TOKEN 的 push 不会触发其他 workflow）。
4. **失败不伪装成功**：缺 `hugo.toml` / `data/tree.json` / Hugo 可执行文件，或 Hugo 退出码非 0，
   一律 `skipped=true` 或 `ok=false`，不产出假静态页。

## 数据契约

| 文件 | 必需 | 关键字段 | 用途 |
|---|---|---|---|
| `data/tree.json` | 是 | `schema=tree/v1`、`root`、`nodes[].id/label/topic/parent` | 分类导航；节点为空时渲染空分类页 |
| `data/articles.json` | 否 | `articles[].id/title/body/questionId/cardDesc/links/origin` | 生成文章页 `/articles/<id>/` |
| `data/navlinks.json` | 否 | `items[].navId/cardDesc/category/title/url/promoUrl/rel/hasContent` | 首页入口卡 + 出站出口；`description` 仅审核留档不上屏，`url/promoUrl` 是推广出口 |
| `data/nav-details.json` | 否 | `pages[].navId/title/body/intro/productId/source` | nav 详情页事实层；`body` 为官方转录原文，非空才建页 |
| `data/status.json` | 否 | `generatedAt/ok/stages[].stage/skipped/ok/reason` | 运行状态页 `/status/` |

## 生成流程（`scripts/build_site.py`）

```
python3 scripts/build_site.py --root . [--dry-run] [--out public] [--hugo-bin ...]
```

1. 检查 `hugo.toml` 与 `data/tree.json`，缺失即跳过。
2. 检查 Hugo 可执行文件（`--hugo-bin` 或 `PATH`），缺失即跳过；注入 runner 的单测路径除外。
3. `--dry-run` 只输出计划：不生成内容页、不执行 Hugo、零写盘。
4. 清空并重建 `content/generated/`：
   - 按 `articles.json` 写 `articles/<id>.md`（front matter 注入
     `title/layout/url/questionId/cardDesc/outbound/origin`，正文来自数据 `body`）；
   - 按 `navlinks.json` × `nav-details.json` 写 `nav/<navId>.md`：**仅当 nav-details 中该
     navId 有非空 `body` 才建页**；front matter 注入 `title/layout=nav/url/navId/outbound/
     rel/cardDesc/category`，`outbound = promoUrl or url`、`rel` 固定 `sponsored nofollow
     noopener`；`body` 为官方转录原文不截断、不调模型；`intro` 结构化段落在 Python 侧渲染为
     正文顶部 `### 小标题` 段（不进 front matter）。报告回显 `generatedNavPages` 与
     `navPagesSkipped`。
   - 有 `status.json` 时写 `status/_index.md`。
5. 执行 `hugo --minify --destination <out>`，报告回显退出码与 stdout/stderr 尾部。

生成页的 front matter 全部由脚本注入；模型不得产出 id / 署名 / URL。

### nav 出口两类分流（首页模板）

首页对每条 nav 交叉查 `nav-details.pages`：有正文 → 卡片标题链到 `/nav/<navId>/` 详情页；
无正文但有出口 → 直跳 `promoUrl/url`（`rel=sponsored nofollow noopener`）；
两者皆无 → 纯文本卡。无正文的 nav **不生成空壳详情页**，与旧仓批次 T 定调一致。
`content/generated/` 与 `public/` 均在 `.gitignore`，不进 git。

## 前端跳过条件

- 无 `data/tree.json` → 构建跳过，不渲染分类导航。
- 无 `data/articles.json` → 不生成文章页，首页不列文章，不报错。
- 无 `data/navlinks.json` 或 `data/nav-details.json` → 不生成 nav 详情页，首页卡片退化为出口直跳或纯文本，不报错。
- nav 有卡片但无 `body` → 不生成详情页，首页直跳推广链接；有 `body` 但无 `promoUrl/url` → 生成详情页、文末无出站口。
- 无 `data/status.json` → 不生成状态页，`/status/` 保留骨架提示「尚无运行状态数据」。
- 文章缺 `questionId` 或 `questionId` 不在树中 → 仍生成文章页，但分类标记为原值，不回写树。

## 与产线的连接点

- `scripts/tree/cli.py` 产出合规 `tree/v1`；`scripts/articles/cli.py` 产出 `articles.json`。
- 两者都不调用 Hugo；Hugo 构建由主 push 的 workflow 单独执行。
- 构建报告统一带 `{stage, skipped, ok, reason}`；可写入 `data/status.json` 供状态页展示。
