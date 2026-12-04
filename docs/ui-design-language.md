# UI 设计语言（v2 · 2026-12-01）

> 这份文档是**判据**，不是风格建议。新增页面、改版、二开插件都按这里写；
> 代码里的唯一实现是 `frontend/src/components/ui/`，配色 token 在
> `frontend/src/index.css`，Tailwind 映射在 `frontend/tailwind.config.ts`。

## 0. 为什么要有这一版

2026-11 新增的九个页面（`/battle` `/shortline-radar` `/handbook` `/common-sense`
`/decisions` `/case-lab` `/library` `/chip` `/narrative`）各自解决了一个真问题，
但每个页面都顺手发明了一套视觉：

| 维度 | 改版前实际存在的做法 | 后果 |
| --- | --- | --- |
| 页标题 | 20px 渐变 / 30px 无渐变 / 34px 大标题 | 换页时以为自己换了产品 |
| 视图切换 | 描边药丸、实心药丸、下划线、两行下划线、卷/节双层 | 点一下是换页还是筛选，只能靠试 |
| 字号 | 8.5 / 9 / 9.5 / 10 / 10.5 / 11 / 11.5 / 12 / 12.5 / 13 / 13.5 / 14 / 15 / 17 / 18 / 22 / 30 / 34 | 没有层级，只有噪声 |
| 状态色 | accent / 原生 blue / emerald / rose / violet / amber / orange / purple / cyan / zinc | 同一种"注意"有五种颜色，且深色主题下对比度不足 |
| 容器 | 卡片套卡片、虚线框、无边卡片、hairline 区块 | 层级越加越多，边界反而消失 |
| 宽度 | 1080 / 1180 / 1400 / 全宽 / 居中 44em | 横向跳动，视觉重心左右漂 |

v2 的目标不是"更好看"，而是让**换页不重新对焦**：同一套外壳、同一套刻度、
同一套语义色；页面之间只差内容密度。

## 1. 三条不可破的原则

1. **一页最多一层带边框的容器。** 卡片里面只能是 hairline 或留白，不能再套卡片。
   需要分区时用 `SectionHeading`（一条线）而不是 `Panel`。
2. **颜色是语义，不是装饰。** 蓝 = 可交互/当前/达标；琥珀 = 数据陈旧/未证伪；
   红 = 阻断/证伪；红涨绿跌**只给价格**。类别互斥（主场/标签/口径组）才用 `cat1–6`。
3. **数字一律等宽 + tabular-nums。** 价格、比例、bp、t 值、日期、代码都是数字；
   它们对齐才可比。文字用比例字，数字用 `font-mono`。

## 2. Token

### 2.1 表面与边框（`index.css`）

| token | 用途 |
| --- | --- |
| `bg-base` | 页面底色 |
| `bg-surface` | 卡片/面板（按需 `/70`、`/80` 做淡淡的分层，不叠加阴影） |
| `bg-elevated` | hover、输入框底、表格斑马 |
| `border-border` | 所有分隔线（1px）。层级靠线，不靠阴影 |

阴影只出现在浮层（Dialog/Toast/Popover）。桌面看板不要用卡片投影做层次——
深色主题下阴影不可见，等于白写。

### 2.2 语义色

`accent`（电光蓝，可交互/达标）、`warning`（陈旧/未证伪）、`danger`（阻断/证伪）、
`bull` / `bear`（仅价格）、`cat1–cat6`（分类，不表达好坏）。

**禁用**：`text-red-600`、`bg-emerald-500/10` 这类原生调色板。深色主题下它们
不跟随 token，且会与涨跌红绿抢同一套视觉语言。需要新语义时先加 token。

### 2.3 字号（只有六档）

| 档 | 用途 |
| --- | --- |
| 22 | hero 数字/判定（一页最多一个） |
| 18 | 页标题（`PageHeader`，唯一来源） |
| 14 | 节标题、卡片主标题 |
| 13 | 正文（密集页 12.5–13，长文 14 + `tf-prose`） |
| 11 | 辅助说明、表格单元 |
| 10 | 标签、元信息、口径（必须带 `tracking`） |

不再出现 `.5` 字号。它不构成层级，只构成噪声。

### 2.4 圆角与节奏

`rounded-card`(8) / `rounded-btn`(6) / `rounded-chip`(4) / `rounded-dialog`(12)。
垂直节奏：页头 44–56px、控制条 34–40px、区块间距 24–40px、卡片内边距 12px。

## 3. 外壳：`PageFrame`

```tsx
<PageFrame
  title="博弈链路"
  eyebrow="博弈链路 · 谁在对面 · 他的约束有多硬"   // 10px，归属/频率
  subtitle="同一根 K 线，六种钱读出六种意思。"      // 10px，一句话
  meta={<><span className="font-mono">榜单 2026-11-30</span> …</>}
  actions={<Button icon={RefreshCw} variant="outline">刷新</Button>}
  tabs={<Tabs items={…} value={…} onChange={…} />}
  width="wide"        // full 看板 | wide 卡片/表格 | reading 长文
  sticky              // 多视图长页
>
  …
</PageFrame>
```

三种宽度是三种**信息密度**，不是三种风格：

- `full`：博弈链路、决策账本——表格优先，横向铺满。
- `wide`（默认）：操盘档案、机会雷达——卡片网格。
- `reading`：策略图书馆、筹码、叙事——正文 68ch，左侧目录或右侧读数栏。

页头高度必须稳定：副标题默认单行截断（`truncate`），长文页显式传 `wrapSubtitle`。
否则下方密集表格会随标题换行上下跳。

窄屏（<768px）时页头整体 `flex-wrap`：左列有 `min-w-[15rem]` 兜底，右侧控件（日期框/刷新）
整行落到标题下方，而不是把标题压成 `短…`。`inset="sm"` 时左内边距走 `pl-12 md:px-4`，
给左上角那枚 fixed 菜单按钮（`left-3 top-3`）让位。

## 4. 组件（`components/ui`）

| 组件 | 何时用 | 何时不要用 |
| --- | --- | --- |
| `Tabs` | 同一页的另一面（视图切换） | 过滤、排序、单次动作 |
| `Segmented` | 2–5 项互斥筛选 | 超过 5 项（改 Tabs 或下拉） |
| `Panel` | 一个可独立命名/操作的对象 | 只是分组（用 `SectionHeading`） |
| `SectionHeading` | 文章的一节 | 卡片内部（用 `SubHeading`） |
| `Stat` / `StatStrip` | 截面读数，横向可比 | 单个数字（直接写） |
| `Figure`（`pages/structural-edge/ui.tsx`） | 卡片内的几项属性：候选卡的波动分位、持仓卡的买入价/现价/浮盈 | 一排要横向比较的截面（用 `Stat`） |
| `Badge` / `CatBadge` | 状态/类别，去掉颜色会失去意义 | 纯装饰色块 |
| `Callout` | 边界、口径、风险提示 | 普通段落 |
| `Prose` | 长文正文（`tf-prose`） | 看板页 |
| `ReaderLayout` | 正文 + 右侧读数栏（`RailBlock`），栏位 `top = --tf-header-h + 16` | 需要整表铺开的页面 |

`Tabs` 的键盘行为（←/→/Home/End）与 `role=tab`/`aria-controls` 是契约，
`idPrefix` 生成 `xxx-tab-*` / `xxx-panel-*`，面板常驻 DOM 用 `hidden` 切换。

## 5. 落地检查表（改样式前逐条过）

- [ ] 页头用 `PageFrame`/`PageHeader`，没有第二个 `text-[30px]` 标题。
- [ ] 视图切换用 `Tabs`，不是自绘药丸。
- [ ] 没有 8.5/9.5/10.5/11.5/12.5/13.5 字号；没有 `text-red-600` 这类原生色。
- [ ] 卡片只有一层边框；卡片内分区用 hairline。
- [ ] 所有数字是 `font-mono tabular-nums`；涨跌只有 `bull`/`bear`。
- [ ] 深色主题下：正文 ≥ 4.5:1，辅助文字 ≥ 3:1，无纯黑背景上的纯白大色块。
- [ ] 宽度：`full/wide/reading` 三选一，没有页内再套 `max-w`。
- [ ] 长页吸顶后，`scroll-mt` 与锚点仍然有效（目录/深链）。

## 6. 图标

侧栏图标只有一套：`components/BrandIcons.tsx`（24 网格 / 2px 等宽 / butt 笔帽 /
miter 转角 / 方括号与 K 线 DNA）。**不再从 lucide 引图标进侧栏**——lucide 是 1.5px
圆头，缩到 14px 时与自绘图标差半档字重，整列看上去像两套图标拼在一起。
缺哪个页面就按同一网格画一个，别临时借一个 lucide。

页面内的小图标（按钮、卡片标题）仍用 lucide：它们不参与侧栏对齐，混排也看不出来。

语义约定（新增页面请沿用已占用的语义，不要重复）：

| 图标 | 语义 | 用在 |
| --- | --- | --- |
| 取景角 + 内容 | 「锁定一个对象」 | 个股分析 / 监控 / 异动 |
| 阶梯 | 逐级抬升 | 连板梯队 |
| 标签 | 分类集合 | 概念板块 |
| 立柱 | 分组统计 | 行业板块 |
| 准星 | 扫描与筛选 | 机会雷达 |
| 书架 | 冻结的结论 | 策略图书馆 |
| 筹码堆 + 线 | 约束与平仓线 | 筹码 |
| 日历 | 每日留档 | 叙事账本 |
| 闪电 | 一次进出 | 短线雷达 |

## 7. 长文页的右侧读数栏

`/chip`、`/narrative` 这类「读」的页面用 `ReaderLayout`：正文 ≤ 840px，右侧
248px 读数栏吸顶。

- 栏里只放**读者读到一半会想确认的东西**：当前判定、数据日、样本、口径、数据源时效。
  正文里已经展开的论证不要搬进来。
- 吸顶位置由 `PageFrame` 量出头部高度写进 `--tf-header-h`，`ReaderLayout` 用
  `calc(var(--tf-header-h) + 16px)`；**不要写死 104px**——副标题换行或带 tab 条时
  写死会让栏被页头压住。
- 栏在 `xl` 以下落到正文之后（`border-t` 分隔），不做抽屉：它承载的是「复核用的元信息」，
  窄屏上读者先读结论、再核对时效，顺序与宽屏一致。

## 8. 自管滚动容器的页面（不要套 PageFrame）

有几页是「页头固定 + 表体自己滚」：`flex h-full flex-col` 里嵌 `overflow-y-auto`。
这类页面**不要**换成 `PageFrame`——外壳自带 `min-h-full` + 内边距，套进去会出现
双滚动条与高度塌陷。统一的是 `PageHeader`（本来同一个组件）+ eyebrow + 按钮与色板，
视觉等价，行为不变。

已适用：abnormal / financials / lots / monitor / paper / review / signals（limit-ladder 同）。

## 9. 分页面的既定选择（不要重做）

- `/library`：左目录 176px + 正文 720px；节标题的 hairline 与正文同宽。
- `/chip`：卷（下划线）+ 节（chip）两级导航；正文 980px；结论带用 `border-y`。
- `/narrative`：单列 980px；归档折叠不占首屏。
- `/handbook`：判定 hero 22px；候选卡 2/3/4 列自适应；参考区默认折叠。账户区（明日待办）
  读数走 `StatStrip` 的 18px 刻度；持仓是一张卡一只（与候选卡同一份 `Figure`），卡上带
  **20 日持有期时钟**（`hold/held/remaining` 由引擎给，页面不自己数交易日）；容量用
  **六格**表达：一格一仓、按金额填充 `min(1, 市值 ÷ 每格)`，格数只认快照的 `meta.slots`。
  不要再给三腿另画一条比例条——同一件事两种刻度并存，读者只会在两条之间找差异。
- `/battle`：页内三块（扫描 / 判定 / 实例）用 `SectionHead`（标题+hairline+口径）。
- `/decisions`：门禁横幅用 `Callout` 语义色；四张判据卡等宽。
- `/case-lab`：回看窗口用 `Segmented`；表格首列粘左。
- `/shortline-radar`：战场是**有序榜单**，不是互斥类别 —— 排名用序号，不用 `cat*` 上色；
  只有涨跌/净买走 `bull`/`bear`，连板高度用 `warning`/`danger` 表示风险递增。
  一条战场是一张卡：头部（序号/题材/别名/分层/最高板）→ 板高分布 + 首封时间带 → 三行角色
  （龙头/先锋/中军，名字列与名单同宽）→ 成交额与游资 → 展开才是名单。两个形状都是
  **已有字段的另一种读法**（`members[].boards`、`members[].first_seal`），不引入评分；
  首封带按**交易分钟**投影，午休 0 宽，缺时间不画点。首屏是「左判定 + 右买点卡」两栏，
  因为「钱在哪」与「能不能动手」是两个问题，买点不属于页脚。
