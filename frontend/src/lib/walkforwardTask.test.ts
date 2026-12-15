import { describe, expect, it } from 'vitest'
import { DEFAULT_BACKTEST_COSTS } from '@/lib/backtestTask'
import { buildWalkForwardQuery, type StartWalkForwardParams } from '@/lib/walkforwardTask'

const base: StartWalkForwardParams = {
  strategy_id: 's1',
  param_grid: { n: [5] },
  objective: 'sortino',
  train_days: 252,
  test_days: 63,
  step_days: 63,
}

describe('buildWalkForwardQuery', () => {
  it('透传共享成本参数 (不再让后端默认 stamp_tax=0)', () => {
    const sp = new URLSearchParams(buildWalkForwardQuery({ ...base, ...DEFAULT_BACKTEST_COSTS }))
    expect(Number(sp.get('commission_pct'))).toBe(0.0002)
    expect(Number(sp.get('stamp_tax_pct'))).toBe(0.0005)
    expect(Number(sp.get('slippage_bps'))).toBe(5)
  })

  it('未传成本时不写入空参数', () => {
    const sp = new URLSearchParams(buildWalkForwardQuery(base))
    expect(sp.has('stamp_tax_pct')).toBe(false)
    expect(sp.has('commission_pct')).toBe(false)
    expect(sp.has('slippage_bps')).toBe(false)
  })
})
