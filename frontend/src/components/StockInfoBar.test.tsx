// @vitest-environment jsdom
import { expect, it } from 'vitest'
import { resolveStockTurnoverRate } from './StockInfoBar'

it('优先使用行内 turnover_rate（后端历史股本口径），不被当前 float_shares 覆盖', () => {
  expect(resolveStockTurnoverRate({ volume: 100, turnover_rate: 2.5 }, 100_000))
    .toEqual({ value: 2.5, estimated: false })
})

it('行内缺 turnover_rate 时才按当前流通股本回退估算并标记 estimated', () => {
  // 100 手 × 100 / 100000 股 × 100 = 10%
  expect(resolveStockTurnoverRate({ volume: 100 }, 100_000))
    .toEqual({ value: 10, estimated: true })
})

it('既无行内值也无流通股本时返回 null', () => {
  expect(resolveStockTurnoverRate({ volume: 100 }, undefined)).toBeNull()
  expect(resolveStockTurnoverRate({ volume: 0, turnover_rate: null }, 100_000)).toBeNull()
})

it('turnover_rate 为 0 是有效值，不能当缺失回退重算', () => {
  expect(resolveStockTurnoverRate({ volume: 100, turnover_rate: 0 }, 100_000))
    .toEqual({ value: 0, estimated: false })
})
