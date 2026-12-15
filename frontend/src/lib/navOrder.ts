/**
 * 内置 (核心) 导航页面的**唯一**清单 —— Layout 的 label/icon 表按本清单展开。
 *
 * 此前 Layout 里另有一份手写 nav 数组, 两处各记一份「有哪些内置页面」:
 * 新增 /decisions 时只改了一处, 于是它在 nav_order 里查不到序号 (Infinity),
 * 既排到 11 个扩展页之后, 也在「已保存排序」用户那里被 push 到末尾 ——
 * 页面能用, 但入口沉底。现在改为 Layout 从本清单派生, 少写一个就是类型错误。
 *
 * 顺序 = 侧栏默认顺序 (与迁移前一致)。
 */
export const CORE_NAV_PATHS = [
  '/', '/watchlist', '/screener', '/factors', '/backtest',
  '/regime', '/lifecycle', '/kline-patterns', '/indices', '/data', '/decisions',
  '/chip',
  // 2026-12-03 新增 /etf-intraday（行业 ETF 决策台）：
  // 同日归档 /handbook 与 /library，两者的核心功能并入此页（见下方 DEFAULT_NAV_PATHS 注释）。
  '/etf-intraday',
  // 2026-12-15 新增 /etf-signals（ETF 信号）：主题合成 K 线 × 小样本超额 × 历史基线分层
  // —— 与 /kline-patterns 同一套形态语言，但信号对象是 ETF 主题；紧随 ETF 决策台。
  '/etf-signals',
  // 2026-12-14 融合：/etf-lifecycle（ETF 生命周期，2026-12-12 新增）整页并入 /lifecycle
  // ——同一台五态机、同一套词汇，读者的问题是同一个（docs/lifecycle-fusion-plan-20261214.md）。
  // 侧栏只剩「生命周期」一项，旧路径在 router 里重定向。
  // 2026-12-08 新增 /ai-qa（问盘）：一个问题、一天数据、一条判断 + 按日留档。
  // 放在决策台之后 —— 它是「今天这盘怎么看」的入口，用完成交执行后才需要。
  '/ai-qa',
] as const

export type CoreNavPath = (typeof CORE_NAV_PATHS)[number]

/**
 * 内置页面的中文名 —— 侧栏与「设置 → 菜单设置」共用这一份。
 *
 * 之前 Layout.nav、MenuSettings.BUILTIN_PAGES、MenuSettings.ARCH_CLASS 各写一份
 * 页面名/归属, 新增页面时漏改不会报错: 侧栏有、菜单设置里没有 (于是用户既不能
 * 隐藏也排不了序, 保存 nav_order 后它被追加到末尾), 归属还被默认成「自定义分析页」。
 * 现在名称只有本表一处, 清单只有 CORE_NAV_PATHS 一处, 缺项 = 类型错误。
 */
export const CORE_NAV_LABELS: Record<CoreNavPath, string> = {
  '/': '看板',
  '/watchlist': '自选',
  '/screener': '策略',
  '/factors': '因子',
  '/backtest': '回测',
  '/regime': '市场环境',
  '/lifecycle': '生命周期',
  '/kline-patterns': '形态组合',
  '/indices': '指数',
  '/data': '数据',
  '/decisions': '决策账本',
  '/chip': '筹码久期',
  '/etf-intraday': 'ETF 决策台',
  '/etf-signals': 'ETF 信号',
  '/ai-qa': '问盘',
}

/**
 * 侧栏默认排序基准 — 扩展域页面迁移 (custom/) 的老用户升级兼容。
 *
 * 迁移前这 21 个路径按此顺序构成内置侧栏 (Layout 核心导航数组 + 11 个扩展域页面)。
 * 页面迁往 custom/<ns>/extension.tsx 后, 无保存排序的环境 (新装或
 * 从未调整过菜单的用户) 若按「核心在前、扩展追加」拼接, 11 个页面会
 * 整体沉底, 老用户升级即感知错位。因此默认顺序统一按本基准排序,
 * 升级前后侧栏一致; 已保存过 nav_order 的用户按保存值展示, 不受影响。
 *
 * 未知路径 (声明式分析页、二开扩展) 排在已知路径之后, 保持相对顺序。
 * CORE_NAV_PATHS 必须是本清单的子集 (navOrder.test.ts 断言): 漏一个
 * 不会报错, 只会让那个页面在侧栏里静默沉底。
 */
export const DEFAULT_NAV_PATHS = [
  '/', '/watchlist', '/screener', '/factors', '/backtest',
  '/stock-analysis', '/limit-ladder', '/concept-analysis', '/industry-analysis', '/financials',
  '/monitor', '/regime', '/lifecycle', '/kline-patterns', '/abnormal', '/lots', '/paper', '/signals', '/review',
  '/indices', '/data',
  // 2026-11 新增 /decisions（决策账本）排在 /data 之后：它是每日复盘入口,
  // 但排在数据维护页之前会让「配置完数据」这条路径断开。位置与 Layout 声明一致。
  '/decisions',
  // 2026-12-03 归档：/handbook（机会雷达）与 /library（策略图书馆）的核心功能
  // 已并入 /etf-intraday（行业 ETF 决策台）——每日扫描 → 候选分层 → 执行时点 → 持有形状，
  // 一条线在一个页面里走完。旧路径只做 router 重定向，不再占默认序；
  // 组件代码保留在 pages/structural-edge/，不再维护也不再进导航。
  // 2026-11-26 明确决策：/chip（筹码久期）排在图书馆之后。
  // 它是独立研究线，不并进「事件低吸」图书馆；页面从「已关闭的裁决记录」
  // 升级为「理论稿（未验证）」，仍放在理论沉淀之后作为收尾。
  '/chip',
  '/etf-intraday',
  // 2026-12-15 新增 /etf-signals（ETF 信号）：主题合成 K 线 × 小样本超额 × 历史基线分层，
  // 与 /kline-patterns 同一套形态语言但信号对象是 ETF 主题；接在 ETF 决策台之后成组。
  '/etf-signals',
  // 2026-12-15 新增 /kline-patterns（形态组合）：接在 /lifecycle 之后 —— 同一套五态机，
  // 形态的 edge 本身按轮次 × 状态分层；它属于研究/工具页，不插进每日数据动线。
  // 2026-12-14 融合：/etf-lifecycle 并入 /lifecycle（见 CORE_NAV_PATHS 注释），不再占默认序。
  // 2026-12-08 新增 /ai-qa（问盘）：排在最末 —— 它是「随口问一句」的入口，
  // 不应该挤在每日固定动线（策略 → 因子 → 数据 → 决策）中间。
  '/ai-qa',
] as const

const INDEX = new Map<string, number>(DEFAULT_NAV_PATHS.map((p, i) => [p, i]))

/**
 * 改名遗留路径 → 当前路径。
 *
 * 只用于读取「已保存的 nav_order / nav_hidden」：页面改名后旧路径不再存在，
 * 若不归一化，老用户保存过的排序会丢掉这一项（被追加到末尾），隐藏状态也会失效。
 * 旧书签由路由重定向负责，这里只修内存里的偏好。
 */
export const LEGACY_NAV_PATHS: Record<string, string> = {
  '/citizenship': '/shortline-radar',
}

/** 旧路径归一化；未知路径原样返回（分析页与二开扩展不受影响）。 */
export function canonicalNavPath(path: string): string {
  return LEGACY_NAV_PATHS[path] ?? path
}

/** 路径的默认序号; 未知路径返回 Infinity (排在全部已知路径之后) */
export function defaultNavIndex(path: string): number {
  return INDEX.get(path) ?? Number.POSITIVE_INFINITY
}

/**
 * 按默认基准排序的比较器。两个未知路径相减会产生 NaN 破坏排序,
 * 必须先判等再相减 (相等时依赖 sort 的稳定性保持相对顺序)。
 */
export function compareByDefaultNav(a: string, b: string): number {
  const ia = defaultNavIndex(a)
  const ib = defaultNavIndex(b)
  if (ia === ib) return 0
  return ia - ib
}

/**
 * 扩展域页面路径 (迁移到 custom/ 的 11 个官方页面)。
 * 新装用户的一次性种子会把它们写入 nav_hidden 默认隐藏;
 * 老用户 (升级前已完成 onboarding) 不受影响。用户随时可在
 * 设置 → 菜单设置 里点眼睛图标逐个开启。
 */
export const EXT_DOMAIN_PAGE_PATHS: readonly string[] = [
  '/stock-analysis', '/limit-ladder', '/concept-analysis', '/industry-analysis', '/financials',
  '/monitor', '/abnormal', '/lots', '/paper', '/signals', '/review',
]

/**
 * 新装用户种子: 返回应写入 nav_hidden 的完整列表 (与已有隐藏项取并集);
 * 老用户返回 null 表示不动。判定信号是 onboarding_completed —— 首启
 * 向导强制完成, 升级前用过应用的用户必然为 true。
 */
export function seedHiddenForNewUser(
  onboardingCompleted: boolean | undefined,
  currentHidden: readonly string[] | null | undefined,
): string[] | null {
  if (onboardingCompleted !== false) return null
  const hidden = new Set(currentHidden ?? [])
  for (const p of EXT_DOMAIN_PAGE_PATHS) hidden.add(p)
  return [...hidden]
}
