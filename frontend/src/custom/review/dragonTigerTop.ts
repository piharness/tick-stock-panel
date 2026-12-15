/**
 * 龙虎榜 Top5 口径选择（纯函数，便于单测）。
 *
 * 同一标的可能同时出现在 1日榜 / 3日榜（甚至 10日榜），金额不可跨榜期比较。
 * 排名默认锁定单一榜期：优先 1日榜；若整份数据没有 1日行，再退到 3日榜；
 * 仍没有则取最小可用榜期。缺 range_days 的旧缓存按 1日榜处理。
 */
import type { DragonTigerStockItem } from '@/lib/api'

export type DragonTigerKey = 'net_value' | 'org_net_value'

/** 榜期归一：缺失/非法值按当日榜（1日）处理。 */
export function dragonTigerRangeDays(item: DragonTigerStockItem): number {
  const n = item.range_days
  return typeof n === 'number' && Number.isFinite(n) && n > 0 ? n : 1
}

export function dragonTigerRangeLabel(rangeDays: number | null | undefined): string {
  const n = typeof rangeDays === 'number' && Number.isFinite(rangeDays) && rangeDays > 0
    ? rangeDays
    : 1
  return `${n}日榜`
}

/** 榜单单行代码：后端已归一 thscode，旧缓存/异常数据源回退 ticker。 */
export function dragonTigerCode(item: DragonTigerStockItem): string {
  const code = item.thscode
  if (typeof code === 'string' && code.trim()) return code
  return item.ticker ?? ''
}

/** 选择排名使用的单一榜期：preferred → 3日 → 最小可用榜期。 */
export function resolveDragonTigerWindow(
  items: DragonTigerStockItem[],
  preferred = 1,
): number {
  const ranges = new Set(items.map(dragonTigerRangeDays))
  if (ranges.has(preferred)) return preferred
  if (ranges.has(3)) return 3
  const sorted = [...ranges].sort((a, b) => a - b)
  return sorted.length ? sorted[0] : preferred
}

export interface SelectTopOptions {
  limit?: number
  /**
   * 指定榜期时严格只取该榜（由调用方先 resolveDragonTigerWindow 保证口径一致）；
   * 缺省则自动按 1日榜 → 3日榜 → 最小可用榜期 回退。
   */
  rangeDays?: number
  asc?: boolean
  where?: (item: DragonTigerStockItem) => boolean
}

/**
 * 按单一榜期取 TopN：同一 symbol 只出现一次，缺 key 值的行不参与排名。
 * 过滤（如净买 > 0 / < 0）在榜期锁定之后执行，避免跨榜期混入。
 */
export function selectTopBySymbol(
  items: DragonTigerStockItem[],
  key: DragonTigerKey,
  opts: SelectTopOptions = {},
): DragonTigerStockItem[] {
  const limit = opts.limit ?? 5
  const window = opts.rangeDays ?? resolveDragonTigerWindow(items, 1)
  const rows = items.filter(i => dragonTigerRangeDays(i) === window)
  const filtered = rows.filter(i => {
    if (opts.where && !opts.where(i)) return false
    const v = i[key]
    return typeof v === 'number' && Number.isFinite(v)
  })
  const sorted = [...filtered].sort((a, b) => {
    const av = a[key] as number
    const bv = b[key] as number
    return opts.asc ? av - bv : bv - av
  })
  const seen = new Set<string>()
  const out: DragonTigerStockItem[] = []
  for (const item of sorted) {
    const code = dragonTigerCode(item)
    const dedupeKey = code || `${item.name ?? ''}#${item.range_days ?? 1}`
    if (seen.has(dedupeKey)) continue
    seen.add(dedupeKey)
    out.push(item)
    if (out.length >= limit) break
  }
  return out
}

export interface DragonTigerRangeSummary {
  rangeDays: number
  rows: number
  symbols: number
}

export interface DragonTigerSummary {
  rows: number
  uniqueSymbols: number
  byRange: DragonTigerRangeSummary[]
}

/** 头部/说明用口径：按代码去重后的只数 + 各榜期明细条数。 */
export function summarizeDragonTiger(items: DragonTigerStockItem[]): DragonTigerSummary {
  const ranges = new Map<number, { rows: number; symbols: Set<string> }>()
  const allSymbols = new Set<string>()
  for (const item of items) {
    const code = dragonTigerCode(item) || item.name || ''
    const range = dragonTigerRangeDays(item)
    allSymbols.add(code)
    const bucket = ranges.get(range) ?? { rows: 0, symbols: new Set<string>() }
    bucket.rows += 1
    bucket.symbols.add(code)
    ranges.set(range, bucket)
  }
  const byRange = [...ranges.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([rangeDays, b]) => ({ rangeDays, rows: b.rows, symbols: b.symbols.size }))
  return { rows: items.length, uniqueSymbols: allSymbols.size, byRange }
}
