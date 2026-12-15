import { describe, expect, it } from 'vitest'
import {
  DEFAULT_BACKTEST_COSTS,
  DEFAULT_BACKTEST_COST_INPUTS,
  buildBacktestQuery,
} from '@/lib/backtestTask'

describe('buildBacktestQuery', () => {
  it('序列化自定义仓位策略 id 与参数 (对象 JSON)', () => {
    const qs = buildBacktestQuery({
      strategy_id: 's1',
      position_sizing: 'policy',
      position_policy: 'up_abc',
      position_policy_params: { lookback: 20, enabled: true, mode: 'vol' },
    })
    const sp = new URLSearchParams(qs)
    expect(sp.get('position_sizing')).toBe('policy')
    expect(sp.get('position_policy')).toBe('up_abc')
    expect(JSON.parse(sp.get('position_policy_params')!)).toEqual({
      lookback: 20, enabled: true, mode: 'vol',
    })
  })

  it('policy 字段为空时不写入 query', () => {
    const qs = buildBacktestQuery({
      strategy_id: 's1',
      position_policy: null,
      position_policy_params: null,
    })
    const sp = new URLSearchParams(qs)
    expect(sp.has('position_policy')).toBe(false)
    expect(sp.has('position_policy_params')).toBe(false)
  })
})

describe('共享成本默认口径', () => {
  it('与文档 5bp 卖出印花税一致 (佣金 2bp + 印花 5bp + 滑点 5bp)', () => {
    expect(DEFAULT_BACKTEST_COSTS).toEqual({
      commission_pct: 0.0002,
      stamp_tax_pct: 0.0005,
      slippage_bps: 5,
    })
    expect(DEFAULT_BACKTEST_COST_INPUTS).toEqual({
      commissionBp: '2',
      stampTaxQian: '0.5',
      slippageBp: '5',
    })
  })

  it('共享默认成本能被 query 序列化 (优化/滚动检验透传路径)', () => {
    const qs = buildBacktestQuery({
      strategy_id: 's1',
      ...DEFAULT_BACKTEST_COSTS,
    })
    const sp = new URLSearchParams(qs)
    expect(Number(sp.get('commission_pct'))).toBe(0.0002)
    expect(Number(sp.get('stamp_tax_pct'))).toBe(0.0005)
    expect(Number(sp.get('slippage_bps'))).toBe(5)
  })
})
