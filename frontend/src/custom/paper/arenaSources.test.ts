// @vitest-environment jsdom
/** 批量创建对比账户的来源组装: 策略来源恒 auto, 规则用表单 side, 不让共享方向残留。 */
import { describe, expect, it } from 'vitest'
import { buildArenaSources, type BatchArenaForm } from './Page'

const form: BatchArenaForm = {
  side: 'buy',
  sizeMode: 'pct_equity',
  sizeValue: '10',
  orderType: 'next_open',
  cooldown: '5',
  maxPositions: '10',
}

describe('buildArenaSources', () => {
  it('strategy 来源恒为 auto — 即使表单 side 因添加过规则已变成 buy', () => {
    const out = buildArenaSources(
      [{ name: '均线多头', kind: 'strategy', matchId: 'sg_a' }],
      { ...form, side: 'buy' },
    )
    expect(out).toHaveLength(1)
    expect(out[0].match_kind).toBe('strategy')
    expect(out[0].side).toBe('auto')
  })

  it('混合来源: strategy=auto, rule=表单方向', () => {
    const out = buildArenaSources([
      { name: '策略A', kind: 'strategy', matchId: 'sg_a' },
      { name: '规则R', kind: 'rule', matchId: 'mr_r' },
    ], { ...form, side: 'sell' })
    expect(out.map(s => s.side)).toEqual(['auto', 'sell'])
  })

  it('rule 来源残留 auto 时回落 buy (后端拒绝 rule+auto)', () => {
    const out = buildArenaSources(
      [{ name: '规则R', kind: 'rule', matchId: 'mr_r' }],
      { ...form, side: 'auto' },
    )
    expect(out[0].side).toBe('buy')
  })

  it('共享规格字段映射保持不变', () => {
    const out = buildArenaSources(
      [{ name: '  ', kind: 'rule', matchId: ' mr_r ' }],
      { side: 'buy', sizeMode: 'fixed_amount', sizeValue: '5000', orderType: 'close', cooldown: '3', maxPositions: '-2' },
    )
    expect(out[0].name).toBeUndefined()
    expect(out[0]).toMatchObject({
      match_id: 'mr_r',
      size_mode: 'fixed_amount',
      size_value: 5000,
      order_type: 'close',
      cooldown_days: 3,
      max_positions: 0,
    })
  })
})
