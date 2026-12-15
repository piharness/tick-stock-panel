import { describe, expect, it, vi } from 'vitest'

vi.mock('echarts', () => ({}))
vi.mock('./useECharts', () => ({ useECharts: vi.fn() }))

import {
  equityCurveKind,
  formatEquityAxisValue,
  formatEquityTooltipValue,
} from './StrategyNavChart'

describe('equity_curve 口径判定', () => {
  it('full 模式 (含 candidate_execution 与旧全量缓存) 是 1.0 基点净值口径', () => {
    expect(equityCurveKind({ stats: { mode: 'full', full_kind: 'candidate_execution' } })).toBe('nav')
    expect(equityCurveKind({ stats: { mode: 'full' } })).toBe('nav')
  })

  it('组合仓位模式 (stats 无 mode / 有 final_equity) 是资金口径', () => {
    expect(equityCurveKind({ stats: { final_equity: 1_050_000, initial_capital: 1_000_000 } })).toBe('capital')
  })
})

describe('净值/资金格式化', () => {
  it('nav 口径保留 4 位小数, 轴与 tooltip 不再取整成 1', () => {
    expect(formatEquityAxisValue('nav', 1.05)).toBe('1.0500')
    expect(formatEquityTooltipValue('nav', 1.35)).toBe('1.3500')
  })

  it('资金口径保持原金额格式 (0 位小数/万/亿)', () => {
    expect(formatEquityAxisValue('capital', 1_050_000)).toBe('105万')
    expect(formatEquityTooltipValue('capital', 1_050_000.4)).toBe('1,050,000')
  })
})
