/**
 * ETF 生命周期页的共用口径 —— 状态顺序、状态配色、数字格式。
 *
 * 为什么单独一个模块：折叠视图（EtfLifecycleGroups）与页面主体都要按同一套顺序
 * 排五态、按同一套 cat1–6 上色。放在页面文件里再 import 回来会形成「页面 ↔ 组件」
 * 双向依赖，放在这里两边都只依赖它。
 *
 * 两条不要改回去：
 *   1) 五态是**互斥类别**，用 cat1–6；红涨绿跌只给价格（`tone` 只管价格列）；
 *   2) 数字一律等宽 + tabular-nums，`money` 的亿/万阈值与本页表格一致。
 */
import type { CatTone } from '@/components/ui'

/** 五态的唯一顺序：从「最底部」到「最上行」。排序、组内聚合都读这一份。 */
export const STATE_ORDER: readonly string[] = [
  'bottom_forming', 'downtrend', 'range', 'top_forming', 'uptrend',
]

/** 五态 → cat1–6。不是红绿：红绿只表达涨跌。 */
export const STATE_TONE: Record<string, CatTone> = {
  bottom_forming: 2, downtrend: 3, range: 6, top_forming: 4, uptrend: 1,
}

export const signed = (v: number | null | undefined, d = 1) =>
  v == null || Number.isNaN(v) ? '—' : `${v >= 0 ? '+' : ''}${(v * 100).toFixed(d)}%`

export const price = (v: number | null | undefined) =>
  v == null || Number.isNaN(v) ? '—' : v < 10 ? v.toFixed(3) : v.toFixed(2)

/** 成交额：≥1 亿走「亿」，否则「万」；入参单位是元。 */
export const money = (v: number | null | undefined) => {
  if (v == null || Number.isNaN(v)) return '—'
  return v >= 1e8 ? `${(v / 1e8).toFixed(2)}亿` : `${Math.round(v / 1e4)}万`
}

/** 只给价格列用的涨跌色；结构位置（距低点/回撤）不许用它。 */
export const tone = (v: number | null | undefined) =>
  v == null ? 'text-secondary' : v > 0 ? 'text-bull' : v < 0 ? 'text-bear' : 'text-foreground'

/** 五态的中文文案（前端兜底）。后端 `STATE_LABELS` 是唯一来源（payload.states），
 *  这里只在组件拿不到 payload 时使用（如图例、本地映射）。 */
export const STATE_CN: Record<string, string> = {
  uptrend: '上行', top_forming: '顶部形成', downtrend: '下行', bottom_forming: '底部形成', range: '区间',
}
