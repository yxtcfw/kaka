# 模块索引

`SKILL.md` 只保留决策树、安全规则与入口命令。本文件是各模块的完整清单，按需查阅即可；修改任何模块时同步更新对应条目。

路径均相对 skill 根目录（`~/.workbuddy/skills/autoskill/`）。

## 技能层

- `scripts/selftest.py`：安装后自检 40 项（骨架完整性、导入、契约字段、跳过语义、dry-run 零写盘、防风控、联想词三平台注册与新端点解析、四条回写工作流串行化、内容树门禁、metrics 降级/脱敏/estimated 门禁、workflow secrets 与 skip-ci 接线、模型供应商/白名单/adapter 回退/grow `--provider` 接线、articles nav 事实层/质量门禁/人工稿保护、N6 调研 prompt 声明与模块移除、Hugo 数据只读与跳过语义、nav 详情页生成、dispatch env/白名单、部署有限重试、门禁就绪报告、有 Hugo 时的真实构建，全链 dry-run 与状态落盘），输出 JSON。

## 骨架

- `assets/repo/`：可复制的站点骨架（含采集、内容树维护、文章创作、Hugo 构建、周/日 workflow、单测）。生成后的实例仓脱离本技能自行运行。

## 采集

- `assets/repo/scripts/collect.py`：多平台联想词采集入口（`--dry-run` / `--network` / `--platforms` / `--seeds` / `--out`）。
- `assets/repo/scripts/collectors/`：平台适配器（百度/必应/360/搜狗/Google/淘宝），`base.py` 定义注入契约，`__init__.py` 为工厂。Bing 主端点 `api.bing.com/qsonhs.aspx`（解析 `AS.Results[*].Suggests[*].Txt`，旧 HTML 解析作回退）；360 主端点 `sug.so.360.cn/suggest`（`result[*].word`）；淘宝 `suggest.taobao.com/sug`（`result[*][0]`）。Google/搜狗国内多不可达，默认关闭或仅错误分类。
- `assets/repo/scripts/collectors/guard.py`：采集防风控（限速/抖动/退避/重试/robots/统计），默认拒绝联网，仅 `--network` 经它发真实请求。

## 内容树

- `assets/repo/scripts/tree/`：内容树模块——`schema.py`（tree/v1）、`store.py`（原子写/快照/state）、`curate.py`（规则建树）、`grow.py`（阈值+提案）、`cluster.py`（轻量聚类）、`stats.py`（门禁统计）、`prune.py`（回流修剪）、`cadence.py`（节奏兜底）、`cli.py`（统一入口）。
- `assets/repo/scripts/tree/cli.py`：`python3 scripts/tree/cli.py <curate|grow|metrics|prune|cadence|metrics+prune> [--dry-run] [--apply] [--force] [--network] [--provider ...] [--root ...]`；`--provider` 仅对 grow 生效（mock/openrouter/deepseek/dashscope），默认零模型。

## 内容树 ↔ nav 关联（A 类，skill 协助）

- `docs/nav-association.md`：关联触发时机（首次建树/本地维护/nav 变更）、初稿-审阅-落盘五步流程、slug 字段约定、与选题模块接口；不进流水线、不调模型、人工确认才写 nav 的 `tags`。

## 搜索引擎回流

- `assets/repo/scripts/metrics/`：搜索引擎回流模块——`provider.py`（取数+降级链）、`bing.py`（Bing Webmaster JSON 真回流）、`site_estimate.py`（`site:` 兜底）、`gsc.py`（接口位）、`static.py`（注入数据）、`normalize.py`（契约/归一化/脱敏）、`store.py`（明细+脱敏摘要）、`net.py`（`--network` 真实请求工厂）。key 统一读 `os.environ`。

## 模型调用

- `assets/repo/scripts/models/`：模型调用模块——`base.py`（契约/供应商注册/指纹）、`openai_compat.py`（OpenAI 兼容 `/chat/completions`）、`openrouter.py`（free 主选）、`deepseek.py`、`dashscope.py`（备用）、`mock.py`（零网络确定性）、`keypad.py`（多 key 轮换/8 位指纹/15min 冷却/跨供应商降级）、`prompts.py`（提案 prompt）、`adapter.py`（字段白名单+缺 key 回退本地提案）。模型只做树提案与文章表达，不写 id/署名/URL；文章 prompt 见 `articles/writer.py`。

## 文章创作

- `assets/repo/scripts/articles/`：文章创作模块——`facts.py`（nav 详情页 Fact Sheet/选料/素材包，无信源分级）、`briefs.py`（命题卡，树给问题不写数字）、`quality.py`（信息密度/数字对齐/判断句门禁，无 L3 分级）、`writer.py`（调研声明 prompt 与字段白名单）、`run.py`（nav 事实层闸→人工稿保护→命题卡→选料→门禁→写盘）、`cli.py`（仅 `write` 子命令）。
- `assets/repo/scripts/articles/cli.py`：`python3 scripts/articles/cli.py write [--dry-run] [--provider ...] [--limit N] [--root ...]`；无 nav 详情页正文时零模型调用；无联网取数阶段。

## 构建与部署

- `assets/repo/hugo.toml`、`layouts/`、`static/css/site.css`：Hugo 骨架（首页/分类页/文章页/状态页 + 零客户端 JS 样式）；`baseURL` 等 A 类参数留实例仓人工填写。
- `assets/repo/scripts/build_site.py`：`python3 scripts/build_site.py [--dry-run] [--out public] [--hugo-bin ...]`；Python 从 `data/*.json` 生成 `content/generated/` 临时页（文章页 + 品类产出），再调 Hugo 渲染；Hugo 只读、不回写，失败不伪装成功。通用层只负责文章页/列表/JSON-LD/SEO/分类/状态；nav 卡片/详情页、榜单/专题、地区页由 `vertical` 包装配。
- `assets/repo/scripts/catalog/`：数据源适配器包（`base.py` 的 `CatalogSource` 契约 + `registry.py` 注册表 + `flowcard.py` 示例源）。换品类/平台 = 新增 `catalog/<adapter>.py` + 在 `config/catalog-sources.json` 注册；`sync_catalog.py` 只认契约、零改动。`api_nav.py`/`product_detail.py` 保留为薄兼容层。
- `assets/repo/scripts/vertical/`：品类产出包（`base.py` 的 `Vertical` 契约 + `registry.py` 注册表 + `flowcard.py` 示例品类）。换品类 = 新增 `vertical/<adapter>.py` + 在 `config/vertical.json` 注册；`build_site.py` 只认契约、零改动。未配置品类时安全降级：只产文章页，不生成空壳 nav/地区页。
- `assets/repo/docs/hugo-data-interface.md`：Hugo 只读数据接口约定与生成流程。
- `assets/repo/.github/workflows/site-deploy.yml`：build-check + Pages deploy 模板；deploy 瞬时失败仅重试一次、双失败显式报错，build-check 仍是硬门禁；开放 `workflow_dispatch` 且 deploy 任务放行该事件，由固定流水线显式触发。

## 定时任务

- `assets/repo/.github/workflows/pipeline-weekly.yml`：唯一固定流水线；每日 UTC 01:17 顺序执行采集联想词 → 回流曝光 → 修改内容树 → AI 创作 → 页面构建 → 回写；采集/回流固定 `--network`，密钥由 secrets 注入，回写成功后用内置 token 显式 dispatch `site-deploy.yml` 触发部署。
- `assets/repo/.github/workflows/manual-dispatch.yml`：手动触发固定流水线；用 Actions 内置 `GITHUB_TOKEN`（`actions: write`），不需要个人 PAT；白名单在 `dispatch.py`。

## 运维

- `assets/repo/scripts/dispatch.py`：`python3 scripts/dispatch.py --targets <yml,...> [--send]`；默认零网络 dry-run，token 只读 env、报告只露 8 位指纹、错误脱敏，`--send` 才真触发，白名单外目标直接拒绝。
- `assets/repo/scripts/readiness.py`：`python3 scripts/readiness.py --root . [--write]`；只读复用 grow 阈值输出 `readiness/v1`，每道门禁给 `current/threshold/gap/owner/action`，默认零写盘，`--write` 才落 `reports/readiness.json`。

## 编排

- `assets/repo/scripts/orchestrate.py`：`python3 scripts/orchestrate.py [--apply] [--network] [--provider ...] [--only ...]`；串跑采集→回流→树→文章→构建，产出 `status/v1`；默认 dry-run 零写盘。
- `assets/repo/docs/orchestration.md`：全链阶段顺序、状态契约与云端接线说明。

## 配置

- `assets/repo/config/`：A 类规则空骨架（`suggest.json` / `curated-tree.json` / `signals-tree.json` / `prune.json` / `tree-cadence.json` / `metrics.json` / `model.config.json` / `fact-sheet.json` / `article-rules.json` / `article-prompts.json` / `article-briefs.json` / `content-quality.json`），阈值与映射留人工审阅，不含任何 key；模型 key 由 secrets / 环境变量注入。

- 建站引导清单（5 类必要数据/内容、建议默认值、写入路径）见 `assets/repo/docs/site-onboarding.md`。

## 测试

- `assets/repo/tests/`：注入式单测（`test_collect` / `test_guard` / `test_tree_curate` / `test_tree_grow` / `test_tree_maintenance` / `test_metrics` / `test_metrics_consumer` / `test_models` / `test_model_grow_adapter` / `test_articles` / `test_build_site` / `test_dispatch` / `test_readiness` / `test_orchestrate`），零真实网络、零写真实仓库。
