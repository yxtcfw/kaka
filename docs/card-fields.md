# navlinks 卡片数据契约（v3 · 六字段极简版）

## 概览

卡片展示数据全部来自 `data/navlinks.json` 的 `items`。每条只保留六个字段，Hugo 模板直接遍历 `tags` 数组渲染，**有值显示、无值隐藏**。旧的 `card-fields.json` 槽位契约已删除。

## 字段定义

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `navId` | 是 | 唯一标识，决定详情页路径 `/nav/<navId>/` |
| `title` | 是 | 商品/资源/作品名称（卡片标题） |
| `summary` | 否 | 一句话简介；无值整段隐藏 |
| `url` | 否 | 外部链接；**仅当该 nav 无正文时**整卡跳此地址（带 `sponsored nofollow noopener`） |
| `image` | 否 | 图片路径；无值走纯文字卡，不占位 |
| `tags` | 否 | 字符串数组，按序渲染为标签 |

## tags 约定

- `tags[0]` 为**主分类**：首页与分类页据此分组（chips 与锚点）
- `topic:<slug>` 为**树节点机器标签**：渲染时转为中文显示，同时供选题模块按 slug 匹配；映射表在 `hugo.toml` 的 `[params.topicLabels]`：
  - `topic:operators` → 运营商
  - `topic:entry` → 办理入口
  - `topic:pricing` → 资费套餐
- 其余元素原样显示，建议把价格、规格、评分等写成人类可读字符串（如 `29元/月`、`192G通用`、`评分4.8`）

## 正文分流

卡片是否可点击进入 `/nav/<navId>/` 由 `data/nav-details.json` 决定：

- 有非空 `body` → 整卡链接到详情页，外部 `url` 只在详情页作为唯一出站口出现
- 无正文 → 整卡链接到 `url`（若有），保留安全 `rel`
- 两者都无 → 渲染为不可点击的 `<div>`

## 四类站点填法示例

导航站：

```json
{"navId":"figma","title":"Figma","summary":"多人协作设计工具","url":"https://figma.com","tags":["设计工具","topic:entry","设计","原型"]}
```

电商站：

```json
{"navId":"lamp","title":"列柱台灯","summary":"石材 · 350ml","url":"https://shop.example/1","image":"/img/lamp.webp","tags":["灯具","topic:pricing","299元","Sale","评分4.8"]}
```

资源站：

```json
{"navId":"dataset","title":"公开数据集","url":"https://res.example/2","tags":["数据集","topic:entry","CSV","12MB","许可CC-BY","某机构"]}
```

作品站：

```json
{"navId":"portfolio","title":"作品站","summary":"一句话成果","url":"https://prj.example/3","image":"/img/prj.webp","tags":["Web","topic:pricing","React","TypeScript","2025","已完成"]}
```

## 与产线的关系

`navlinks.json` 同时是采集、详情页抓取、选题、事实核对的输入。字段变更后各脚本从新结构恢复所需信息：

- `productId` → 从 `url` 的 `pro` 查询参数解析（采集去重同此）
- `category` → `tags[0]`
- `nodeTags` → `tags` 中的 `topic:` 元素
- `specs` → `tags` 中的规格字符串（事实核对改为从标签文本提取数字）
