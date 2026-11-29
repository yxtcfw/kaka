# 内容树 ↔ nav 关联（A 类人工决策，skill 协助）

关联决定“每个内容树节点用哪些 nav 详情页作为事实层素材”，属 A 类决策。
**不进云端流水线**：流水线只读已关联好的 `nodeTags` 选题，不自动关联、不自动改 nav。

## 触发时机

只在以下三种人工时机执行（助手主动提示用户）：

1. **首次建树后**：内容树节点确定、slug 已写入 `data/tree.json`。
2. **本地维护时**：用户要求梳理/调整树↔nav 对应关系。
3. **nav 添加或修改后**：`data/navlinks.json` 有新增/删除/改字段。

## 前置条件

- `data/tree.json` 每个节点有稳定 `slug`（如 `topic:operators`）——slug 不随树重建变化，不用 `auto-*` 节点 id。
- `data/navlinks.json` 每条 nav 有 `navId`/`title`/`cardDesc`/`category`/`specs`。
- `data/nav-details.json` 的 `pages[].body` 是唯一事实层，关联只决定“取哪些页”，不产数字。

## 执行流程（五步）

1. **读取**：助手读取树节点（label/topic/slug）+ nav 精简卡（title/cardDesc/category/specs/地域与年龄限制）。
2. **判断**：按节点语义挑选相关 nav，每节点给 4–5 条候选（选题时取前 3）；判断依据是客观字段，不用会全量命中的泛词（如“办理/套餐”在每张卡正文都出现时不可作区分）。
3. **初稿**：输出「节点 slug → navId 列表 + 一句理由」的 Markdown 报告，写到 `outputs/nav-tree-association-*.md`，**此时不改 `navlinks.json`**。
4. **审阅**：用户确认或调整（增删/替换 navId）。未确认前不得落盘。
5. **落盘**：确认后写入 `data/navlinks.json` 对应 nav 的 `nodeTags`（slug 数组）；一条 nav 可挂多个 slug；写后校验每个 slug 至少 3 条、无孤立 slug。

## 字段约定

- 树节点：`"slug": "topic:operators"`（稳定、可跨主题复用命名，如 `topic:entry` / `topic:pricing`）。
- nav：`"nodeTags": ["topic:operators", "topic:entry"]`（slug 数组，可多值）。
- 人工值优先：用户可直接编辑 `nodeTags`，下次关联只补不覆盖用户已写的标签。

## 纪律

- 关联初稿必须用户审阅确认后才落盘，助手不得自行决定 A 类关联。
- 不调模型做关联（零成本、可审计）；判断依据与理由写入报告留痕。
- 不伪造 navId；引用的 navId 必须在 `navlinks.json` 中存在。
- slug 稳定，不用会随 `grow` 重建变化的节点 id。
- 关联结果只影响“选题取哪 3 篇 nav”，不改事实层内容、不放宽质量门禁。

## 与选题模块的接口

选题模块按当前选题节点的 `slug`，从 `nodeTags` 命中该 slug 的 nav 中取前 3 篇（模式见 `config/selection.json`：`top3` 稳定排序 / `sequential` 轮转游标），事实层只来自这 3 篇。
