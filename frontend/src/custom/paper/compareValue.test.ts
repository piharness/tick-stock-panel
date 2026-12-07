import { describe, expect, it } from 'vitest'

import type { PaperCompareRow } from '@/lib/api'
import { cmpPnl, cmpTotal } from './compareValue'

function row(over: Partial<PaperCompareRow> = {}): PaperCompareRow {
  return {
    account: 'acc',
    name: 'acc',
    status: 'active',
    initial_cash: 1_000_000,
    fees: { commission_pct: 0, stamp_tax_pct: 0, slippage_bps: 0 },
    total: 998_882.84,
    cash: 510_420.58,
    market_value: 488_462.26,
    total_pnl: -1_117.16,
    pnl_pct: -0.11,
    rounds: 0,
    win_rate: 0,
    profit_loss_ratio: null,
    avg_holding_days: 0,
    realized_pnl: 0,
    max_drawdown: 0,
    nav: [],
    ...over,
  }
}

describe('对比榜展示值', () => {
  it('盘中估算时用 live_*（与表格列一致）', () => {
    const r = row({ estimating: true, live_total: 922_940.58, live_pnl_pct: -7.71 })
    expect(cmpTotal(r)).toBe(922_940.58)
    expect(cmpPnl(r)).toBe(-7.71)
  })

  it('estimating=true 但 live_* 缺失时回退定版值', () => {
    const r = row({ estimating: true, live_total: null, live_pnl_pct: null })
    expect(cmpTotal(r)).toBe(998_882.84)
    expect(cmpPnl(r)).toBe(-0.11)
  })

  it('非估算日一律用定版值', () => {
    const r = row({ estimating: false, live_total: 922_940.58, live_pnl_pct: -7.71 })
    expect(cmpTotal(r)).toBe(998_882.84)
    expect(cmpPnl(r)).toBe(-0.11)
  })

  it('pnl_pct 可空, 不把 null 读成 0', () => {
    const r = row({ estimating: false, pnl_pct: null })
    expect(cmpPnl(r)).toBeNull()
  })
})
