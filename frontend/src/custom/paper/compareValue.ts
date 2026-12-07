import type { PaperCompareRow } from '@/lib/api'

/** 对比榜的「展示值」——表格、汇总卡、排序必须同源。
 *
 * 盘中快照就绪时（`estimating`）用实时估算，否则用定版值。此前表格用 `live_*`，
 * 汇总卡与排序用 `pnl_pct` / `total`，同一个页面出现 -0.11% 与 -7.71%、
 * 998,882 与 922,941 两组数（2026-12-07 实测）。
 */
export function cmpTotal(r: PaperCompareRow): number | null | undefined {
  return r.estimating ? (r.live_total ?? r.total) : r.total
}

export function cmpPnl(r: PaperCompareRow): number | null | undefined {
  return r.estimating ? (r.live_pnl_pct ?? r.pnl_pct) : r.pnl_pct
}
